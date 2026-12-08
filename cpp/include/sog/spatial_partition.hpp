// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <array>
#include <cstdint>
#include <map>
#include <memory>
#include <string>
#include <vector>

#include "sog/ply_lod_reader.hpp"

namespace sog {

struct Aabb {
    std::array<float, 3> min;
    std::array<float, 3> max;
};

struct LodLeafRef {
    int file_index = 0;
    uint32_t offset = 0;
    uint32_t count = 0;
};

struct StreamTreeNode {
    Aabb bound{};
    bool is_leaf = false;
    std::unique_ptr<StreamTreeNode> left;
    std::unique_ptr<StreamTreeNode> right;
    std::map<int, LodLeafRef> lods;  // ordered by lod level
};

struct FileUnitPlan {
    int lod_level = 0;
    int unit_in_lod = 0;
    int file_index = 0;
    std::string filename;  // e.g. "0_0/meta.json"
    uint32_t total_count = 0;
    // Each subunit is a contiguous slice of flat indices belonging to one leaf.
    std::vector<std::vector<uint32_t>> subunits;
};

struct PartitionOptions {
    uint32_t chunk_count_k = 512;   // binSize = chunk_count_k * 1024
    float chunk_extent = 16.0f;     // world units
    uint32_t chunk_min_k = 8;       // binMin = chunk_min_k * 1024
    int target_sh_bands = -1;       // -1 = keep source
};

struct LodPartitionResult {
    int lod_levels = 0;
    uint64_t total_count = 0;
    std::vector<uint64_t> counts;       // per LOD
    std::vector<std::string> filenames; // indexed by file_index
    std::unique_ptr<StreamTreeNode> root;
    std::vector<FileUnitPlan> units;    // non-empty units only, in deterministic order
};

// Compute rotated local-box AABB for a batch of Gaussians (exact match to splat-transform accumulateBound).
// Returns true if at least one finite box was accumulated; false if all boxes overflowed.
bool accumulate_rotated_box_bound(
    const float* pos,
    const float* rot,
    const float* scale,
    uint32_t count,
    std::array<double, 3>& out_min,
    std::array<double, 3>& out_max);

// Sort `indices[0..count)` in place by 3D Morton code (exact match to splat-transform sortMortonColumns):
// recomputes axis bounds over the slice, stable-sorts by 30-bit Morton code, and recursively refines
// equal-code buckets with length > 256.
void sort_morton_subset(
    const float* x,
    const float* y,
    const float* z,
    uint32_t* indices,
    uint32_t count);

// Build BTree over all LOD centroids, partition into Streamed SOG tree & file unit plans,
// validate all Gaussian values, and compute rotated-box leaf bounds.
LodPartitionResult build_lod_partition(
    const std::vector<PlyLodFile>& files,
    const std::vector<float>& slim_x,
    const std::vector<float>& slim_y,
    const std::vector<float>& slim_z,
    const std::vector<uint64_t>& cum_offsets,
    const PartitionOptions& options);

}  // namespace sog
