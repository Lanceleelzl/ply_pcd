// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <cstdint>
#include <filesystem>
#include <functional>
#include <string>
#include <vector>

#include "sog/kmeans_sh.hpp"

namespace sog {

struct LodInputSpec {
    int lod_level = 0;
    std::filesystem::path path;
};

struct StreamedSogOptions {
    std::vector<LodInputSpec> inputs;
    std::filesystem::path output_meta_path;  // path to lod-meta.json
    uint32_t chunk_count_k = 512;
    float chunk_extent = 16.0f;
    uint32_t chunk_min_k = 8;
    uint32_t sh_iterations = 10;
    int sh_bands = -1;       // -1 = keep source
    ShSearchMode sh_search = ShSearchMode::Ivf;
    uint32_t ivf_nprobe = 12;
    GpuMode gpu_mode = GpuMode::Auto;
    uint32_t num_threads = 0;  // 0 = hardware_concurrency
    uint64_t seed = 0x50670001ULL;
    std::string generator = "gaussian_sog_worker v0.1.0";
    std::function<void(const std::string& phase, int percent)> progress_cb;
};

struct StreamedSogSummary {
    int lod_levels = 0;
    uint64_t total_count = 0;
    std::vector<uint64_t> counts;
    uint32_t num_units = 0;
    uint64_t total_bytes_written = 0;
};

// End-to-end pipeline: reads LOD PLY inputs and writes Streamed SOG (lod-meta.json + unit directories).
StreamedSogSummary write_streamed_sog(const StreamedSogOptions& options);

}  // namespace sog
