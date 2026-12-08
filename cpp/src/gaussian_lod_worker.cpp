// SPDX-License-Identifier: GPL-3.0-or-later
// High-throughput out-of-core 3D Morton (Z-order) sorter and multi-level LOD
// generator for binary little-endian Gaussian PLY files.
//
// Pipeline:
//   Pass 0: Stream input PLY to compute exact 3D bounding box.
//   Pass 1: Partition records into 256 buckets by the top 8 bits of 63-bit
//           Morton code (21 bits per axis) -> bounded RAM (~200 MB).
//   Pass 2: Load each bucket in RAM, sort by full 63-bit Morton key using
//           parallel radix/std::sort, write sorted LOD 0, and simultaneously
//           emit LOD 1..L-1 via Gaussian-importance Morton-window decimation.
//           Every output LOD preserves strict 3D Morton order and geo headers.

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <numeric>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

namespace {

std::filesystem::path path_from_utf8(const std::string& utf8) {
#ifdef _WIN32
    if (utf8.empty()) return {};
    int wide_len = MultiByteToWideChar(CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), nullptr, 0);
    std::wstring wide(static_cast<size_t>(wide_len), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), wide.data(), wide_len);
    return std::filesystem::path(wide);
#else
    return std::filesystem::path(utf8);
#endif
}

#ifdef _WIN32
std::string wide_to_utf8(const wchar_t* wstr) {
    if (!wstr || !*wstr) return {};
    int len = WideCharToMultiByte(CP_UTF8, 0, wstr, -1, nullptr, 0, nullptr, nullptr);
    if (len <= 1) return {};
    std::string out(static_cast<size_t>(len - 1), '\0');
    WideCharToMultiByte(CP_UTF8, 0, wstr, -1, out.data(), len - 1, nullptr, nullptr);
    return out;
}
#endif

FILE* open_file_utf8(const std::string& utf8, const char* mode) {
#ifdef _WIN32
    auto wpath = path_from_utf8(utf8).wstring();
    std::wstring wmode;
    for (const char* p = mode; *p; ++p) wmode.push_back(static_cast<wchar_t>(*p));
    FILE* f = nullptr;
    if (_wfopen_s(&f, wpath.c_str(), wmode.c_str()) != 0) {
        return nullptr;
    }
    return f;
#else
    return std::fopen(utf8.c_str(), mode);
#endif
}

int seek64(FILE* f, uint64_t offset) {
#ifdef _WIN32
    return _fseeki64(f, static_cast<__int64>(offset), SEEK_SET);
#else
    return fseeko(f, static_cast<off_t>(offset), SEEK_SET);
#endif
}

enum class ScalarType : uint8_t {
    Int8, UInt8, Int16, UInt16, Int32, UInt32, Float32, Float64
};

size_t scalar_size(ScalarType t) {
    switch (t) {
        case ScalarType::Int8:
        case ScalarType::UInt8: return 1;
        case ScalarType::Int16:
        case ScalarType::UInt16: return 2;
        case ScalarType::Int32:
        case ScalarType::UInt32:
        case ScalarType::Float32: return 4;
        case ScalarType::Float64: return 8;
    }
    return 0;
}

ScalarType parse_ply_type(const std::string& name) {
    if (name == "char" || name == "int8") return ScalarType::Int8;
    if (name == "uchar" || name == "uint8") return ScalarType::UInt8;
    if (name == "short" || name == "int16") return ScalarType::Int16;
    if (name == "ushort" || name == "uint16") return ScalarType::UInt16;
    if (name == "int" || name == "int32") return ScalarType::Int32;
    if (name == "uint" || name == "uint32") return ScalarType::UInt32;
    if (name == "float" || name == "float32") return ScalarType::Float32;
    if (name == "double" || name == "float64") return ScalarType::Float64;
    throw std::runtime_error("Unsupported PLY property type: " + name);
}

