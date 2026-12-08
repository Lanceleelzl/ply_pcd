// SPDX-License-Identifier: GPL-3.0-or-later
#include "sog/spatial_partition.hpp"

#include <algorithm>
#include <cmath>
#include <functional>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <unordered_map>

namespace sog {

namespace {

inline uint32_t part1by2(uint32_t n) {
    n &= 0x000003ffu;
    n = (n ^ (n << 16)) & 0xff0000ffu;
    n = (n ^ (n << 8)) & 0x0300f00fu;
    n = (n ^ (n << 4)) & 0x030c30c3u;
    n = (n ^ (n << 2)) & 0x09249249u;
    return n;
}

inline uint32_t encode_morton3(uint32_t x, uint32_t y, uint32_t z) {
    return (part1by2(z) << 2) | (part1by2(y) << 1) | part1by2(x);
}

struct BTreeNode {
    uint32_t count = 0;
    Aabb aabb{};
    uint32_t start = 0;  // slice in flat index array
    bool is_leaf = false;
    std::unique_ptr<BTreeNode> left;
    std::unique_ptr<BTreeNode> right;
};

Aabb compute_centroid_aabb(
    const float* x,
    const float* y,
    const float* z,
    const uint32_t* indices,
    uint32_t count) {
    Aabb box;
    box.min = {std::numeric_limits<float>::infinity(),
               std::numeric_limits<float>::infinity(),
               std::numeric_limits<float>::infinity()};
    box.max = {-std::numeric_limits<float>::infinity(),
               -std::numeric_limits<float>::infinity(),
               -std::numeric_limits<float>::infinity()};
    for (uint32_t i = 0; i < count; ++i) {
        const uint32_t idx = indices[i];
        const float px = x[idx];
        const float py = y[idx];
        const float pz = z[idx];
        if (px < box.min[0]) box.min[0] = px;
        if (py < box.min[1]) box.min[1] = py;
        if (pz < box.min[2]) box.min[2] = pz;
        if (px > box.max[0]) box.max[0] = px;
        if (py > box.max[1]) box.max[1] = py;
        if (pz > box.max[2]) box.max[2] = pz;
    }
    return box;
}

int largest_axis(const Aabb& box) {
    const float dx = box.max[0] - box.min[0];
    const float dy = box.max[1] - box.min[1];
    const float dz = box.max[2] - box.min[2];
    if (dx >= dy && dx >= dz) return 0;
    if (dy >= dz) return 1;
    return 2;
}

float largest_dim(const Aabb& box) {
    const float dx = box.max[0] - box.min[0];
    const float dy = box.max[1] - box.min[1];
    const float dz = box.max[2] - box.min[2];
    return std::max(dx, std::max(dy, dz));
}

Aabb union_aabb(const Aabb& a, const Aabb& b) {
    Aabb out;
    for (int i = 0; i < 3; ++i) {
        out.min[i] = std::min(a.min[i], b.min[i]);
        out.max[i] = std::max(a.max[i], b.max[i]);
    }
    return out;
}

std::unique_ptr<BTreeNode> build_btree(
    const float* x,
    const float* y,
    const float* z,
    std::vector<uint32_t>& all_indices,
    uint32_t start,
    uint32_t count) {
    auto node = std::make_unique<BTreeNode>();
    node->start = start;
    node->count = count;
    node->aabb = compute_centroid_aabb(x, y, z, all_indices.data() + start, count);

    if (count <= 256) {
        node->is_leaf = true;
        return node;
    }

    const int axis = largest_axis(node->aabb);
    const float* col = axis == 0 ? x : (axis == 1 ? y : z);
    const uint32_t mid = count >> 1;

    auto begin_it = all_indices.begin() + static_cast<ptrdiff_t>(start);
    auto mid_it = begin_it + static_cast<ptrdiff_t>(mid);
    auto end_it = begin_it + static_cast<ptrdiff_t>(count);

    std::nth_element(begin_it, mid_it, end_it, [col](uint32_t a, uint32_t b) {
        return col[a] < col[b];
    });

    node->left = build_btree(x, y, z, all_indices, start, mid);
    node->right = build_btree(x, y, z, all_indices, start + mid, count - mid);
    return node;
}

}  // namespace

bool accumulate_rotated_box_bound(
    const float* pos,
    const float* rot,
    const float* scale,
    uint32_t count,
    std::array<double, 3>& out_min,
    std::array<double, 3>& out_max) {
    bool any_valid = false;
    for (uint32_t i = 0; i < count; ++i) {
        const double px = static_cast<double>(pos[static_cast<size_t>(i) * 3 + 0]);
        const double py = static_cast<double>(pos[static_cast<size_t>(i) * 3 + 1]);
        const double pz = static_cast<double>(pos[static_cast<size_t>(i) * 3 + 2]);

        // PLY stores (rot_0=w, rot_1=x, rot_2=y, rot_3=z); PlayCanvas Quat is (x, y, z, w).
        const double qw = static_cast<double>(rot[static_cast<size_t>(i) * 4 + 0]);
        const double qx = static_cast<double>(rot[static_cast<size_t>(i) * 4 + 1]);
        const double qy = static_cast<double>(rot[static_cast<size_t>(i) * 4 + 2]);
        const double qz = static_cast<double>(rot[static_cast<size_t>(i) * 4 + 3]);

        const double len = std::sqrt(qx * qx + qy * qy + qz * qz + qw * qw);
        if (!(len > 0.0) || !std::isfinite(len)) {
            continue;
        }
        const double inv = 1.0 / len;
        const double x = qx * inv;
        const double y = qy * inv;
        const double z = qz * inv;
        const double w = qw * inv;

        // 3x3 rotation matrix from unit quaternion (x, y, z, w).
        const double xx = x * x, yy = y * y, zz = z * z;
        const double xy = x * y, xz = x * z, yz = y * z;
        const double wx = w * x, wy = w * y, wz = w * z;

        const double r00 = 1.0 - 2.0 * (yy + zz);
        const double r01 = 2.0 * (xy - wz);
        const double r02 = 2.0 * (xz + wy);

        const double r10 = 2.0 * (xy + wz);
        const double r11 = 1.0 - 2.0 * (xx + zz);
        const double r12 = 2.0 * (yz - wx);

        const double r20 = 2.0 * (xz - wy);
        const double r21 = 2.0 * (yz + wx);
        const double r22 = 1.0 - 2.0 * (xx + yy);

        const double sx = std::exp(static_cast<double>(scale[static_cast<size_t>(i) * 3 + 0]));
        const double sy = std::exp(static_cast<double>(scale[static_cast<size_t>(i) * 3 + 1]));
        const double sz = std::exp(static_cast<double>(scale[static_cast<size_t>(i) * 3 + 2]));

        // Rotated local-box half-extents: e_i = sum_j |R_ij| * s_j (matches setFromTransformedAabb).
        const double ex = std::fabs(r00) * sx + std::fabs(r01) * sy + std::fabs(r02) * sz;
        const double ey = std::fabs(r10) * sx + std::fabs(r11) * sy + std::fabs(r12) * sz;
        const double ez = std::fabs(r20) * sx + std::fabs(r21) * sy + std::fabs(r22) * sz;

        const double min_x = px - ex, max_x = px + ex;
        const double min_y = py - ey, max_y = py + ey;
        const double min_z = pz - ez, max_z = pz + ez;

        if (!std::isfinite(min_x) || !std::isfinite(min_y) || !std::isfinite(min_z) ||
            !std::isfinite(max_x) || !std::isfinite(max_y) || !std::isfinite(max_z)) {
            continue;
        }

        if (min_x < out_min[0]) out_min[0] = min_x;
        if (min_y < out_min[1]) out_min[1] = min_y;
        if (min_z < out_min[2]) out_min[2] = min_z;
        if (max_x > out_max[0]) out_max[0] = max_x;
        if (max_y > out_max[1]) out_max[1] = max_y;
        if (max_z > out_max[2]) out_max[2] = max_z;
        any_valid = true;
    }
    return any_valid;
}

void sort_morton_subset(
    const float* x,
    const float* y,
    const float* z,
    uint32_t* indices,
    uint32_t count) {
    if (count <= 1) return;

    float min_x = std::numeric_limits<float>::infinity();
    float max_x = -std::numeric_limits<float>::infinity();
    float min_y = std::numeric_limits<float>::infinity();
    float max_y = -std::numeric_limits<float>::infinity();
    float min_z = std::numeric_limits<float>::infinity();
    float max_z = -std::numeric_limits<float>::infinity();

    for (uint32_t i = 0; i < count; ++i) {
        const uint32_t g = indices[i];
        if (x[g] < min_x) min_x = x[g];
        if (x[g] > max_x) max_x = x[g];
        if (y[g] < min_y) min_y = y[g];
        if (y[g] > max_y) max_y = y[g];
        if (z[g] < min_z) min_z = z[g];
        if (z[g] > max_z) max_z = z[g];
    }

    const double span_x = static_cast<double>(max_x) - static_cast<double>(min_x);
    const double span_y = static_cast<double>(max_y) - static_cast<double>(min_y);
    const double span_z = static_cast<double>(max_z) - static_cast<double>(min_z);

    if (span_x == 0.0 && span_y == 0.0 && span_z == 0.0) {
        return;
    }

    const double xmul = span_x == 0.0 ? 0.0 : 1024.0 / span_x;
    const double ymul = span_y == 0.0 ? 0.0 : 1024.0 / span_y;
    const double zmul = span_z == 0.0 ? 0.0 : 1024.0 / span_z;

    struct CodeEntry {
        uint32_t code;
        uint32_t index;
    };
    std::vector<CodeEntry> entries(count);
    for (uint32_t i = 0; i < count; ++i) {
        const uint32_t g = indices[i];
        const uint32_t ix = static_cast<uint32_t>(
            std::min(1023.0, std::floor((static_cast<double>(x[g]) - static_cast<double>(min_x)) * xmul)));
        const uint32_t iy = static_cast<uint32_t>(
            std::min(1023.0, std::floor((static_cast<double>(y[g]) - static_cast<double>(min_y)) * ymul)));
        const uint32_t iz = static_cast<uint32_t>(
            std::min(1023.0, std::floor((static_cast<double>(z[g]) - static_cast<double>(min_z)) * zmul)));
        entries[i] = {encode_morton3(ix, iy, iz), g};
    }

    std::stable_sort(entries.begin(), entries.end(), [](const CodeEntry& a, const CodeEntry& b) {
        return a.code < b.code;
    });

    for (uint32_t i = 0; i < count; ++i) {
        indices[i] = entries[i].index;
    }

    // Recursively refine equal-code buckets with length > 256.
    uint32_t start = 0;
    while (start < count) {
        uint32_t end = start + 1;
        while (end < count && entries[end].code == entries[start].code) {
            ++end;
        }
        if (end - start > 256) {
            // Only recurse if the bucket isn't the entire set with identical code & no further span.
            if (end - start < count) {
                sort_morton_subset(x, y, z, indices + start, end - start);
            } else {
                // All points fell into one Morton bin (e.g., extreme outlier or identical quantized coords):
                // check if sub-span actually shrinks before recursing.
                float sub_min_x = std::numeric_limits<float>::infinity();
                float sub_max_x = -std::numeric_limits<float>::infinity();
                for (uint32_t k = start; k < end; ++k) {
                    const float vx = x[indices[k]];
                    if (vx < sub_min_x) sub_min_x = vx;
                    if (vx > sub_max_x) sub_max_x = vx;
                }
                if ((static_cast<double>(sub_max_x) - static_cast<double>(sub_min_x)) < span_x * 0.5) {
                    sort_morton_subset(x, y, z, indices + start, end - start);
                }
            }
        }
        start = end;
    }
}

LodPartitionResult build_lod_partition(
    const std::vector<PlyLodFile>& files,
    const std::vector<float>& slim_x,
    const std::vector<float>& slim_y,
    const std::vector<float>& slim_z,
    const std::vector<uint64_t>& cum_offsets,
    const PartitionOptions& options) {
    const int num_lods = static_cast<int>(files.size());
    const uint64_t total_n64 = cum_offsets.back();
    if (total_n64 == 0 || total_n64 > std::numeric_limits<uint32_t>::max()) {
        throw std::runtime_error("Total Gaussian count across LODs must be in [1, UINT32_MAX]");
    }
    const uint32_t total_n = static_cast<uint32_t>(total_n64);

    std::vector<uint32_t> all_indices(total_n);
    std::iota(all_indices.begin(), all_indices.end(), 0u);

    auto btree_root = build_btree(slim_x.data(), slim_y.data(), slim_z.data(), all_indices, 0, total_n);

    const uint32_t bin_size = options.chunk_count_k * 1024u;
    const float bin_dim = options.chunk_extent;
    const uint32_t bin_min = options.chunk_min_k * 1024u;

    auto lod_of = [&](uint32_t flat_idx) -> int {
        for (int l = num_lods - 1; l > 0; --l) {
            if (flat_idx >= cum_offsets[static_cast<size_t>(l)]) {
                return l;
            }
        }
        return 0;
    };

    // Map lod -> list of file units (last entry may be empty pre-allocated slot).
    std::map<int, std::vector<FileUnitPlan>> lod_unit_lists;
    std::vector<std::string> filenames;
    std::unordered_map<std::string, int> filename_to_index;
    int lod_levels = 0;

    GatheredUnitData scratch_gather;
    std::vector<uint32_t> local_buf;

    std::function<std::unique_ptr<StreamTreeNode>(const BTreeNode*)> partition_rec =
        [&](const BTreeNode* bnode) -> std::unique_ptr<StreamTreeNode> {
        if (!bnode->is_leaf &&
            (bnode->count > bin_size ||
             (largest_dim(bnode->aabb) > bin_dim && bnode->count > bin_min))) {
            auto node = std::make_unique<StreamTreeNode>();
            node->is_leaf = false;
            node->left = partition_rec(bnode->left.get());
            node->right = partition_rec(bnode->right.get());
            node->bound = union_aabb(node->left->bound, node->right->bound);
            return node;
        }

        // Leaf: group flat indices in [bnode->start, bnode->start + bnode->count) by LOD.
        std::map<int, std::vector<uint32_t>> bins;
        const uint32_t* slice = all_indices.data() + bnode->start;
        for (uint32_t i = 0; i < bnode->count; ++i) {
            const uint32_t g = slice[i];
            bins[lod_of(g)].push_back(g);
        }

        auto leaf = std::make_unique<StreamTreeNode>();
        leaf->is_leaf = true;

        std::array<double, 3> leaf_min = {
            std::numeric_limits<double>::infinity(),
            std::numeric_limits<double>::infinity(),
            std::numeric_limits<double>::infinity(),
        };
        std::array<double, 3> leaf_max = {
            -std::numeric_limits<double>::infinity(),
            -std::numeric_limits<double>::infinity(),
            -std::numeric_limits<double>::infinity(),
        };
        bool any_valid_box = false;

        for (auto& [lod_val, flat_indices] : bins) {
            auto& unit_list = lod_unit_lists[lod_val];
            if (unit_list.empty()) {
                FileUnitPlan init_unit;
                init_unit.lod_level = lod_val;
                init_unit.unit_in_lod = 0;
                unit_list.push_back(std::move(init_unit));
            }
            const int unit_idx = static_cast<int>(unit_list.size()) - 1;
            FileUnitPlan& last_unit = unit_list[static_cast<size_t>(unit_idx)];
            const uint32_t offset = last_unit.total_count;
            const std::string fname = std::to_string(lod_val) + "_" + std::to_string(unit_idx) + "/meta.json";

            int file_index = -1;
            auto it = filename_to_index.find(fname);
            if (it == filename_to_index.end()) {
                file_index = static_cast<int>(filenames.size());
                filenames.push_back(fname);
                filename_to_index.emplace(fname, file_index);
                last_unit.file_index = file_index;
                last_unit.filename = fname;
            } else {
                file_index = it->second;
            }

            const uint32_t bin_count = static_cast<uint32_t>(flat_indices.size());
            leaf->lods[lod_val] = LodLeafRef{file_index, offset, bin_count};

            // Gather leaf records for this LOD to validate values & accumulate rotated local-box AABB.
            const uint64_t base = cum_offsets[static_cast<size_t>(lod_val)];
            local_buf.resize(bin_count);
            for (uint32_t i = 0; i < bin_count; ++i) {
                local_buf[i] = static_cast<uint32_t>(flat_indices[i] - base);
            }
            gather_ply_records(
                files[static_cast<size_t>(lod_val)],
                local_buf.data(),
                bin_count,
                options.target_sh_bands,
                true,
                scratch_gather);

            if (accumulate_rotated_box_bound(
                    scratch_gather.pos.data(),
                    scratch_gather.rot.data(),
                    scratch_gather.scale.data(),
                    bin_count,
                    leaf_min,
                    leaf_max)) {
                any_valid_box = true;
            }

            last_unit.total_count += bin_count;
            last_unit.subunits.push_back(std::move(flat_indices));

            // Strict `>` split rule matching splat-transform v3.4.2.
            if (last_unit.total_count > bin_size) {
                FileUnitPlan next_unit;
                next_unit.lod_level = lod_val;
                next_unit.unit_in_lod = unit_idx + 1;
                unit_list.push_back(std::move(next_unit));
            }

            if (lod_val + 1 > lod_levels) {
                lod_levels = lod_val + 1;
            }
        }

        if (!any_valid_box) {
            throw std::runtime_error("Leaf node has no finite Gaussian bounding boxes (scale overflow)");
        }
        for (int a = 0; a < 3; ++a) {
            leaf->bound.min[a] = static_cast<float>(leaf_min[a]);
            leaf->bound.max[a] = static_cast<float>(leaf_max[a]);
        }
        return leaf;
    };

    LodPartitionResult result;
    result.root = partition_rec(btree_root.get());

    // Release BTree & flat index array immediately after partition.
    btree_root.reset();
    all_indices.clear();
    all_indices.shrink_to_fit();

    result.lod_levels = lod_levels;
    result.counts.assign(static_cast<size_t>(lod_levels), 0);
    result.filenames = std::move(filenames);

    for (auto& [lod_val, unit_list] : lod_unit_lists) {
        for (auto& unit : unit_list) {
            if (unit.total_count == 0) continue;
            result.counts[static_cast<size_t>(lod_val)] += unit.total_count;
            result.total_count += unit.total_count;
            result.units.push_back(std::move(unit));
        }
    }

    return result;
}

}  // namespace sog
