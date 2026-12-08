// SPDX-License-Identifier: GPL-3.0-or-later
#include "sog/ply_lod_reader.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <limits>
#include <map>
#include <set>
#include <sstream>
#include <stdexcept>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

namespace sog {

namespace {

FILE* open_file_ro(const std::filesystem::path& path) {
#ifdef _WIN32
    FILE* f = nullptr;
    if (_wfopen_s(&f, path.wstring().c_str(), L"rb") != 0) {
        return nullptr;
    }
    return f;
#else
    return std::fopen(path.c_str(), "rb");
#endif
}

bool seek64(FILE* f, uint64_t offset) {
#ifdef _WIN32
    return _fseeki64(f, static_cast<__int64>(offset), SEEK_SET) == 0;
#else
    return fseeko(f, static_cast<off_t>(offset), SEEK_SET) == 0;
#endif
}

struct ScopedFile {
    FILE* f = nullptr;
    explicit ScopedFile(FILE* fp) : f(fp) {}
    ~ScopedFile() {
        if (f) std::fclose(f);
    }
    ScopedFile(const ScopedFile&) = delete;
    ScopedFile& operator=(const ScopedFile&) = delete;
};

bool parse_scalar_type(const std::string& token, PlyScalarType& out) {
    if (token == "char" || token == "int8") { out = PlyScalarType::Int8; return true; }
    if (token == "uchar" || token == "uint8") { out = PlyScalarType::UInt8; return true; }
    if (token == "short" || token == "int16") { out = PlyScalarType::Int16; return true; }
    if (token == "ushort" || token == "uint16") { out = PlyScalarType::UInt16; return true; }
    if (token == "int" || token == "int32") { out = PlyScalarType::Int32; return true; }
    if (token == "uint" || token == "uint32") { out = PlyScalarType::UInt32; return true; }
    if (token == "float" || token == "float32") { out = PlyScalarType::Float32; return true; }
    if (token == "double" || token == "float64") { out = PlyScalarType::Float64; return true; }
    return false;
}

size_t scalar_size(PlyScalarType t) {
    switch (t) {
        case PlyScalarType::Int8:
        case PlyScalarType::UInt8: return 1;
        case PlyScalarType::Int16:
        case PlyScalarType::UInt16: return 2;
        case PlyScalarType::Int32:
        case PlyScalarType::UInt32:
        case PlyScalarType::Float32: return 4;
        case PlyScalarType::Float64: return 8;
    }
    return 0;
}

inline float read_scalar_as_float(const uint8_t* record, const PlyPropertyInfo& prop) {
    const uint8_t* ptr = record + prop.offset;
    switch (prop.type) {
        case PlyScalarType::Float32: {
            float v;
            std::memcpy(&v, ptr, sizeof(float));
            return v;
        }
        case PlyScalarType::Float64: {
            double v;
            std::memcpy(&v, ptr, sizeof(double));
            return static_cast<float>(v);
        }
        case PlyScalarType::Int8: {
            int8_t v;
            std::memcpy(&v, ptr, sizeof(int8_t));
            return static_cast<float>(v);
        }
        case PlyScalarType::UInt8: {
            return static_cast<float>(*ptr);
        }
        case PlyScalarType::Int16: {
            int16_t v;
            std::memcpy(&v, ptr, sizeof(int16_t));
            return static_cast<float>(v);
        }
        case PlyScalarType::UInt16: {
            uint16_t v;
            std::memcpy(&v, ptr, sizeof(uint16_t));
            return static_cast<float>(v);
        }
        case PlyScalarType::Int32: {
            int32_t v;
            std::memcpy(&v, ptr, sizeof(int32_t));
            return static_cast<float>(v);
        }
        case PlyScalarType::UInt32: {
            uint32_t v;
            std::memcpy(&v, ptr, sizeof(uint32_t));
            return static_cast<float>(v);
        }
    }
    return 0.0f;
}

int rest_count_to_sh_bands(int rest_count) {
    switch (rest_count) {
        case 0: return 0;
        case 9: return 1;
        case 24: return 2;
        case 45: return 3;
        default: return -1;
    }
}

int sh_bands_to_rest_count(int bands) {
    switch (bands) {
        case 0: return 0;
        case 1: return 9;
        case 2: return 24;
        case 3: return 45;
        default: return -1;
    }
}

bool parse_f_rest_index(const std::string& name, int& out_idx) {
    constexpr const char* prefix = "f_rest_";
    constexpr size_t prefix_len = 7;
    if (name.size() <= prefix_len || name.compare(0, prefix_len, prefix) != 0) {
        return false;
    }
    int val = 0;
    for (size_t i = prefix_len; i < name.size(); ++i) {
        char ch = name[i];
        if (ch < '0' || ch > '9') return false;
        val = val * 10 + (ch - '0');
        if (val > 1000) return false;
    }
    out_idx = val;
    return true;
}

}  // namespace

std::filesystem::path path_from_utf8(const std::string& utf8) {
#ifdef _WIN32
    if (utf8.empty()) return {};
    int wide_len = MultiByteToWideChar(
        CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), nullptr, 0);
    if (wide_len <= 0) {
        throw std::runtime_error("Invalid UTF-8 path: " + utf8);
    }
    std::wstring wide(static_cast<size_t>(wide_len), L'\0');
    MultiByteToWideChar(
        CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), wide.data(), wide_len);
    return std::filesystem::path(wide);
