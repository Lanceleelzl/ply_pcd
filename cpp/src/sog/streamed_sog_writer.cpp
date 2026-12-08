// SPDX-License-Identifier: GPL-3.0-or-later
#include "sog/streamed_sog_writer.hpp"

#include <algorithm>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <sstream>
#include <stdexcept>
#include <thread>

#include "sog/ply_lod_reader.hpp"
#include "sog/sog_encoder.hpp"
#include "sog/spatial_partition.hpp"

namespace sog {

namespace {

std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 2);
    out.push_back('"');
    for (char ch : s) {
        switch (ch) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default: out.push_back(ch); break;
        }
    }
    out.push_back('"');
    return out;
}

// Quantize non-integer floats to ~7 significant digits, matching splat-transform's toPrecision(7).
void write_float_prec7(std::ostringstream& oss, float v) {
    if (!std::isfinite(v)) {
        throw std::runtime_error("Refusing to serialize non-finite float to lod-meta.json");
    }
    if (v == 0.0f) {
        oss << "0";
        return;
    }
    double dv = static_cast<double>(v);
    if (std::floor(dv) == dv && std::fabs(dv) < 1e7) {
        oss << static_cast<int64_t>(dv);
        return;
    }
    oss << std::setprecision(7) << dv;
}

void write_tree_json(std::ostringstream& oss, const StreamTreeNode& node) {
    oss << "{\"bound\":{\"min\":[";
    for (int a = 0; a < 3; ++a) {
        if (a > 0) oss << ',';
        write_float_prec7(oss, node.bound.min[static_cast<size_t>(a)]);
    }
    oss << "],\"max\":[";
    for (int a = 0; a < 3; ++a) {
        if (a > 0) oss << ',';
        write_float_prec7(oss, node.bound.max[static_cast<size_t>(a)]);
    }
    oss << "]}";
    if (!node.is_leaf) {
        oss << ",\"children\":[";
        write_tree_json(oss, *node.left);
        oss << ',';
        write_tree_json(oss, *node.right);
        oss << "]";
    } else {
        oss << ",\"lods\":{";
        bool first = true;
        for (const auto& [lod, ref] : node.lods) {
            if (!first) oss << ',';
            first = false;
            oss << '"' << lod << "\":{\"file\":" << ref.file_index
                << ",\"offset\":" << ref.offset
                << ",\"count\":" << ref.count << "}";
        }
        oss << "}";
    }
    oss << "}";
}

}  // namespace