inline double read_scalar(const uint8_t* ptr, ScalarType type) {
    switch (type) {
        case ScalarType::Int8: { int8_t v; std::memcpy(&v, ptr, 1); return static_cast<double>(v); }
        case ScalarType::UInt8: { uint8_t v; std::memcpy(&v, ptr, 1); return static_cast<double>(v); }
        case ScalarType::Int16: { int16_t v; std::memcpy(&v, ptr, 2); return static_cast<double>(v); }
        case ScalarType::UInt16: { uint16_t v; std::memcpy(&v, ptr, 2); return static_cast<double>(v); }
        case ScalarType::Int32: { int32_t v; std::memcpy(&v, ptr, 4); return static_cast<double>(v); }
        case ScalarType::UInt32: { uint32_t v; std::memcpy(&v, ptr, 4); return static_cast<double>(v); }
        case ScalarType::Float32: { float v; std::memcpy(&v, ptr, 4); return static_cast<double>(v); }
        case ScalarType::Float64: { double v; std::memcpy(&v, ptr, 8); return v; }
    }
    return 0.0;
}

inline void write_scalar(uint8_t* ptr, ScalarType type, double value) {
    switch (type) {
        case ScalarType::Int8: { int8_t v = static_cast<int8_t>(value); std::memcpy(ptr, &v, 1); break; }
        case ScalarType::UInt8: { uint8_t v = static_cast<uint8_t>(value); std::memcpy(ptr, &v, 1); break; }
        case ScalarType::Int16: { int16_t v = static_cast<int16_t>(value); std::memcpy(ptr, &v, 2); break; }
        case ScalarType::UInt16: { uint16_t v = static_cast<uint16_t>(value); std::memcpy(ptr, &v, 2); break; }
        case ScalarType::Int32: { int32_t v = static_cast<int32_t>(value); std::memcpy(ptr, &v, 4); break; }
        case ScalarType::UInt32: { uint32_t v = static_cast<uint32_t>(value); std::memcpy(ptr, &v, 4); break; }
        case ScalarType::Float32: { float v = static_cast<float>(value); std::memcpy(ptr, &v, 4); break; }
        case ScalarType::Float64: { std::memcpy(ptr, &value, 8); break; }
    }
}

struct FieldSpec {
    ScalarType type = ScalarType::Float32;
    size_t offset = 0;
    bool present = false;
};

struct PlyInfo {
    uint64_t count = 0;
    size_t stride = 0;
    uint64_t data_start = 0;
    std::vector<std::string> header_lines;
    FieldSpec xyz[3];
    FieldSpec scale[3];
    FieldSpec opacity;
};

PlyInfo read_ply_header(const std::string& path) {
    FILE* f = open_file_utf8(path, "rb");
    if (!f) throw std::runtime_error("Cannot open input PLY: " + path);

    PlyInfo info;
    std::string line;
    char ch = 0;
    size_t offset = 0;
    bool saw_end = false;

    while (std::fread(&ch, 1, 1, f) == 1) {
        if (ch == '\n') {
            if (!line.empty() && line.back() == '\r') line.pop_back();
            info.header_lines.push_back(line);
            if (line == "end_header") {
                saw_end = true;
                break;
            }
            if (line.rfind("element vertex ", 0) == 0) {
                info.count = std::stoull(line.substr(15));
            } else if (line.rfind("property ", 0) == 0) {
                std::istringstream iss(line);
                std::string kw, ptype, pname;
                iss >> kw >> ptype >> pname;
                ScalarType st = parse_ply_type(ptype);
                if (pname == "x") info.xyz[0] = {st, offset, true};
                else if (pname == "y") info.xyz[1] = {st, offset, true};
                else if (pname == "z") info.xyz[2] = {st, offset, true};
                else if (pname == "scale_0") info.scale[0] = {st, offset, true};
                else if (pname == "scale_1") info.scale[1] = {st, offset, true};
                else if (pname == "scale_2") info.scale[2] = {st, offset, true};
                else if (pname == "opacity") info.opacity = {st, offset, true};
                offset += scalar_size(st);
            }
            line.clear();
            if (info.header_lines.size() > 4096) {
                std::fclose(f);
                throw std::runtime_error("PLY header too long");
            }
        } else {
            line.push_back(ch);
        }
    }

#ifdef _WIN32
    info.data_start = static_cast<uint64_t>(_ftelli64(f));
#else
    info.data_start = static_cast<uint64_t>(ftello(f));
#endif
    std::fclose(f);

    if (!saw_end) throw std::runtime_error("Incomplete PLY header");
    if (info.header_lines.size() < 2 ||
        info.header_lines[0] != "ply" ||
        info.header_lines[1] != "format binary_little_endian 1.0") {
        throw std::runtime_error("Input must be binary_little_endian 1.0 PLY");
    }
    if (!info.xyz[0].present || !info.xyz[1].present || !info.xyz[2].present) {
        throw std::runtime_error("PLY missing x/y/z properties");
    }
    info.stride = offset;
    return info;
}

