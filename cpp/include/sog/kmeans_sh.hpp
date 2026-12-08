// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace sog {

enum class ShSearchMode : uint8_t {
    Ivf,    // Two-level IVF coarse-to-fine nearest neighbor (CPU fast)
    Exact,  // Exact KD-tree nearest neighbor (CPU exact)
};

enum class GpuMode : uint8_t {
    Auto,   // Use CUDA GPU if compiled & available at runtime, else CPU
    Cuda,   // Require CUDA GPU (fail if unavailable)
    Cpu,    // Force CPU execution
};

struct KMeansResult {
    uint32_t num_centroids = 0;
    uint32_t dims = 0;
    std::vector<float> centroids;   // num_centroids * dims (row-major)
    std::vector<uint16_t> labels;   // num_rows (always original fine centroid IDs in [0, k))
};

// Runtime CUDA GPU probe. Returns true iff compiled with CUDA and at least one CUDA device is usable.
bool is_cuda_gpu_available(std::string* device_info = nullptr);

// Compute SOG v2 SH palette size for `num_rows` (> 0):
// largest power of 2 <= num_rows, capped at 65536.
uint32_t compute_sh_palette_size(uint32_t num_rows);

// Exact cuBLAS GPU Lloyd k-means (implemented in kmeans_sh_cuda.cu when GAUSSIAN_SOG_HAS_CUDA=1).
KMeansResult kmeans_sh_cuda(
    const float* points,
    uint32_t num_rows,
    uint32_t dims,
    uint32_t k,
    uint32_t iterations,
    uint64_t seed);

// Multi-threaded Lloyd k-means over row-major interleaved float32 points (num_rows x dims):
// - Preserves identity fast-path when num_rows <= k
// - Uses CUDA exact cuBLAS path when enabled and available
// - Otherwise uses CPU contiguous flat scan (k <= 512), IVF, or KD-tree Exact
KMeansResult kmeans_sh_interleaved(
    const float* points,
    uint32_t num_rows,
    uint32_t dims,
    uint32_t k,
    uint32_t iterations,
    uint32_t num_threads,
    uint64_t seed,
    ShSearchMode search_mode = ShSearchMode::Ivf,
    uint32_t ivf_nprobe = 12,
    GpuMode gpu_mode = GpuMode::Auto);

}  // namespace sog