StreamedSogSummary write_streamed_sog(const StreamedSogOptions& options) {
    if (options.inputs.empty()) {
        throw std::runtime_error("At least one LOD PLY input is required");
    }
    if (options.output_meta_path.empty()) {
        throw std::runtime_error("Output lod-meta.json path is required");
    }

    auto emit_progress = [&](const std::string& phase, int percent) {
        if (options.progress_cb) {
            options.progress_cb(phase, std::max(0, std::min(100, percent)));
        }
    };

    // Sort inputs by lod_level and verify contiguous 0..L-1.
    std::vector<LodInputSpec> sorted_inputs = options.inputs;
    std::sort(sorted_inputs.begin(), sorted_inputs.end(), [](const LodInputSpec& a, const LodInputSpec& b) {
        return a.lod_level < b.lod_level;
    });
    for (size_t i = 0; i < sorted_inputs.size(); ++i) {
        if (sorted_inputs[i].lod_level != static_cast<int>(i)) {
            throw std::runtime_error("LOD levels must be contiguous starting at 0");
        }
    }

    emit_progress("校验输入PLY", 2);

    std::vector<PlyLodFile> files;
    files.reserve(sorted_inputs.size());
    std::vector<uint64_t> cum_offsets;
    cum_offsets.reserve(sorted_inputs.size() + 1);
    cum_offsets.push_back(0);

    for (const auto& spec : sorted_inputs) {
        PlyLodFile f = open_ply_lod_file(spec.path, spec.lod_level);
        cum_offsets.push_back(cum_offsets.back() + f.vertex_count);
        files.push_back(std::move(f));
    }

    const uint64_t total_n64 = cum_offsets.back();
    if (total_n64 == 0 || total_n64 > std::numeric_limits<uint32_t>::max()) {
        throw std::runtime_error("Total Gaussian count across LODs exceeds supported uint32_t range");
    }
    const size_t total_n = static_cast<size_t>(total_n64);

    emit_progress("读取空间坐标", 8);

    std::vector<float> slim_x(total_n);
    std::vector<float> slim_y(total_n);
    std::vector<float> slim_z(total_n);
    for (size_t l = 0; l < files.size(); ++l) {
        const size_t base = static_cast<size_t>(cum_offsets[l]);
        read_ply_positions(files[l], slim_x.data() + base, slim_y.data() + base, slim_z.data() + base);
    }

    emit_progress("构建空间分块", 18);

    PartitionOptions part_opts;
    part_opts.chunk_count_k = options.chunk_count_k;
    part_opts.chunk_extent = options.chunk_extent;
    part_opts.chunk_min_k = options.chunk_min_k;
    part_opts.target_sh_bands = options.sh_bands;

    LodPartitionResult partition = build_lod_partition(
        files, slim_x, slim_y, slim_z, cum_offsets, part_opts);

    const std::filesystem::path output_dir = options.output_meta_path.parent_path();
    if (!output_dir.empty()) {
        std::filesystem::create_directories(output_dir);
    }

    // Determine common geographic origin if all LOD inputs share an untransformed origin.
    bool has_common_geo = !files.empty();
    int common_epsg = 0;
    std::array<double, 3> common_offset = {0.0, 0.0, 0.0};
    for (size_t i = 0; i < files.size() && has_common_geo; ++i) {
        const PlyGeoHints& g = files[i].geo;
        if (g.epsg <= 0 || !g.has_offset[0] || !g.has_offset[1] || !g.has_offset[2]) {
            has_common_geo = false;
            break;
        }
        for (int a = 0; a < 3; ++a) {
            if (g.has_shift[static_cast<size_t>(a)] && g.shift[static_cast<size_t>(a)] != 0.0) {
                has_common_geo = false;
                break;
            }
            if (g.has_scale[static_cast<size_t>(a)] && g.scale[static_cast<size_t>(a)] != 1.0) {
                has_common_geo = false;
                break;
            }
        }
        if (!has_common_geo) break;
        if (i == 0) {
            common_epsg = g.epsg;
            common_offset = g.offset;
        } else if (g.epsg != common_epsg || g.offset != common_offset) {
            has_common_geo = false;
        }
    }

    // Serialize and write lod-meta.json.
    std::ostringstream meta_oss;
    meta_oss << "{\"version\":1,\"asset\":{\"generator\":" << json_escape(options.generator)
             << ",\"chunkGaussians\":" << (static_cast<uint64_t>(options.chunk_count_k) * 1024ULL)
             << ",\"chunkExtent\":";
    write_float_prec7(meta_oss, options.chunk_extent);
    meta_oss << ",\"chunkMinGaussians\":" << (static_cast<uint64_t>(options.chunk_min_k) * 1024ULL)
             << "},\"count\":" << partition.total_count
             << ",\"counts\":[";
    for (size_t i = 0; i < partition.counts.size(); ++i) {
        if (i > 0) meta_oss << ',';
        meta_oss << partition.counts[i];
    }
    meta_oss << "],\"lodLevels\":" << partition.lod_levels
             << ",\"lodErrors\":false,\"filenames\":[";
    for (size_t i = 0; i < partition.filenames.size(); ++i) {
        if (i > 0) meta_oss << ',';
        meta_oss << json_escape(partition.filenames[i]);
    }
    meta_oss << "],\"tree\":";
    write_tree_json(meta_oss, *partition.root);
    if (has_common_geo) {
        meta_oss << ",\"epsg\":" << common_epsg << ",\"offset\":["
                 << std::setprecision(17) << common_offset[0] << ','
                 << common_offset[1] << ',' << common_offset[2] << "]";
    }
    meta_oss << "}";

    const std::string meta_str = meta_oss.str();
    {
        std::ofstream ofs(options.output_meta_path, std::ios::binary | std::ios::trunc);
        if (!ofs) {
            throw std::runtime_error("Failed to create lod-meta.json: " +
                                     path_to_utf8(options.output_meta_path));
        }
        ofs.write(meta_str.data(), static_cast<std::streamsize>(meta_str.size()));
        if (!ofs) {
            throw std::runtime_error("Failed to write lod-meta.json: " +
                                     path_to_utf8(options.output_meta_path));
        }
    }

    uint64_t total_bytes = static_cast<uint64_t>(meta_str.size());
    uint32_t threads = options.num_threads;
    if (threads == 0) {
        threads = std::max<uint32_t>(1u, std::thread::hardware_concurrency());
    }

    SogEncodeOptions enc_opts;
    enc_opts.sh_iterations = options.sh_iterations;
    enc_opts.sh_search = options.sh_search;
    enc_opts.ivf_nprobe = options.ivf_nprobe;
    enc_opts.gpu_mode = options.gpu_mode;
    enc_opts.num_threads = threads;
    enc_opts.generator = options.generator;

    const size_t total_units = partition.units.size();
    GatheredUnitData unit_data;
    std::vector<uint32_t> ordered_flat;
    std::vector<uint32_t> ordered_local;

    for (size_t u = 0; u < total_units; ++u) {
        const auto& unit = partition.units[u];
        const int pct = 30 + static_cast<int>((static_cast<double>(u) / std::max<size_t>(1, total_units)) * 68.0);
        emit_progress("编码流式分块", pct);

        ordered_flat.resize(unit.total_count);
        uint32_t offset = 0;
        for (const auto& sub : unit.subunits) {
            const uint32_t sub_len = static_cast<uint32_t>(sub.size());
            std::copy(sub.begin(), sub.end(), ordered_flat.begin() + static_cast<ptrdiff_t>(offset));
            sort_morton_subset(slim_x.data(), slim_y.data(), slim_z.data(), ordered_flat.data() + offset, sub_len);
            offset += sub_len;
        }

        const uint64_t base = cum_offsets[static_cast<size_t>(unit.lod_level)];
        ordered_local.resize(unit.total_count);
        for (uint32_t i = 0; i < unit.total_count; ++i) {
            ordered_local[i] = static_cast<uint32_t>(ordered_flat[i] - base);
        }

        gather_ply_records(
            files[static_cast<size_t>(unit.lod_level)],
            ordered_local.data(),
            unit.total_count,
            options.sh_bands,
            false,  // already validated during partition pass
            unit_data);

        // Derive a deterministic per-unit seed.
        enc_opts.seed = options.seed ^ (static_cast<uint64_t>(unit.file_index) * 0x9e3779b97f4a7c15ULL);

        const std::filesystem::path unit_dir =
            output_dir / (std::to_string(unit.lod_level) + "_" + std::to_string(unit.unit_in_lod));
        const SogUnitStats stats = encode_sog_unit(unit_data, unit_dir, enc_opts);
        total_bytes += stats.bytes_written;
    }

    emit_progress("完成", 100);

    StreamedSogSummary summary;
    summary.lod_levels = partition.lod_levels;
    summary.total_count = partition.total_count;
    summary.counts = std::move(partition.counts);
    summary.num_units = static_cast<uint32_t>(total_units);
    summary.total_bytes_written = total_bytes;
    return summary;
}

}  // namespace sog