std::string format_header(const std::vector<std::string>& lines, uint64_t vertex_count) {
    std::string out;
    out.reserve(2048);
    for (const auto& l : lines) {
        if (l.rfind("element vertex ", 0) == 0) {
            out += "element vertex ";
            out += std::to_string(vertex_count);
            out += '\n';
        } else {
            out += l;
            out += '\n';
        }
    }
    return out;
}

// Spread 21-bit integer to 63 bits with 2-bit gaps for 3D Morton (Z-order) encoding.
inline uint64_t split_by_3(uint32_t a) {
    uint64_t x = static_cast<uint64_t>(a) & 0x1fffffULL;
    x = (x | (x << 32)) & 0x1f00000000ffffULL;
    x = (x | (x << 16)) & 0x1f0000ff0000ffULL;
    x = (x | (x << 8))  & 0x100f00f00f00f00fULL;
    x = (x | (x << 4))  & 0x10c30c30c30c30c3ULL;
    x = (x | (x << 2))  & 0x1249249249249249ULL;
    return x;
}

inline uint64_t encode_morton_63(uint32_t x, uint32_t y, uint32_t z) {
    return (split_by_3(x) << 2) | (split_by_3(y) << 1) | split_by_3(z);
}

inline uint32_t quantize_21(double v, double vmin, double inv_span) {
    if (!std::isfinite(v)) return 0;
    double norm = (v - vmin) * inv_span;
    if (norm <= 0.0) return 0;
    if (norm >= 1.0) return 2097151U;
    return static_cast<uint32_t>(norm * 2097151.0);
}

inline float gaussian_importance(const uint8_t* rec, const PlyInfo& info) {
    float alpha = 1.0f;
    if (info.opacity.present) {
        double op = read_scalar(rec + info.opacity.offset, info.opacity.type);
        if (std::isfinite(op)) {
            if (op > 20.0) alpha = 1.0f;
            else if (op < -20.0) alpha = 0.0f;
            else alpha = static_cast<float>(1.0 / (1.0 + std::exp(-op)));
        }
    }
    float geom = 1.0f;
    if (info.scale[0].present && info.scale[1].present && info.scale[2].present) {
        double s0 = read_scalar(rec + info.scale[0].offset, info.scale[0].type);
        double s1 = read_scalar(rec + info.scale[1].offset, info.scale[1].type);
        double s2 = read_scalar(rec + info.scale[2].offset, info.scale[2].type);
        double avg_log_s = (s0 + s1 + s2) / 3.0;
        if (std::isfinite(avg_log_s)) {
            avg_log_s = std::max(-20.0, std::min(20.0, avg_log_s));
            geom = static_cast<float>(std::exp(avg_log_s));
        }
    }
    return alpha * geom;
}

struct LodEmitter {
    int level = 0;
    uint64_t window_size = 1; // 2^level
    uint64_t expected_count = 0;
    uint64_t written = 0;
    double scale_boost_factor = 0.25; // gentle log-scale boost: factor * ln(window_size)
    double log_scale_add = 0.0;
    std::string path;
    FILE* file = nullptr;
    std::vector<char> stdio_buf;

    // Current Morton window state
    uint64_t in_window = 0;
    float best_score = -1.0f;
    std::vector<uint8_t> best_record;

