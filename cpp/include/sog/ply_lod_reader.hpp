// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <array>
#include <cstdint>
#include <filesystem>
#include <string>
#include <vector>

namespace sog {

enum class PlyScalarType : uint8_t {
    Int8,
    UInt8,
    Int16,
    UInt16,
    Int32,
    UInt32,
    Float32,
    Float64,
};

struct PlyPropertyInfo {
    std::string name;
    PlyScalarType type = PlyScalarType::Float32;
    size_t offset = 0;
};

struct PlyGeoHints {
    int epsg = 0;  // 0 if absent or invalid
    std::array<double, 3> offset = {0.0, 0.0, 0.0};
    std::array<bool, 3> has_offset = {false, false, false};
    std::array<double, 3> shift = {0.0, 0.0, 0.0};
    std::array<bool, 3> has_shift = {false, false, false};
    std::array<double, 3> scale = {1.0, 1.0, 1.0};
    std::array<bool, 3> has_scale = {false, false, false};
};

struct PlyLodFile {
    int lod_level = 0;
    std::filesystem::path path;
    uint64_t header_bytes = 0;
    uint64_t file_size = 0;
    uint32_t vertex_count = 0;
    uint32_t vertex_stride = 0;
    int sh_bands = 0;       // 0, 1, 2, or 3
    int sh_rest_count = 0;  // 0, 9, 24, or 45
    PlyGeoHints geo;

    PlyPropertyInfo x, y, z;
    std::array<PlyPropertyInfo, 4> rot;    // rot_0..rot_3
    std::array<PlyPropertyInfo, 3> scale;  // scale_0..scale_2
    PlyPropertyInfo opacity;
    std::array<PlyPropertyInfo, 3> f_dc;   // f_dc_0..f_dc_2
    std::vector<PlyPropertyInfo> f_rest;   // f_rest_0..f_rest_{M-1}
};

struct GatheredUnitData {
    uint32_t count = 0;
    int sh_bands = 0;
    int sh_rest_count = 0;

    std::vector<float> pos;      // count * 3 (x, y, z)
    std::vector<float> rot;      // count * 4 (rot_0..rot_3)
    std::vector<float> scale;    // count * 3 (scale_0..scale_2)
    std::vector<float> opacity;  // count
    std::vector<float> f_dc;     // count * 3 (f_dc_0..f_dc_2)
    std::vector<float> f_rest;   // count * sh_rest_count (interleaved per gaussian)
};

// Parse and validate a binary_little_endian Gaussian PLY file header & file length.
// Throws std::runtime_error on any format, missing-field, or truncation error.
PlyLodFile open_ply_lod_file(const std::filesystem::path& path, int lod_level);

// Stream-read all vertex (x, y, z) positions into out_x, out_y, out_z (appended starting at base_offset).
// Validates that all positions are finite.
void read_ply_positions(
    const PlyLodFile& file,
    float* out_x,
    float* out_y,
    float* out_z);

// Bounded-batch sorted gather: reads records for `local_indices` (length `count`) into `out`.
// `target_sh_bands`: -1 to keep file.sh_bands, or 0..3 (clamped to file.sh_bands) with proper RGB channel slicing.
// If `validate_values` is true, validates geometry & color using the exact splat-transform v3.4.2 contract.
void gather_ply_records(
    const PlyLodFile& file,
    const uint32_t* local_indices,
    uint32_t count,
    int target_sh_bands,
    bool validate_values,
    GatheredUnitData& out);

// Validate geometry and color arrays against splat-transform v3.4.2 rules:
// - pos, rot, f_dc, f_rest must be finite
// - rot must not be all-zero
// - scale may be -Inf (reject +Inf and NaN)
// - opacity may be +Inf (reject -Inf and NaN)
void validate_gaussian_values(
    const GatheredUnitData& data,
    int lod_level,
    const uint32_t* local_rows);

// Helper: convert UTF-8 std::string to std::filesystem::path safely on Windows & POSIX.
std::filesystem::path path_from_utf8(const std::string& utf8);
std::string path_to_utf8(const std::filesystem::path& path);

}  // namespace sog