#else
    return std::filesystem::path(utf8);
#endif
}

std::string path_to_utf8(const std::filesystem::path& path) {
#ifdef _WIN32
    std::wstring wide = path.wstring();
    if (wide.empty()) return {};
    int utf8_len = WideCharToMultiByte(
        CP_UTF8, 0, wide.data(), static_cast<int>(wide.size()), nullptr, 0, nullptr, nullptr);
    if (utf8_len <= 0) return {};
    std::string utf8(static_cast<size_t>(utf8_len), '\0');
    WideCharToMultiByte(
        CP_UTF8, 0, wide.data(), static_cast<int>(wide.size()), utf8.data(), utf8_len, nullptr, nullptr);
    return utf8;
#else
    return path.string();
#endif
}

PlyLodFile open_ply_lod_file(const std::filesystem::path& path, int lod_level) {
    if (!std::filesystem::is_regular_file(path)) {
        throw std::runtime_error("LOD " + std::to_string(lod_level) +
                                 " PLY file does not exist: " + path_to_utf8(path));
    }

    PlyLodFile result;
    result.lod_level = lod_level;
    result.path = path;
    result.file_size = static_cast<uint64_t>(std::filesystem::file_size(path));

    ScopedFile fp(open_file_ro(path));
    if (!fp.f) {
        throw std::runtime_error("Failed to open PLY file: " + path_to_utf8(path));
    }

    // Read header line by line up to a 1 MiB cap.
    std::string header_buf;
    header_buf.reserve(4096);
    constexpr size_t kMaxHeaderBytes = 1024 * 1024;
    bool found_end = false;
    std::string line;
    int ch = 0;
    while ((ch = std::fgetc(fp.f)) != EOF) {
        header_buf.push_back(static_cast<char>(ch));
        if (header_buf.size() > kMaxHeaderBytes) {
            throw std::runtime_error("PLY header exceeds 1 MiB limit: " + path_to_utf8(path));
        }
        if (ch == '\n') {
            std::string trimmed = line;
            if (!trimmed.empty() && trimmed.back() == '\r') trimmed.pop_back();
            if (trimmed == "end_header") {
                found_end = true;
                break;
            }
            line.clear();
        } else {
            line.push_back(static_cast<char>(ch));
        }
    }
    if (!found_end) {
        throw std::runtime_error("Invalid PLY file (missing end_header): " + path_to_utf8(path));
    }
    result.header_bytes = static_cast<uint64_t>(header_buf.size());

    std::istringstream iss(header_buf);
    std::string first_line;
    if (!std::getline(iss, first_line)) {
        throw std::runtime_error("Empty PLY header: " + path_to_utf8(path));
    }
    if (!first_line.empty() && first_line.back() == '\r') first_line.pop_back();
    if (first_line != "ply") {
        throw std::runtime_error("Invalid PLY magic header: " + path_to_utf8(path));
    }

    bool is_binary_le = false;
    bool seen_vertex_element = false;
    std::string current_element;
    uint64_t vertex_count_u64 = 0;
    size_t current_offset = 0;
    std::map<std::string, PlyPropertyInfo> vertex_props;
    std::map<int, PlyPropertyInfo> rest_props;

    std::string hdr_line;
    while (std::getline(iss, hdr_line)) {
        if (!hdr_line.empty() && hdr_line.back() == '\r') hdr_line.pop_back();
        if (hdr_line.empty() || hdr_line == "end_header") continue;

        std::istringstream ls(hdr_line);
        std::string keyword;
        ls >> keyword;
        if (keyword == "comment") {
            std::string key, val;
            if (ls >> key >> val) {
                for (char& c : key) {
                    if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
                }
                auto parse_finite_double = [](const std::string& s, double& out) -> bool {
                    try {
                        size_t pos = 0;
                        double v = std::stod(s, &pos);
                        if (pos != s.size() || !std::isfinite(v)) return false;
                        out = v;
                        return true;
                    } catch (...) {
                        return false;
                    }
                };
                if (key == "epsg") {
                    bool all_digits = !val.empty();
                    for (char c : val) {
                        if (c < '0' || c > '9') { all_digits = false; break; }
                    }
                    if (all_digits) {
                        try {
                            int code = std::stoi(val);
                            if (code > 0 && code < 1000000) result.geo.epsg = code;
                        } catch (...) {}
                    }
                } else {
                    double dval = 0.0;
                    if (parse_finite_double(val, dval)) {
                        if (key == "offsetx") { result.geo.offset[0] = dval; result.geo.has_offset[0] = true; }
                        else if (key == "offsety") { result.geo.offset[1] = dval; result.geo.has_offset[1] = true; }
                        else if (key == "offsetz") { result.geo.offset[2] = dval; result.geo.has_offset[2] = true; }
                        else if (key == "shiftx") { result.geo.shift[0] = dval; result.geo.has_shift[0] = true; }
                        else if (key == "shifty") { result.geo.shift[1] = dval; result.geo.has_shift[1] = true; }
                        else if (key == "shiftz") { result.geo.shift[2] = dval; result.geo.has_shift[2] = true; }
                        else if (key == "scalex") { result.geo.scale[0] = dval; result.geo.has_scale[0] = true; }
                        else if (key == "scaley") { result.geo.scale[1] = dval; result.geo.has_scale[1] = true; }
                        else if (key == "scalez") { result.geo.scale[2] = dval; result.geo.has_scale[2] = true; }
                    }
                }
            }
            continue;
        } else if (keyword == "obj_info") {
            continue;
        } else if (keyword == "format") {
            std::string fmt, ver;
            ls >> fmt >> ver;
            if (fmt != "binary_little_endian") {
                throw std::runtime_error(
                    "Unsupported PLY format '" + fmt + "' (only binary_little_endian is supported): " +
                    path_to_utf8(path));
            }
            is_binary_le = true;
        } else if (keyword == "element") {
            std::string elem_name;
            uint64_t elem_count = 0;
            if (!(ls >> elem_name >> elem_count)) {
                throw std::runtime_error("Malformed PLY element declaration: " + hdr_line);
            }
            if (elem_name == "vertex") {
                if (seen_vertex_element) {
                    throw std::runtime_error("Duplicate vertex element in PLY: " + path_to_utf8(path));
                }
                seen_vertex_element = true;
                vertex_count_u64 = elem_count;
                current_offset = 0;
            }
            current_element = elem_name;
        } else if (keyword == "property") {
            if (current_element != "vertex") {
                // Non-vertex elements (if any appear after vertex) are ignored for vertex parsing;
                // however we only support vertex as the first data block so offsets remain exact.
                continue;
            }
            std::string type_tok;
            ls >> type_tok;
            if (type_tok == "list") {
                throw std::runtime_error(
                    "Unsupported list property in vertex element: " + path_to_utf8(path));
            }
            std::string prop_name;
            if (!(ls >> prop_name)) {
                throw std::runtime_error("Malformed PLY property declaration: " + hdr_line);
            }
            PlyScalarType stype{};
            if (!parse_scalar_type(type_tok, stype)) {
                throw std::runtime_error(
                    "Unsupported PLY scalar type '" + type_tok + "' for property '" + prop_name + "'");
            }
            if (vertex_props.count(prop_name) != 0) {
                throw std::runtime_error(
                    "Duplicate vertex property '" + prop_name + "' in PLY: " + path_to_utf8(path));
            }
            PlyPropertyInfo info;
            info.name = prop_name;
            info.type = stype;
            info.offset = current_offset;
            current_offset += scalar_size(stype);
            vertex_props.emplace(prop_name, info);

            int rest_idx = -1;
            if (parse_f_rest_index(prop_name, rest_idx)) {
                rest_props.emplace(rest_idx, info);
            }
        }
    }

    if (!is_binary_le) {
        throw std::runtime_error("PLY header missing format declaration: " + path_to_utf8(path));
    }
    if (!seen_vertex_element) {
        throw std::runtime_error("PLY header missing vertex element: " + path_to_utf8(path));
    }
    if (vertex_count_u64 == 0) {
        throw std::runtime_error("LOD " + std::to_string(lod_level) +
                                 " PLY has zero vertices: " + path_to_utf8(path));
    }
    if (vertex_count_u64 > std::numeric_limits<uint32_t>::max()) {
        throw std::runtime_error("PLY vertex count exceeds uint32_t limit: " + path_to_utf8(path));
    }
    if (current_offset == 0 || current_offset > std::numeric_limits<uint32_t>::max()) {
        throw std::runtime_error("Invalid PLY vertex stride: " + path_to_utf8(path));
    }

    result.vertex_count = static_cast<uint32_t>(vertex_count_u64);
    result.vertex_stride = static_cast<uint32_t>(current_offset);

    // Checked 64-bit byte-length validation before any allocation.
    uint64_t stride64 = static_cast<uint64_t>(result.vertex_stride);
    if (vertex_count_u64 > (std::numeric_limits<uint64_t>::max() - result.header_bytes) / stride64) {
        throw std::runtime_error("PLY vertex payload byte size overflow: " + path_to_utf8(path));
    }
    uint64_t required_bytes = result.header_bytes + vertex_count_u64 * stride64;
    if (result.file_size < required_bytes) {
        throw std::runtime_error(
            "Truncated PLY file (LOD " + std::to_string(lod_level) + "): header declares " +
            std::to_string(vertex_count_u64) + " vertices (" + std::to_string(required_bytes) +
            " bytes required), but file size is only " + std::to_string(result.file_size) + " bytes");
    }

    auto require_prop = [&](const std::string& name) -> PlyPropertyInfo {
        auto it = vertex_props.find(name);
        if (it == vertex_props.end()) {
            throw std::runtime_error(
                "PLY missing required Gaussian property '" + name + "': " + path_to_utf8(path));
        }
        return it->second;
    };

    result.x = require_prop("x");
    result.y = require_prop("y");
    result.z = require_prop("z");
    result.rot[0] = require_prop("rot_0");
    result.rot[1] = require_prop("rot_1");
    result.rot[2] = require_prop("rot_2");
    result.rot[3] = require_prop("rot_3");
    result.scale[0] = require_prop("scale_0");
    result.scale[1] = require_prop("scale_1");
    result.scale[2] = require_prop("scale_2");
    result.opacity = require_prop("opacity");
    result.f_dc[0] = require_prop("f_dc_0");
    result.f_dc[1] = require_prop("f_dc_1");
    result.f_dc[2] = require_prop("f_dc_2");

    // Validate contiguous f_rest_0..f_rest_{M-1}.
    int rest_count = static_cast<int>(rest_props.size());
    int bands = rest_count_to_sh_bands(rest_count);
    if (bands < 0) {
        throw std::runtime_error(
            "Unsupported f_rest_* count " + std::to_string(rest_count) +
            " (expected 0, 9, 24, or 45): " + path_to_utf8(path));
    }
    result.f_rest.reserve(static_cast<size_t>(rest_count));
    for (int i = 0; i < rest_count; ++i) {
        auto it = rest_props.find(i);
        if (it == rest_props.end()) {
            throw std::runtime_error(
                "Non-contiguous f_rest_* properties (missing f_rest_" + std::to_string(i) +
                "): " + path_to_utf8(path));
        }
        result.f_rest.push_back(it->second);
    }
    result.sh_bands = bands;
    result.sh_rest_count = rest_count;

    return result;
}

