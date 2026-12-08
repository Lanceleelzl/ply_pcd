// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <cstdint>
#include <filesystem>
#include <string>
#include <vector>

#include "sog/kmeans_sh.hpp"
#include "sog/ply_lod_reader.hpp"

namespace sog {

struct SogEncodeOptions {
    uint32_t sh_iterations = 10;
    ShSearchMode sh_search = ShSearchMode::Ivf;
    uint32_t ivf_nprobe = 12;
    GpuMode gpu_mode = GpuMode::Auto;
    uint32_t num_threads = 1;
    uint64_t seed = 0x50670001ULL;
    std::string generator = "gaussian_sog_worker v0.1.0";
};

struct SogUnitStats {
    uint32_t count = 0;
    uint32_t width = 0;
    uint32_t height = 0;
    uint64_t bytes_written = 0;
};

// Compute SOG v2 main texture dimensions (multiple of 4, <= 16383).
// Throws std::runtime_error if num_rows == 0 or dimensions exceed 16383.
void compute_sog_texture_dims(uint32_t num_rows, uint32_t& out_width, uint32_t& out_height);

// Encode a single gathered file unit (already in final write order) into `unit_dir`
// (writing means_l/u, quats, scales, sh0, optional shN_centroids/labels, and meta.json).
SogUnitStats encode_sog_unit(
    const GatheredUnitData& unit_data,
    const std::filesystem::path& unit_dir,
    const SogEncodeOptions& options);

// Encode raw RGBA buffer to lossless WebP bytes via libwebp.
std::vector<uint8_t> encode_lossless_webp_rgba(
    const uint8_t* rgba,
    uint32_t width,
    uint32_t height);

// Decode WebP bytes to RGBA (used by unit tests & self-checks).
std::vector<uint8_t> decode_webp_rgba(
    const uint8_t* webp_data,
    size_t size,
    uint32_t& out_width,
    uint32_t& out_height);

}  // namespace sog
