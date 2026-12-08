// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <cstdint>
#include <vector>

namespace sog {

struct Quantize1DResult {
    std::vector<float> centroids;              // length k (default 256), ascending
    std::vector<std::vector<uint8_t>> labels;  // [num_columns][num_rows]
};

// Exact C++ port of splat-transform v3.4.2 quantize1dColumns + quantizeFinite:
// - Pools all columns into a 1D array
// - Reserves slot 0 for -Inf and/or slot k-1 for +Inf only if present (finite extreme +/- 20)
// - Builds blended uniform/quantile histogram (H = min(1024, N_finite)) weighted by count^alpha
// - Runs DP optimal segmentation for finite centroids, pads remaining slots with last centroid
// - Assigns each point to nearest centroid via binary search (midpoint tie goes right)
Quantize1DResult quantize_1d_columns(
    const std::vector<const float*>& columns,
    uint32_t num_rows,
    uint32_t k = 256,
    double alpha = 0.5);

}  // namespace sog