void read_ply_positions(
    const PlyLodFile& file,
    float* out_x,
    float* out_y,
    float* out_z) {
    ScopedFile fp(open_file_ro(file.path));
    if (!fp.f) {
        throw std::runtime_error("Failed to open PLY file for positions: " + path_to_utf8(file.path));
    }
    if (!seek64(fp.f, file.header_bytes)) {
        throw std::runtime_error("Failed to seek to PLY vertex payload: " + path_to_utf8(file.path));
    }

    constexpr uint32_t kBatchVertices = 65536;
    std::vector<uint8_t> buf(static_cast<size_t>(kBatchVertices) * file.vertex_stride);
    uint32_t remaining = file.vertex_count;
    uint32_t row_base = 0;

    while (remaining > 0) {
        uint32_t batch = std::min(remaining, kBatchVertices);
        size_t bytes_to_read = static_cast<size_t>(batch) * file.vertex_stride;
        if (std::fread(buf.data(), 1, bytes_to_read, fp.f) != bytes_to_read) {
            throw std::runtime_error("Unexpected EOF while reading PLY positions: " + path_to_utf8(file.path));
        }
        for (uint32_t i = 0; i < batch; ++i) {
            const uint8_t* rec = buf.data() + static_cast<size_t>(i) * file.vertex_stride;
            float px = read_scalar_as_float(rec, file.x);
            float py = read_scalar_as_float(rec, file.y);
            float pz = read_scalar_as_float(rec, file.z);
            if (!std::isfinite(px) || !std::isfinite(py) || !std::isfinite(pz)) {
                throw std::runtime_error(
                    "LOD " + std::to_string(file.lod_level) + " gaussian " +
                    std::to_string(row_base + i) + " has a non-finite position");
            }
            out_x[row_base + i] = px;
            out_y[row_base + i] = py;
            out_z[row_base + i] = pz;
        }
        row_base += batch;
        remaining -= batch;
    }
}