    void open(const std::string& out_path, const PlyInfo& info, int lvl, uint64_t total_n, double boost) {
        level = lvl;
        window_size = 1ULL << lvl;
        expected_count = (total_n + window_size - 1) / window_size;
        scale_boost_factor = boost;
        log_scale_add = (lvl > 0 && boost > 0.0) ? (boost * std::log(static_cast<double>(window_size))) : 0.0;
        path = out_path;
        best_record.resize(info.stride);
        file = open_file_utf8(out_path, "wb");
        if (!file) throw std::runtime_error("Cannot open LOD output file: " + out_path);
        stdio_buf.resize(lvl <= 2 ? 4 * 1024 * 1024 : 1 * 1024 * 1024);
        std::setvbuf(file, stdio_buf.data(), _IOFBF, stdio_buf.size());
        std::string hdr = format_header(info.header_lines, expected_count);
        if (std::fwrite(hdr.data(), 1, hdr.size(), file) != hdr.size()) {
            throw std::runtime_error("Failed to write LOD header: " + out_path);
        }
    }

    inline void feed(const uint8_t* rec, float score, const PlyInfo& info) {
        if (level == 0) {
            if (std::fwrite(rec, 1, info.stride, file) != info.stride) {
                throw std::runtime_error("Write failed for LOD 0");
            }
            written += 1;
            return;
        }
        if (in_window == 0 || score > best_score) {
            best_score = score;
            std::memcpy(best_record.data(), rec, info.stride);
        }
        in_window += 1;
        if (in_window == window_size) {
            flush_window(info);
        }
    }

    void flush_window(const PlyInfo& info) {
        if (in_window == 0) return;
        if (log_scale_add > 0.0 && info.scale[0].present && info.scale[1].present && info.scale[2].present) {
            for (int a = 0; a < 3; ++a) {
                double s = read_scalar(best_record.data() + info.scale[a].offset, info.scale[a].type);
                write_scalar(best_record.data() + info.scale[a].offset, info.scale[a].type, s + log_scale_add);
            }
        }
        if (std::fwrite(best_record.data(), 1, info.stride, file) != info.stride) {
            throw std::runtime_error("Write failed for LOD " + std::to_string(level));
        }
        written += 1;
        in_window = 0;
        best_score = -1.0f;
    }

    void close(const PlyInfo& info) {
        if (level > 0) flush_window(info);
        if (file) {
            std::fclose(file);
            file = nullptr;
        }
        if (written != expected_count) {
            throw std::runtime_error("LOD " + std::to_string(level) + " count mismatch: wrote " +
                                     std::to_string(written) + " vs expected " + std::to_string(expected_count));
        }
    }
};

struct SortKey {
    uint64_t morton;
    uint32_t idx;
};

