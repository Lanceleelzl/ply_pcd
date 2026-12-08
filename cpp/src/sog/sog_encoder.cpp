// SPDX-License-Identifier: GPL-3.0-or-later
#include "sog/sog_encoder.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <future>
#include <iomanip>
#include <limits>
#include <sstream>
#include <stdexcept>

#include "webp/decode.h"
#include "webp/encode.h"

#include "sog/kmeans_sh.hpp"
#include "sog/quantize_1d.hpp"

namespace sog {

namespace {

inline double log_transform(double v) {
    if (v == 0.0) return 0.0;
    const double s = v < 0.0 ? -1.0 : 1.0;
    return s * std::log(std::fabs(v) + 1.0);
}

inline double sigmoid(double v) {
    if (std::isinf(v)) return v > 0.0 ? 1.0 : 0.0;
    if (v >= 0.0) {
        const double z = std::exp(-v);
        return 1.0 / (1.0 + z);
    }
    const double z = std::exp(v);
    return z / (1.0 + z);
}

inline uint8_t clamp_u8_trunc(double v) {
    if (!(v > 0.0)) return 0;
    if (v >= 255.0) return 255;
    return static_cast<uint8_t>(v);
}

inline uint16_t clamp_u16_trunc(double v) {
    if (!(v > 0.0)) return 0;
    if (v >= 65535.0) return 65535;
    return static_cast<uint16_t>(v);
}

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

void write_float_full(std::ostringstream& oss, float v) {
    if (!std::isfinite(v)) {
        throw std::runtime_error("Refusing to serialize non-finite float to SOG meta.json");
    }
    if (v == 0.0f) {
        oss << "0";
        return;
    }
    oss << std::setprecision(9) << v;
}

uint64_t write_binary_file(const std::filesystem::path& path, const uint8_t* data, size_t size) {
    std::ofstream ofs(path, std::ios::binary | std::ios::trunc);
    if (!ofs) {
        throw std::runtime_error("Failed to create output file: " + path_to_utf8(path));
    }
    ofs.write(reinterpret_cast<const char*>(data), static_cast<std::streamsize>(size));
    if (!ofs) {
        throw std::runtime_error("Failed to write output file: " + path_to_utf8(path));
    }
    return static_cast<uint64_t>(size);
}

struct WebpJob {
    std::string filename;
    std::vector<uint8_t> rgba;
    uint32_t width = 0;
    uint32_t height = 0;
};

}  // namespace

void compute_sog_texture_dims(uint32_t num_rows, uint32_t& out_width, uint32_t& out_height) {
    if (num_rows == 0) {
        throw std::runtime_error("SOG unit cannot have 0 gaussians");
    }
    const double sq = std::sqrt(static_cast<double>(num_rows));
    const uint32_t width = static_cast<uint32_t>(std::ceil(sq / 4.0)) * 4u;
    const uint32_t height = static_cast<uint32_t>(
        std::ceil(static_cast<double>(num_rows) / static_cast<double>(width) / 4.0)) * 4u;
    if (width == 0 || height == 0 || width > 16383u || height > 16383u) {
        throw std::runtime_error(
            "SOG texture dimensions exceed WebP 16383x16383 ceiling for count=" +
            std::to_string(num_rows));
    }
    out_width = width;
    out_height = height;
}

std::vector<uint8_t> encode_lossless_webp_rgba(
    const uint8_t* rgba,
    uint32_t width,
    uint32_t height) {
    if (!rgba || width == 0 || height == 0 || width > 16383u || height > 16383u) {
        throw std::runtime_error("Invalid arguments to encode_lossless_webp_rgba");
    }
    uint8_t* out_buf = nullptr;
    const size_t out_size = WebPEncodeLosslessRGBA(
        rgba,
        static_cast<int>(width),
        static_cast<int>(height),
        static_cast<int>(width * 4u),
        &out_buf);
    if (out_size == 0 || !out_buf) {
        if (out_buf) WebPFree(out_buf);
        throw std::runtime_error("WebPEncodeLosslessRGBA failed");
    }
    std::vector<uint8_t> bytes(out_buf, out_buf + out_size);
    WebPFree(out_buf);
    return bytes;
}

std::vector<uint8_t> decode_webp_rgba(
    const uint8_t* webp_data,
    size_t size,
    uint32_t& out_width,
    uint32_t& out_height) {
    if (!webp_data || size == 0) {
        throw std::runtime_error("Empty WebP input");
    }
    int w = 0, h = 0;
    if (!WebPGetInfo(webp_data, size, &w, &h) || w <= 0 || h <= 0) {
        throw std::runtime_error("WebPGetInfo failed");
    }
    uint8_t* rgba = WebPDecodeRGBA(webp_data, size, &w, &h);
    if (!rgba) {
        throw std::runtime_error("WebPDecodeRGBA failed");
    }
    out_width = static_cast<uint32_t>(w);
    out_height = static_cast<uint32_t>(h);
    std::vector<uint8_t> out(rgba, rgba + static_cast<size_t>(w) * static_cast<size_t>(h) * 4u);
    WebPFree(rgba);
    return out;
}

SogUnitStats encode_sog_unit(
    const GatheredUnitData& unit_data,
    const std::filesystem::path& unit_dir,
    const SogEncodeOptions& options) {
    const uint32_t num_rows = unit_data.count;
    uint32_t width = 0, height = 0;
    compute_sog_texture_dims(num_rows, width, height);
    const size_t tex_bytes = static_cast<size_t>(width) * static_cast<size_t>(height) * 4u;

    std::filesystem::create_directories(unit_dir);

    std::vector<WebpJob> jobs;
    jobs.reserve(7);

    // 1. Means (means_l.webp, means_u.webp)
    std::array<double, 3> mins = {
        std::numeric_limits<double>::infinity(),
        std::numeric_limits<double>::infinity(),
        std::numeric_limits<double>::infinity(),
    };
    std::array<double, 3> maxs = {
        -std::numeric_limits<double>::infinity(),
        -std::numeric_limits<double>::infinity(),
        -std::numeric_limits<double>::infinity(),
    };
    for (uint32_t i = 0; i < num_rows; ++i) {
        for (int a = 0; a < 3; ++a) {
            const double v = static_cast<double>(unit_data.pos[static_cast<size_t>(i) * 3 + static_cast<size_t>(a)]);
            if (v < mins[static_cast<size_t>(a)]) mins[static_cast<size_t>(a)] = v;
            if (v > maxs[static_cast<size_t>(a)]) maxs[static_cast<size_t>(a)] = v;
        }
    }
    std::array<double, 3> log_mins{};
    std::array<double, 3> log_maxs{};
    for (int a = 0; a < 3; ++a) {
        log_mins[static_cast<size_t>(a)] = log_transform(mins[static_cast<size_t>(a)]);
        log_maxs[static_cast<size_t>(a)] = log_transform(maxs[static_cast<size_t>(a)]);
    }

    {
        std::vector<uint8_t> means_l(tex_bytes, 0);
        std::vector<uint8_t> means_u(tex_bytes, 0);
        const std::array<double, 3> spans = {
            log_maxs[0] - log_mins[0],
            log_maxs[1] - log_mins[1],
            log_maxs[2] - log_mins[2],
        };
        for (uint32_t i = 0; i < num_rows; ++i) {
            const size_t pbase = static_cast<size_t>(i) * 3;
            const size_t tbase = static_cast<size_t>(i) * 4;
            for (int a = 0; a < 3; ++a) {
                const double span = spans[static_cast<size_t>(a)];
                uint16_t q = 0;
                if (span > 0.0) {
                    const double lt = log_transform(static_cast<double>(unit_data.pos[pbase + static_cast<size_t>(a)]));
                    q = clamp_u16_trunc(65535.0 * (lt - log_mins[static_cast<size_t>(a)]) / span);
                }
                means_l[tbase + static_cast<size_t>(a)] = static_cast<uint8_t>(q & 0xffu);
                means_u[tbase + static_cast<size_t>(a)] = static_cast<uint8_t>((q >> 8) & 0xffu);
            }
            means_l[tbase + 3] = 255;
            means_u[tbase + 3] = 255;
        }
        jobs.push_back(WebpJob{"means_l.webp", std::move(means_l), width, height});
        jobs.push_back(WebpJob{"means_u.webp", std::move(means_u), width, height});
    }

    // 2. Quaternions (quats.webp)
    {
        std::vector<uint8_t> quats(tex_bytes, 0);
        const double sqrt2 = std::sqrt(2.0);
        constexpr int kQuatIdx[4][3] = {
            {1, 2, 3},
            {0, 2, 3},
            {0, 1, 3},
            {0, 1, 2},
        };
        for (uint32_t i = 0; i < num_rows; ++i) {
            const size_t rbase = static_cast<size_t>(i) * 4;
            double q[4] = {
                static_cast<double>(unit_data.rot[rbase + 0]),
                static_cast<double>(unit_data.rot[rbase + 1]),
                static_cast<double>(unit_data.rot[rbase + 2]),
                static_cast<double>(unit_data.rot[rbase + 3]),
            };
            const double l = std::sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]);
            const double inv_l = 1.0 / l;
            for (int c = 0; c < 4; ++c) q[c] *= inv_l;

            int max_comp = 0;
            if (std::fabs(q[1]) > std::fabs(q[max_comp])) max_comp = 1;
            if (std::fabs(q[2]) > std::fabs(q[max_comp])) max_comp = 2;
            if (std::fabs(q[3]) > std::fabs(q[max_comp])) max_comp = 3;

            const double s = (q[max_comp] < 0.0 ? -1.0 : 1.0) * sqrt2;
            for (int c = 0; c < 4; ++c) q[c] *= s;

            const size_t tbase = static_cast<size_t>(i) * 4;
            quats[tbase + 0] = clamp_u8_trunc(255.0 * (q[kQuatIdx[max_comp][0]] * 0.5 + 0.5));
            quats[tbase + 1] = clamp_u8_trunc(255.0 * (q[kQuatIdx[max_comp][1]] * 0.5 + 0.5));
            quats[tbase + 2] = clamp_u8_trunc(255.0 * (q[kQuatIdx[max_comp][2]] * 0.5 + 0.5));
            quats[tbase + 3] = static_cast<uint8_t>(252 + max_comp);
        }
        jobs.push_back(WebpJob{"quats.webp", std::move(quats), width, height});
    }

    // 3. Scales (scales.webp)
    std::vector<float> scales_codebook;
    {
        std::vector<float> s0(num_rows), s1(num_rows), s2(num_rows);
        for (uint32_t i = 0; i < num_rows; ++i) {
            s0[i] = unit_data.scale[static_cast<size_t>(i) * 3 + 0];
            s1[i] = unit_data.scale[static_cast<size_t>(i) * 3 + 1];
            s2[i] = unit_data.scale[static_cast<size_t>(i) * 3 + 2];
        }
        auto qres = quantize_1d_columns({s0.data(), s1.data(), s2.data()}, num_rows, 256, 0.5);
        scales_codebook = std::move(qres.centroids);

        std::vector<uint8_t> scales_rgba(tex_bytes, 0);
        for (uint32_t i = 0; i < num_rows; ++i) {
            const size_t tbase = static_cast<size_t>(i) * 4;
            scales_rgba[tbase + 0] = qres.labels[0][i];
            scales_rgba[tbase + 1] = qres.labels[1][i];
            scales_rgba[tbase + 2] = qres.labels[2][i];
            scales_rgba[tbase + 3] = 255;
        }
        jobs.push_back(WebpJob{"scales.webp", std::move(scales_rgba), width, height});
    }

    // 4. sh0 (sh0.webp: DC + opacity)
    std::vector<float> sh0_codebook;
    {
        std::vector<float> dc0(num_rows), dc1(num_rows), dc2(num_rows);
        for (uint32_t i = 0; i < num_rows; ++i) {
            dc0[i] = unit_data.f_dc[static_cast<size_t>(i) * 3 + 0];
            dc1[i] = unit_data.f_dc[static_cast<size_t>(i) * 3 + 1];
            dc2[i] = unit_data.f_dc[static_cast<size_t>(i) * 3 + 2];
        }
        auto qres = quantize_1d_columns({dc0.data(), dc1.data(), dc2.data()}, num_rows, 256, 0.5);
        sh0_codebook = std::move(qres.centroids);

        std::vector<uint8_t> sh0_rgba(tex_bytes, 0);
        for (uint32_t i = 0; i < num_rows; ++i) {
            const size_t tbase = static_cast<size_t>(i) * 4;
            sh0_rgba[tbase + 0] = qres.labels[0][i];
            sh0_rgba[tbase + 1] = qres.labels[1][i];
            sh0_rgba[tbase + 2] = qres.labels[2][i];
            sh0_rgba[tbase + 3] = clamp_u8_trunc(sigmoid(static_cast<double>(unit_data.opacity[i])) * 255.0);
        }
        jobs.push_back(WebpJob{"sh0.webp", std::move(sh0_rgba), width, height});
    }

    // 5. Optional shN (shN_centroids.webp, shN_labels.webp)
    bool has_shn = false;
    uint32_t shn_count = 0;
    int shn_bands = unit_data.sh_bands;
    std::vector<float> shn_codebook;
    if (shn_bands > 0) {
        has_shn = true;
        const int sh_coeffs = shn_bands == 1 ? 3 : (shn_bands == 2 ? 8 : 15);
        const uint32_t rest_count = static_cast<uint32_t>(unit_data.sh_rest_count);
        const uint32_t palette_size = compute_sh_palette_size(num_rows);

        auto km = kmeans_sh_interleaved(
            unit_data.f_rest.data(),
            num_rows,
            rest_count,
            palette_size,
            options.sh_iterations,
            std::max<uint32_t>(1u, options.num_threads),
            options.seed,
            options.sh_search,
            options.ivf_nprobe,
            options.gpu_mode);

        shn_count = km.num_centroids;
        if (shn_count != palette_size) {
            throw std::runtime_error("Internal error: SH centroid count mismatch");
        }

        // De-interleave centroids for 1D quantization.
        std::vector<std::vector<float>> cb_cols(rest_count, std::vector<float>(shn_count));
        std::vector<const float*> cb_ptrs(rest_count);
        for (uint32_t j = 0; j < rest_count; ++j) {
            for (uint32_t i = 0; i < shn_count; ++i) {
                cb_cols[j][i] = km.centroids[static_cast<size_t>(i) * rest_count + j];
            }
            cb_ptrs[j] = cb_cols[j].data();
        }
        auto cb_q = quantize_1d_columns(cb_ptrs, shn_count, 256, 0.5);
        shn_codebook = std::move(cb_q.centroids);

        const uint32_t c_width = 64u * static_cast<uint32_t>(sh_coeffs);
        const uint32_t c_height = (shn_count + 63u) / 64u;
        std::vector<uint8_t> centroids_rgba(
            static_cast<size_t>(c_width) * static_cast<size_t>(c_height) * 4u, 0);
        for (uint32_t i = 0; i < shn_count; ++i) {
            for (int j = 0; j < sh_coeffs; ++j) {
                const size_t dst = (static_cast<size_t>(i) * static_cast<size_t>(sh_coeffs) + static_cast<size_t>(j)) * 4u;
                centroids_rgba[dst + 0] = cb_q.labels[static_cast<size_t>(sh_coeffs * 0 + j)][i];
                centroids_rgba[dst + 1] = cb_q.labels[static_cast<size_t>(sh_coeffs * 1 + j)][i];
                centroids_rgba[dst + 2] = cb_q.labels[static_cast<size_t>(sh_coeffs * 2 + j)][i];
                centroids_rgba[dst + 3] = 255;
            }
        }

        std::vector<uint8_t> labels_rgba(tex_bytes, 0);
        for (uint32_t i = 0; i < num_rows; ++i) {
            const uint16_t label = km.labels[i];
            const size_t tbase = static_cast<size_t>(i) * 4u;
            labels_rgba[tbase + 0] = static_cast<uint8_t>(label & 0xffu);
            labels_rgba[tbase + 1] = static_cast<uint8_t>((label >> 8) & 0xffu);
            labels_rgba[tbase + 2] = 0;
            labels_rgba[tbase + 3] = 255;
        }

        jobs.push_back(WebpJob{"shN_centroids.webp", std::move(centroids_rgba), c_width, c_height});
        jobs.push_back(WebpJob{"shN_labels.webp", std::move(labels_rgba), width, height});
    }

    // Encode all WebP images concurrently within the thread budget, then write to disk.
    const uint32_t webp_threads = std::max<uint32_t>(
        1u, std::min<uint32_t>(options.num_threads, static_cast<uint32_t>(jobs.size())));
    std::vector<std::vector<uint8_t>> encoded_blobs(jobs.size());

    if (webp_threads == 1) {
        for (size_t i = 0; i < jobs.size(); ++i) {
            encoded_blobs[i] = encode_lossless_webp_rgba(
                jobs[i].rgba.data(), jobs[i].width, jobs[i].height);
        }
    } else {
        std::vector<std::future<void>> futs;
        futs.reserve(jobs.size());
        // Bound concurrency by batching into waves of webp_threads.
        for (size_t base = 0; base < jobs.size(); base += webp_threads) {
            futs.clear();
            const size_t end = std::min(jobs.size(), base + webp_threads);
            for (size_t i = base; i < end; ++i) {
                futs.push_back(std::async(std::launch::async, [&, i]() {
                    encoded_blobs[i] = encode_lossless_webp_rgba(
                        jobs[i].rgba.data(), jobs[i].width, jobs[i].height);
                }));
            }
            for (auto& f : futs) f.get();
        }
    }

    uint64_t bytes_written = 0;
    for (size_t i = 0; i < jobs.size(); ++i) {
        bytes_written += write_binary_file(
            unit_dir / jobs[i].filename, encoded_blobs[i].data(), encoded_blobs[i].size());
    }

    // Serialize unit meta.json (full float32 precision, matching JSON.stringify).
    std::ostringstream oss;
    oss << "{\"version\":2,\"asset\":{\"generator\":" << json_escape(options.generator)
        << "},\"count\":" << num_rows
        << ",\"means\":{\"mins\":[";
    for (int a = 0; a < 3; ++a) {
        if (a > 0) oss << ',';
        write_float_full(oss, static_cast<float>(log_mins[static_cast<size_t>(a)]));
    }
    oss << "],\"maxs\":[";
    for (int a = 0; a < 3; ++a) {
        if (a > 0) oss << ',';
        write_float_full(oss, static_cast<float>(log_maxs[static_cast<size_t>(a)]));
    }
    oss << "],\"files\":[\"means_l.webp\",\"means_u.webp\"]},\"scales\":{\"codebook\":[";
    for (size_t i = 0; i < scales_codebook.size(); ++i) {
        if (i > 0) oss << ',';
        write_float_full(oss, scales_codebook[i]);
    }
    oss << "],\"files\":[\"scales.webp\"]},\"quats\":{\"files\":[\"quats.webp\"]},\"sh0\":{\"codebook\":[";
    for (size_t i = 0; i < sh0_codebook.size(); ++i) {
        if (i > 0) oss << ',';
        write_float_full(oss, sh0_codebook[i]);
    }
    oss << "],\"files\":[\"sh0.webp\"]}";
    if (has_shn) {
        oss << ",\"shN\":{\"count\":" << shn_count
            << ",\"bands\":" << shn_bands
            << ",\"codebook\":[";
        for (size_t i = 0; i < shn_codebook.size(); ++i) {
            if (i > 0) oss << ',';
            write_float_full(oss, shn_codebook[i]);
        }
        oss << "],\"files\":[\"shN_centroids.webp\",\"shN_labels.webp\"]}";
    }
    oss << "}";

    const std::string meta_str = oss.str();
    bytes_written += write_binary_file(
        unit_dir / "meta.json",
        reinterpret_cast<const uint8_t*>(meta_str.data()),
        meta_str.size());

    return SogUnitStats{num_rows, width, height, bytes_written};
}

}  // namespace sog