void validate_gaussian_values(
    const GatheredUnitData& data,
    int lod_level,
    const uint32_t* local_rows) {
    const uint32_t n = data.count;
    const int rest_count = data.sh_rest_count;
    for (uint32_t i = 0; i < n; ++i) {
        const uint32_t row = local_rows ? local_rows[i] : i;
        const float* p = &data.pos[static_cast<size_t>(i) * 3];
        if (!std::isfinite(p[0]) || !std::isfinite(p[1]) || !std::isfinite(p[2])) {
            throw std::runtime_error("LOD " + std::to_string(lod_level) + " gaussian " +
                                     std::to_string(row) + " has a non-finite position");
        }
        const float* r = &data.rot[static_cast<size_t>(i) * 4];
        if (!std::isfinite(r[0]) || !std::isfinite(r[1]) || !std::isfinite(r[2]) || !std::isfinite(r[3])) {
            throw std::runtime_error("LOD " + std::to_string(lod_level) + " gaussian " +
                                     std::to_string(row) + " has a non-finite rotation");
        }
        if (r[0] == 0.0f && r[1] == 0.0f && r[2] == 0.0f && r[3] == 0.0f) {
            throw std::runtime_error("LOD " + std::to_string(lod_level) + " gaussian " +
                                     std::to_string(row) + " has a zero-norm rotation");
        }
        const float* s = &data.scale[static_cast<size_t>(i) * 3];
        for (int a = 0; a < 3; ++a) {
            if (!std::isfinite(s[a]) && !(std::isinf(s[a]) && s[a] < 0.0f)) {
                throw std::runtime_error("LOD " + std::to_string(lod_level) + " gaussian " +
                                         std::to_string(row) + " has a non-finite scale");
            }
        }
        const float op = data.opacity[i];
        if (!std::isfinite(op) && !(std::isinf(op) && op > 0.0f)) {
            throw std::runtime_error("LOD " + std::to_string(lod_level) + " gaussian " +
                                     std::to_string(row) + " has a non-finite opacity");
        }
        const float* dc = &data.f_dc[static_cast<size_t>(i) * 3];
        if (!std::isfinite(dc[0]) || !std::isfinite(dc[1]) || !std::isfinite(dc[2])) {
            throw std::runtime_error("LOD " + std::to_string(lod_level) + " gaussian " +
                                     std::to_string(row) + " has a non-finite color or SH coefficient");
        }
        if (rest_count > 0) {
            const float* sh = &data.f_rest[static_cast<size_t>(i) * static_cast<size_t>(rest_count)];
            for (int c = 0; c < rest_count; ++c) {
                if (!std::isfinite(sh[c])) {
                    throw std::runtime_error("LOD " + std::to_string(lod_level) + " gaussian " +
                                             std::to_string(row) + " has a non-finite color or SH coefficient");
                }
            }
        }
    }
}