int run_lod_pipeline(
    const std::string& input_path,
    const std::string& output_dir,
    int num_levels,
    double scale_boost,
    int num_threads
) {
    if (num_levels < 1 || num_levels > 12) {
        throw std::runtime_error("levels must be between 1 and 12");
    }

    const PlyInfo info = read_ply_header(input_path);
    if (info.count == 0) throw std::runtime_error("Input PLY has 0 vertices");

    auto out_dir_fs = path_from_utf8(output_dir);
    std::filesystem::create_directories(out_dir_fs);
    auto bucket_dir_fs = out_dir_fs / ".morton_buckets_tmp";
    std::filesystem::create_directories(bucket_dir_fs);

    const size_t stride = info.stride;
    const size_t chunk_records = std::max<size_t>(4096, (16 * 1024 * 1024) / std::max<size_t>(1, stride));
    std::vector<uint8_t> read_buf(chunk_records * stride);

    // -------------------------------------------------------------------------
    // Pass 0: Compute exact 3D bounding box
    // -------------------------------------------------------------------------
    std::cout << "[lod-worker] Pass 0/2: Scanning bounding box of " << info.count << " points..." << std::endl;
    double bmin[3] = {
        std::numeric_limits<double>::infinity(),
        std::numeric_limits<double>::infinity(),
        std::numeric_limits<double>::infinity()
    };
    double bmax[3] = {
        -std::numeric_limits<double>::infinity(),
        -std::numeric_limits<double>::infinity(),
        -std::numeric_limits<double>::infinity()
    };

    {
        FILE* in = open_file_utf8(input_path, "rb");
        if (!in) throw std::runtime_error("Cannot open input PLY");
        seek64(in, info.data_start);
        uint64_t rem = info.count;
        while (rem > 0) {
            size_t batch = static_cast<size_t>(std::min<uint64_t>(rem, chunk_records));
            if (std::fread(read_buf.data(), 1, batch * stride, in) != batch * stride) {
                std::fclose(in);
                throw std::runtime_error("Truncated PLY during Pass 0");
            }
            for (size_t i = 0; i < batch; ++i) {
                const uint8_t* rec = read_buf.data() + i * stride;
                for (int a = 0; a < 3; ++a) {
                    double v = read_scalar(rec + info.xyz[a].offset, info.xyz[a].type);
                    if (std::isfinite(v)) {
                        if (v < bmin[a]) bmin[a] = v;
                        if (v > bmax[a]) bmax[a] = v;
                    }
                }
            }
            rem -= batch;
        }
        std::fclose(in);
    }

    double inv_span[3];
    for (int a = 0; a < 3; ++a) {
        double span = bmax[a] - bmin[a];
        inv_span[a] = (span > 1e-12) ? (1.0 / span) : 0.0;
    }
    std::cout << std::fixed << std::setprecision(3)
              << "[lod-worker] Bounds: [" << bmin[0] << ", " << bmin[1] << ", " << bmin[2] << "] .. ["
              << bmax[0] << ", " << bmax[1] << ", " << bmax[2] << "]" << std::endl;

    // -------------------------------------------------------------------------
    // Pass 1: Partition into 256 buckets by top 8 bits of 63-bit Morton code
    // -------------------------------------------------------------------------
    constexpr int NUM_BUCKETS = 256;
    std::cout << "[lod-worker] Pass 1/2: Partitioning into " << NUM_BUCKETS << " Morton buckets..." << std::endl;

    std::vector<FILE*> bucket_files(NUM_BUCKETS, nullptr);
    std::vector<uint64_t> bucket_counts(NUM_BUCKETS, 0);
    std::vector<std::vector<uint8_t>> bucket_bufs(NUM_BUCKETS);
    constexpr size_t BUCKET_FLUSH_BYTES = 512 * 1024; // 512 KB * 256 = 128 MB total write buffer

    auto bucket_path = [&](int b) {
        std::ostringstream oss;
        oss << "b_" << std::setw(3) << std::setfill('0') << b << ".bin";
        return (bucket_dir_fs / oss.str()).u8string();
    };

    for (int b = 0; b < NUM_BUCKETS; ++b) {
        bucket_bufs[b].reserve(BUCKET_FLUSH_BYTES + stride);
        bucket_files[b] = open_file_utf8(bucket_path(b), "wb");
        if (!bucket_files[b]) {
            for (int k = 0; k < b; ++k) if (bucket_files[k]) std::fclose(bucket_files[k]);
            throw std::runtime_error("Cannot create temp bucket file");
        }
    }

    {
        FILE* in = open_file_utf8(input_path, "rb");
        if (!in) throw std::runtime_error("Cannot open input PLY for Pass 1");
        seek64(in, info.data_start);
        uint64_t rem = info.count;
        uint64_t done = 0;
        std::vector<uint64_t> morton_keys(chunk_records);

        while (rem > 0) {
            size_t batch = static_cast<size_t>(std::min<uint64_t>(rem, chunk_records));
            if (std::fread(read_buf.data(), 1, batch * stride, in) != batch * stride) {
                std::fclose(in);
                throw std::runtime_error("Truncated PLY during Pass 1");
            }

            // Compute Morton keys in parallel
            const int active = (batch < 8192) ? 1 : num_threads;
            auto compute_keys = [&](size_t s, size_t e) {
                for (size_t i = s; i < e; ++i) {
                    const uint8_t* rec = read_buf.data() + i * stride;
                    double x = read_scalar(rec + info.xyz[0].offset, info.xyz[0].type);
                    double y = read_scalar(rec + info.xyz[1].offset, info.xyz[1].type);
                    double z = read_scalar(rec + info.xyz[2].offset, info.xyz[2].type);
                    morton_keys[i] = encode_morton_63(
                        quantize_21(x, bmin[0], inv_span[0]),
                        quantize_21(y, bmin[1], inv_span[1]),
                        quantize_21(z, bmin[2], inv_span[2])
                    );
                }
            };
            if (active <= 1) {
                compute_keys(0, batch);
            } else {
                std::vector<std::thread> workers;
                size_t per = (batch + active - 1) / active;
                for (int t = 1; t < active; ++t) {
                    size_t s = static_cast<size_t>(t) * per;
                    size_t e = std::min(batch, s + per);
                    if (s < e) workers.emplace_back(compute_keys, s, e);
                }
                compute_keys(0, std::min(batch, per));
                for (auto& w : workers) w.join();
            }

            for (size_t i = 0; i < batch; ++i) {
                // Top 8 bits of 63-bit Morton code: bits [62..55]
                const int b = static_cast<int>((morton_keys[i] >> 55) & 0xFF);
                auto& buf = bucket_bufs[b];
                const uint8_t* rec = read_buf.data() + i * stride;
                buf.insert(buf.end(), rec, rec + stride);
                bucket_counts[b] += 1;
                if (buf.size() >= BUCKET_FLUSH_BYTES) {
                    if (std::fwrite(buf.data(), 1, buf.size(), bucket_files[b]) != buf.size()) {
                        throw std::runtime_error("Bucket write failed");
                    }
                    buf.clear();
                }
            }

            rem -= batch;
            done += batch;
            if (done % (chunk_records * 8) == 0 || rem == 0) {
                std::cout << "[lod-worker] Pass 1 progress: " << done << "/" << info.count
                          << " (" << (100.0 * done / info.count) << "%)" << std::endl;
            }
        }
        std::fclose(in);
    }

    for (int b = 0; b < NUM_BUCKETS; ++b) {
        if (!bucket_bufs[b].empty()) {
            if (std::fwrite(bucket_bufs[b].data(), 1, bucket_bufs[b].size(), bucket_files[b]) != bucket_bufs[b].size()) {
                throw std::runtime_error("Bucket final flush failed");
            }
            bucket_bufs[b].clear();
            bucket_bufs[b].shrink_to_fit();
        }
        std::fclose(bucket_files[b]);
        bucket_files[b] = nullptr;
    }

    // -------------------------------------------------------------------------
    // Pass 2: Sort each bucket by exact 63-bit Morton key & emit LOD 0..L-1
    // -------------------------------------------------------------------------
    std::cout << "[lod-worker] Pass 2/2: Exact Morton sort per bucket & emitting "
              << num_levels << " LOD levels..." << std::endl;

    std::vector<LodEmitter> emitters(static_cast<size_t>(num_levels));
    for (int lvl = 0; lvl < num_levels; ++lvl) {
        auto p = (out_dir_fs / ("lod-" + std::to_string(lvl) + ".ply")).u8string();
        emitters[lvl].open(p, info, lvl, info.count, scale_boost);
    }

    uint64_t emitted_total = 0;
    std::vector<uint8_t> bucket_data;
    std::vector<SortKey> sort_keys;

    for (int b = 0; b < NUM_BUCKETS; ++b) {
        const uint64_t n = bucket_counts[b];
        const std::string bpath = bucket_path(b);
        if (n == 0) {
            std::filesystem::remove(path_from_utf8(bpath));
            continue;
        }
        if (n > std::numeric_limits<uint32_t>::max()) {
            throw std::runtime_error("Single Morton bucket exceeded 4B points");
        }

        const size_t byte_len = static_cast<size_t>(n) * stride;
        bucket_data.resize(byte_len);
        FILE* bf = open_file_utf8(bpath, "rb");
        if (!bf) throw std::runtime_error("Cannot reopen bucket file");
        if (std::fread(bucket_data.data(), 1, byte_len, bf) != byte_len) {
            std::fclose(bf);
            throw std::runtime_error("Truncated bucket file");
        }
        std::fclose(bf);
        std::filesystem::remove(path_from_utf8(bpath));

        sort_keys.resize(static_cast<size_t>(n));
        const int active = (n < 16384) ? 1 : num_threads;
        auto fill_keys = [&](size_t s, size_t e) {
            for (size_t i = s; i < e; ++i) {
                const uint8_t* rec = bucket_data.data() + i * stride;
                double x = read_scalar(rec + info.xyz[0].offset, info.xyz[0].type);
                double y = read_scalar(rec + info.xyz[1].offset, info.xyz[1].type);
                double z = read_scalar(rec + info.xyz[2].offset, info.xyz[2].type);
                sort_keys[i] = SortKey{
                    encode_morton_63(
                        quantize_21(x, bmin[0], inv_span[0]),
                        quantize_21(y, bmin[1], inv_span[1]),
                        quantize_21(z, bmin[2], inv_span[2])
                    ),
                    static_cast<uint32_t>(i)
                };
            }
        };
        if (active <= 1) {
            fill_keys(0, static_cast<size_t>(n));
        } else {
            std::vector<std::thread> workers;
            size_t per = (static_cast<size_t>(n) + active - 1) / active;
            for (int t = 1; t < active; ++t) {
                size_t s = static_cast<size_t>(t) * per;
                size_t e = std::min(static_cast<size_t>(n), s + per);
                if (s < e) workers.emplace_back(fill_keys, s, e);
            }
            fill_keys(0, std::min(static_cast<size_t>(n), per));
            for (auto& w : workers) w.join();
        }

        std::sort(sort_keys.begin(), sort_keys.end(), [](const SortKey& a, const SortKey& b) {
            return a.morton < b.morton;
        });

        for (size_t i = 0; i < static_cast<size_t>(n); ++i) {
            const uint8_t* rec = bucket_data.data() + static_cast<size_t>(sort_keys[i].idx) * stride;
            const float score = (num_levels > 1) ? gaussian_importance(rec, info) : 0.0f;
            for (int lvl = 0; lvl < num_levels; ++lvl) {
                emitters[lvl].feed(rec, score, info);
            }
        }

        emitted_total += n;
        if ((b + 1) % 16 == 0 || b == NUM_BUCKETS - 1) {
            std::cout << "[lod-worker] Pass 2 progress: bucket " << (b + 1) << "/" << NUM_BUCKETS
                      << " (" << emitted_total << "/" << info.count << ", "
                      << (100.0 * emitted_total / info.count) << "%)" << std::endl;
        }
    }

    for (int lvl = 0; lvl < num_levels; ++lvl) {
        emitters[lvl].close(info);
    }

    std::error_code ec;
    std::filesystem::remove_all(bucket_dir_fs, ec);

    std::cout << "[lod-worker] SUMMARY\n";
    for (int lvl = 0; lvl < num_levels; ++lvl) {
        auto fsz = std::filesystem::file_size(path_from_utf8(emitters[lvl].path));
        std::cout << "  LOD " << lvl << ": " << emitters[lvl].written << " pts, "
                  << std::fixed << std::setprecision(2) << (static_cast<double>(fsz) / 1e9)
                  << " GB -> " << emitters[lvl].path << "\n";
    }
    std::cout << std::flush;
    return 0;
}

} // namespace