void gather_ply_records(
    const PlyLodFile& file,
    const uint32_t* local_indices,
    uint32_t count,
    int target_sh_bands,
    bool validate_values,
    GatheredUnitData& out) {
    int eff_bands = file.sh_bands;
    if (target_sh_bands >= 0 && target_sh_bands < eff_bands) {
        eff_bands = target_sh_bands;
    }
    int eff_rest = sh_bands_to_rest_count(eff_bands);
    if (eff_rest < 0) {
        throw std::runtime_error("Invalid target SH bands: " + std::to_string(eff_bands));
    }

    out.count = count;
    out.sh_bands = eff_bands;
    out.sh_rest_count = eff_rest;
    out.pos.resize(static_cast<size_t>(count) * 3);
    out.rot.resize(static_cast<size_t>(count) * 4);
    out.scale.resize(static_cast<size_t>(count) * 3);
    out.opacity.resize(static_cast<size_t>(count));
    out.f_dc.resize(static_cast<size_t>(count) * 3);
    out.f_rest.resize(static_cast<size_t>(count) * static_cast<size_t>(eff_rest));

    if (count == 0) return;

    // Sort (source_row, dst_slot) by source_row ascending so disk reads are sequential & coalesced.
    struct GatherItem {
        uint32_t src_row;
        uint32_t dst_slot;
    };
    std::vector<GatherItem> items(count);
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t row = local_indices[i];
        if (row >= file.vertex_count) {
            throw std::runtime_error("Gather row index out of range for LOD " +
                                     std::to_string(file.lod_level));
        }
        items[i] = {row, i};
    }
    std::sort(items.begin(), items.end(), [](const GatherItem& a, const GatherItem& b) {
        return a.src_row < b.src_row;
    });

    ScopedFile fp(open_file_ro(file.path));
    if (!fp.f) {
        throw std::runtime_error("Failed to open PLY file for gather: " + path_to_utf8(file.path));
    }

    const uint64_t stride = file.vertex_stride;
    constexpr uint64_t kMaxRunBytes = 8ULL * 1024ULL * 1024ULL;  // 8 MiB read buffer cap
    constexpr uint64_t kMaxGapBytes = 32ULL * 1024ULL;           // coalesce gaps <= 32 KiB
    const uint64_t max_run_rows = std::max<uint64_t>(1, kMaxRunBytes / stride);
    const uint64_t max_gap_rows = std::max<uint64_t>(1, kMaxGapBytes / stride);

    // Precompute f_rest slice mapping (preserves RGB channel layout when reducing SH bands).
    const int src_coeffs_per_ch = file.sh_rest_count / 3;
    const int dst_coeffs_per_ch = eff_rest / 3;
    std::vector<PlyPropertyInfo> active_rest_props;
    active_rest_props.reserve(static_cast<size_t>(eff_rest));
    for (int ch = 0; ch < 3; ++ch) {
        for (int j = 0; j < dst_coeffs_per_ch; ++j) {
            active_rest_props.push_back(file.f_rest[static_cast<size_t>(ch * src_coeffs_per_ch + j)]);
        }
    }

    std::vector<uint8_t> io_buf;
    uint32_t idx = 0;
    while (idx < count) {
        const uint32_t run_start_row = items[idx].src_row;
        uint32_t run_end_row = run_start_row;
        uint32_t next_idx = idx + 1;

        while (next_idx < count) {
            const uint32_t candidate = items[next_idx].src_row;
            if (candidate < run_end_row) {
                ++next_idx;
                continue;
            }
            const uint64_t gap = static_cast<uint64_t>(candidate - run_end_row);
            const uint64_t new_span = static_cast<uint64_t>(candidate - run_start_row) + 1ULL;
            if (gap <= max_gap_rows && new_span <= max_run_rows) {
                run_end_row = candidate;
                ++next_idx;
            } else {
                break;
            }
        }

        const uint64_t span_rows = static_cast<uint64_t>(run_end_row - run_start_row) + 1ULL;
        const size_t bytes_to_read = static_cast<size_t>(span_rows * stride);
        if (io_buf.size() < bytes_to_read) {
            io_buf.resize(bytes_to_read);
        }

        const uint64_t file_offset = file.header_bytes + static_cast<uint64_t>(run_start_row) * stride;
        if (!seek64(fp.f, file_offset) ||
            std::fread(io_buf.data(), 1, bytes_to_read, fp.f) != bytes_to_read) {
            throw std::runtime_error("I/O error while gathering PLY records: " + path_to_utf8(file.path));
        }

        for (uint32_t k = idx; k < next_idx; ++k) {
            const uint32_t rel = items[k].src_row - run_start_row;
            const uint32_t slot = items[k].dst_slot;
            const uint8_t* rec = io_buf.data() + static_cast<size_t>(rel) * file.vertex_stride;

            out.pos[static_cast<size_t>(slot) * 3 + 0] = read_scalar_as_float(rec, file.x);
            out.pos[static_cast<size_t>(slot) * 3 + 1] = read_scalar_as_float(rec, file.y);
            out.pos[static_cast<size_t>(slot) * 3 + 2] = read_scalar_as_float(rec, file.z);

            for (int r = 0; r < 4; ++r) {
                out.rot[static_cast<size_t>(slot) * 4 + static_cast<size_t>(r)] =
                    read_scalar_as_float(rec, file.rot[static_cast<size_t>(r)]);
            }
            for (int s = 0; s < 3; ++s) {
                out.scale[static_cast<size_t>(slot) * 3 + static_cast<size_t>(s)] =
                    read_scalar_as_float(rec, file.scale[static_cast<size_t>(s)]);
            }
            out.opacity[slot] = read_scalar_as_float(rec, file.opacity);

            for (int c = 0; c < 3; ++c) {
                out.f_dc[static_cast<size_t>(slot) * 3 + static_cast<size_t>(c)] =
                    read_scalar_as_float(rec, file.f_dc[static_cast<size_t>(c)]);
            }
            if (eff_rest > 0) {
                float* dst_sh = &out.f_rest[static_cast<size_t>(slot) * static_cast<size_t>(eff_rest)];
                for (int c = 0; c < eff_rest; ++c) {
                    dst_sh[c] = read_scalar_as_float(rec, active_rest_props[static_cast<size_t>(c)]);
                }
            }
        }

        idx = next_idx;
    }

    if (validate_values) {
        validate_gaussian_values(out, file.lod_level, local_indices);
    }
}

}  // namespace sog