int run_main(const std::vector<std::string>& args) {
    if (args.size() < 3) {
        std::cerr << "Usage: gaussian_lod_worker <input.ply> <output_dir> [levels=8] [scale_boost=0.25] [threads=auto]\n";
        return 1;
    }
    try {
        std::string input_path = args[1];
        std::string output_dir = args[2];
        int levels = (args.size() >= 4) ? std::stoi(args[3]) : 8;
        double scale_boost = (args.size() >= 5) ? std::stod(args[4]) : 0.25;
        int hw = static_cast<int>(std::thread::hardware_concurrency());
        int threads = (args.size() >= 6) ? std::stoi(args[5]) : std::max(1, std::min(hw > 0 ? hw : 4, 8));
        return run_lod_pipeline(input_path, output_dir, levels, scale_boost, threads);
    } catch (const std::exception& ex) {
        std::cerr << "ERROR: " << ex.what() << "\n";
        return 2;
    }
}

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
    SetConsoleOutputCP(CP_UTF8);
    std::vector<std::string> args;
    args.reserve(static_cast<size_t>(argc));
    for (int i = 0; i < argc; ++i) {
        args.push_back(wide_to_utf8(argv[i]));
    }
    return run_main(args);
}
#else
int main(int argc, char** argv) {
    std::vector<std::string> args;
    args.reserve(static_cast<size_t>(argc));
    for (int i = 0; i < argc; ++i) {
        args.emplace_back(argv[i]);
    }
    return run_main(args);
}
#endif
