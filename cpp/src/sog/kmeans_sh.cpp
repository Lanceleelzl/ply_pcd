// SPDX-License-Identifier: GPL-3.0-or-later
#include "sog/kmeans_sh.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <numeric>
#include <random>
#include <stdexcept>
#include <thread>
#include <unordered_set>

namespace sog {

namespace {

inline float sq_dist_direct(const float* a, const float* b, uint32_t dims) {
    float s0 = 0.0f, s1 = 0.0f, s2 = 0.0f, s3 = 0.0f;
    uint32_t d = 0;
    for (; d + 4 <= dims; d += 4) {
        const float d0 = a[d + 0] - b[d + 0];
        const float d1 = a[d + 1] - b[d + 1];
        const float d2 = a[d + 2] - b[d + 2];
        const float d3 = a[d + 3] - b[d + 3];
        s0 += d0 * d0;
        s1 += d1 * d1;
        s2 += d2 * d2;
        s3 += d3 * d3;
    }
    float acc = (s0 + s1) + (s2 + s3);
    for (; d < dims; ++d) {
        const float diff = a[d] - b[d];
        acc += diff * diff;
    }
    return acc;
}

inline float sq_dist_pruned(const float* a, const float* b, uint32_t dims, float limit) {
    float acc = 0.0f;
    uint32_t d = 0;
    for (; d + 4 <= dims; d += 4) {
        const float d0 = a[d + 0] - b[d + 0];
        const float d1 = a[d + 1] - b[d + 1];
        const float d2 = a[d + 2] - b[d + 2];
        const float d3 = a[d + 3] - b[d + 3];
        acc += (d0 * d0 + d1 * d1) + (d2 * d2 + d3 * d3);
        if (acc >= limit) return acc;
    }
    for (; d < dims; ++d) {
        const float diff = a[d] - b[d];
        acc += diff * diff;
    }
    return acc;
}

// Floyd's algorithm for sampling m distinct indices in [0, n) with deterministic RNG.
std::vector<uint32_t> pick_random_indices(uint32_t n, uint32_t m, std::mt19937_64& rng) {
    std::unordered_set<uint32_t> chosen;
    chosen.reserve(static_cast<size_t>(m) * 2);
    std::vector<uint32_t> result;
    result.reserve(m);
    for (uint32_t j = n - m; j < n; ++j) {
        std::uniform_int_distribution<uint32_t> dist(0, j);
        uint32_t t = dist(rng);
        uint32_t picked = chosen.count(t) ? j : t;
        chosen.insert(picked);
        result.push_back(picked);
    }
    return result;
}

// Flat KD-tree over k centroids of dimension D for exact nearest-neighbor search.
class CentroidKdTree {
public:
    CentroidKdTree(const float* centroids, uint32_t k, uint32_t dims)
        : centroids_(centroids), k_(k), dims_(dims) {
        order_.resize(k);
        std::iota(order_.begin(), order_.end(), 0u);
        nodes_.reserve(k);
        root_ = build(0, k);
    }

    uint32_t find_nearest(const float* query) const {
        float best_dist = std::numeric_limits<float>::infinity();
        uint32_t best_idx = 0;
        search(root_, query, best_dist, best_idx);
        return best_idx;
    }

private:
    struct Node {
        uint32_t centroid_idx = 0;
        uint16_t axis = 0;
        float split_val = 0.0f;
        int32_t left = -1;
        int32_t right = -1;
    };

    int32_t build(uint32_t begin, uint32_t end) {
        if (begin >= end) return -1;
        const uint32_t count = end - begin;
        if (count == 1) {
            int32_t id = static_cast<int32_t>(nodes_.size());
            nodes_.push_back(Node{order_[begin], 0, 0.0f, -1, -1});
            return id;
        }

        uint16_t best_axis = 0;
        float best_span = -1.0f;
        for (uint32_t d = 0; d < dims_; ++d) {
            float lo = std::numeric_limits<float>::infinity();
            float hi = -std::numeric_limits<float>::infinity();
            for (uint32_t i = begin; i < end; ++i) {
                const float v = centroids_[static_cast<size_t>(order_[i]) * dims_ + d];
                if (v < lo) lo = v;
                if (v > hi) hi = v;
            }
            const float span = hi - lo;
            if (span > best_span) {
                best_span = span;
                best_axis = static_cast<uint16_t>(d);
            }
        }

        const uint32_t mid = begin + (count >> 1);
        std::nth_element(
            order_.begin() + static_cast<ptrdiff_t>(begin),
            order_.begin() + static_cast<ptrdiff_t>(mid),
            order_.begin() + static_cast<ptrdiff_t>(end),
            [this, best_axis](uint32_t a, uint32_t b) {
                return centroids_[static_cast<size_t>(a) * dims_ + best_axis] <
                       centroids_[static_cast<size_t>(b) * dims_ + best_axis];
            });

        const uint32_t cidx = order_[mid];
        const float split = centroids_[static_cast<size_t>(cidx) * dims_ + best_axis];

        const int32_t id = static_cast<int32_t>(nodes_.size());
        nodes_.push_back(Node{cidx, best_axis, split, -1, -1});
        const int32_t left_id = build(begin, mid);
        const int32_t right_id = build(mid + 1, end);
        nodes_[static_cast<size_t>(id)].left = left_id;
        nodes_[static_cast<size_t>(id)].right = right_id;
        return id;
    }

    void search(int32_t node_id, const float* query, float& best_dist, uint32_t& best_idx) const {
        if (node_id < 0) return;
        const Node& node = nodes_[static_cast<size_t>(node_id)];
        const float* c = centroids_ + static_cast<size_t>(node.centroid_idx) * dims_;
        const float d2 = sq_dist_pruned(query, c, dims_, best_dist);
        if (d2 < best_dist) {
            best_dist = d2;
            best_idx = node.centroid_idx;
        }

        if (node.left < 0 && node.right < 0) return;

        const float diff = query[node.axis] - node.split_val;
        const int32_t near_child = diff <= 0.0f ? node.left : node.right;
        const int32_t far_child = diff <= 0.0f ? node.right : node.left;

        search(near_child, query, best_dist, best_idx);
        if (diff * diff < best_dist) {
            search(far_child, query, best_dist, best_idx);
        }
    }

    const float* centroids_;
    uint32_t k_;
    uint32_t dims_;
    std::vector<uint32_t> order_;
    std::vector<Node> nodes_;
    int32_t root_ = -1;
};

// Two-level IVF index over k fine centroids:
// - Coarse centers live contiguously in `coarse_centers_` (only non-empty buckets are indexed for query)
// - Fine centroids are grouped contiguously by coarse bucket in `bucket_centroids_`
// - `bucket_ids_` maps every contiguous slot back to the original fine centroid ID in [0, k)
class CentroidIvfIndex {
public:
    CentroidIvfIndex(
        const float* fine_centroids,
        uint32_t k,
        uint32_t dims,
        uint32_t nlist,
        uint32_t coarse_iters,
        uint32_t threads,
        std::vector<float>& persistent_coarse,
        std::mt19937_64& coarse_rng)
        : dims_(dims), k_(k) {
        const uint32_t actual_nlist = std::max<uint32_t>(1u, std::min<uint32_t>(nlist, k));

        if (persistent_coarse.size() != static_cast<size_t>(actual_nlist) * dims) {
            persistent_coarse.resize(static_cast<size_t>(actual_nlist) * dims);
            auto seeds = pick_random_indices(k, actual_nlist, coarse_rng);
            for (uint32_t c = 0; c < actual_nlist; ++c) {
                const float* src = fine_centroids + static_cast<size_t>(seeds[c]) * dims;
                float* dst = persistent_coarse.data() + static_cast<size_t>(c) * dims;
                std::copy(src, src + dims, dst);
            }
        }

        std::vector<uint32_t> fine_to_coarse(k, 0);
        std::vector<double> c_sums(static_cast<size_t>(actual_nlist) * dims, 0.0);
        std::vector<uint32_t> c_counts(actual_nlist, 0);

        auto assign_fine_to_coarse = [&]() {
            const uint32_t tcount = std::max<uint32_t>(1u, std::min<uint32_t>(threads, k / 512u + 1u));
            auto worker = [&](uint32_t begin, uint32_t end) {
                for (uint32_t i = begin; i < end; ++i) {
                    const float* f = fine_centroids + static_cast<size_t>(i) * dims;
                    float best_d = std::numeric_limits<float>::infinity();
                    uint32_t best_c = 0;
                    for (uint32_t c = 0; c < actual_nlist; ++c) {
                        const float d = sq_dist_direct(
                            f, persistent_coarse.data() + static_cast<size_t>(c) * dims, dims);
                        if (d < best_d) {
                            best_d = d;
                            best_c = c;
                        }
                    }
                    fine_to_coarse[i] = best_c;
                }
            };
            if (tcount == 1) {
                worker(0, k);
            } else {
                std::vector<std::thread> pool;
                pool.reserve(tcount);
                const uint32_t chunk = (k + tcount - 1u) / tcount;
                for (uint32_t t = 0; t < tcount; ++t) {
                    const uint32_t b = t * chunk;
                    const uint32_t e = std::min(k, b + chunk);
                    if (b >= e) break;
                    pool.emplace_back(worker, b, e);
                }
                for (auto& th : pool) th.join();
            }
        };

        const uint32_t iters = std::max<uint32_t>(1u, coarse_iters);
        for (uint32_t it = 0; it < iters; ++it) {
            assign_fine_to_coarse();

            std::fill(c_sums.begin(), c_sums.end(), 0.0);
            std::fill(c_counts.begin(), c_counts.end(), 0u);
            for (uint32_t i = 0; i < k; ++i) {
                const uint32_t c = fine_to_coarse[i];
                c_counts[c]++;
                double* sb = c_sums.data() + static_cast<size_t>(c) * dims;
                const float* fb = fine_centroids + static_cast<size_t>(i) * dims;
                for (uint32_t d = 0; d < dims; ++d) {
                    sb[d] += static_cast<double>(fb[d]);
                }
            }

            // Update coarse centers (re-seed empty coarse centers only on non-final iterations
            // so final bucket membership stays consistent with coarse centers).
            std::uniform_int_distribution<uint32_t> fine_dist(0, k - 1u);
            for (uint32_t c = 0; c < actual_nlist; ++c) {
                float* cb = persistent_coarse.data() + static_cast<size_t>(c) * dims;
                if (c_counts[c] > 0) {
                    const double inv = 1.0 / static_cast<double>(c_counts[c]);
                    const double* sb = c_sums.data() + static_cast<size_t>(c) * dims;
                    for (uint32_t d = 0; d < dims; ++d) {
                        cb[d] = static_cast<float>(sb[d] * inv);
                    }
                } else if (it + 1 < iters) {
                    const float* src = fine_centroids + static_cast<size_t>(fine_dist(coarse_rng)) * dims;
                    std::copy(src, src + dims, cb);
                }
            }
        }

        // Compact only non-empty buckets so every probed bucket has >= 1 fine centroid,
        // and every fine centroid in [0, k) appears in exactly one bucket.
        std::vector<uint32_t> old_to_compact(actual_nlist, std::numeric_limits<uint32_t>::max());
        uint32_t num_active = 0;
        for (uint32_t c = 0; c < actual_nlist; ++c) {
            if (c_counts[c] > 0) {
                old_to_compact[c] = num_active++;
            }
        }

        num_buckets_ = num_active;
        active_coarse_.resize(static_cast<size_t>(num_active) * dims);
        bucket_offsets_.assign(static_cast<size_t>(num_active) + 1u, 0u);

        for (uint32_t c = 0; c < actual_nlist; ++c) {
            const uint32_t nc = old_to_compact[c];
            if (nc == std::numeric_limits<uint32_t>::max()) continue;
            const float* src = persistent_coarse.data() + static_cast<size_t>(c) * dims;
            float* dst = active_coarse_.data() + static_cast<size_t>(nc) * dims;
            std::copy(src, src + dims, dst);
            bucket_offsets_[static_cast<size_t>(nc) + 1u] = c_counts[c];
        }
        for (uint32_t b = 0; b < num_active; ++b) {
            bucket_offsets_[static_cast<size_t>(b) + 1u] += bucket_offsets_[b];
        }

        bucket_centroids_.resize(static_cast<size_t>(k) * dims);
        bucket_ids_.resize(k);
        std::vector<uint32_t> write_pos(bucket_offsets_.begin(), bucket_offsets_.begin() + static_cast<ptrdiff_t>(num_active));

        for (uint32_t i = 0; i < k; ++i) {
            const uint32_t nc = old_to_compact[fine_to_coarse[i]];
            const uint32_t slot = write_pos[nc]++;
            bucket_ids_[slot] = i;
            const float* src = fine_centroids + static_cast<size_t>(i) * dims;
            float* dst = bucket_centroids_.data() + static_cast<size_t>(slot) * dims;
            std::copy(src, src + dims, dst);
        }
    }

    uint32_t find_nearest(
        const float* query,
        uint32_t nprobe,
        bool has_prev,
        uint32_t prev_id,
        const float* original_centroids) const {
        float best_dist = std::numeric_limits<float>::infinity();
        uint32_t best_id = 0;
        if (has_prev && prev_id < k_) {
            best_id = prev_id;
            best_dist = sq_dist_direct(
                query, original_centroids + static_cast<size_t>(prev_id) * dims_, dims_);
        }

        const uint32_t probes = std::max<uint32_t>(1u, std::min<uint32_t>(nprobe, num_buckets_));

        // Maintain top-`probes` nearest non-empty coarse buckets in a tiny stack/local array.
        struct BucketCand {
            float dist;
            uint32_t bucket;
        };
        constexpr uint32_t kStackCap = 64;
        BucketCand stack_cands[kStackCap];
        std::vector<BucketCand> heap_cands;
        BucketCand* top = stack_cands;
        if (probes > kStackCap) {
            heap_cands.resize(probes);
            top = heap_cands.data();
        }
        uint32_t filled = 0;
        float worst_top = std::numeric_limits<float>::infinity();

        for (uint32_t b = 0; b < num_buckets_; ++b) {
            const float d = sq_dist_direct(
                query, active_coarse_.data() + static_cast<size_t>(b) * dims_, dims_);
            if (filled < probes) {
                uint32_t pos = filled++;
                while (pos > 0 && d < top[pos - 1].dist) {
                    top[pos] = top[pos - 1];
                    --pos;
                }
                top[pos] = BucketCand{d, b};
                worst_top = top[filled - 1].dist;
            } else if (d < worst_top) {
                uint32_t pos = probes - 1u;
                while (pos > 0 && d < top[pos - 1].dist) {
                    top[pos] = top[pos - 1];
                    --pos;
                }
                top[pos] = BucketCand{d, b};
                worst_top = top[probes - 1u].dist;
            }
        }

        for (uint32_t p = 0; p < filled; ++p) {
            const uint32_t b = top[p].bucket;
            const uint32_t begin = bucket_offsets_[b];
            const uint32_t end = bucket_offsets_[b + 1u];
            const float* cptr = bucket_centroids_.data() + static_cast<size_t>(begin) * dims_;
            for (uint32_t slot = begin; slot < end; ++slot, cptr += dims_) {
                const float d = sq_dist_direct(query, cptr, dims_);
                if (d < best_dist) {
                    best_dist = d;
                    best_id = bucket_ids_[slot];  // Always map back to original fine centroid ID!
                }
            }
        }

        return best_id;
    }

private:
    uint32_t dims_ = 0;
    uint32_t k_ = 0;
    uint32_t num_buckets_ = 0;
    std::vector<float> active_coarse_;
    std::vector<uint32_t> bucket_offsets_;
    std::vector<float> bucket_centroids_;
    std::vector<uint32_t> bucket_ids_;
};

void assign_flat_scan(
    const float* points,
    uint32_t num_rows,
    uint32_t dims,
    const float* centroids,
    uint32_t k,
    uint32_t threads,
    std::vector<uint16_t>& labels) {
    auto worker = [&](uint32_t begin, uint32_t end) {
        for (uint32_t r = begin; r < end; ++r) {
            const float* q = points + static_cast<size_t>(r) * dims;
            float best_d = std::numeric_limits<float>::infinity();
            uint32_t best_id = 0;
            const float* cptr = centroids;
            for (uint32_t c = 0; c < k; ++c, cptr += dims) {
                const float d = sq_dist_direct(q, cptr, dims);
                if (d < best_d) {
                    best_d = d;
                    best_id = c;
                }
            }
            labels[r] = static_cast<uint16_t>(best_id);
        }
    };
    if (threads == 1) {
        worker(0, num_rows);
    } else {
        std::vector<std::thread> pool;
        pool.reserve(threads);
        const uint32_t chunk = (num_rows + threads - 1u) / threads;
        for (uint32_t t = 0; t < threads; ++t) {
            const uint32_t b = t * chunk;
            const uint32_t e = std::min(num_rows, b + chunk);
            if (b >= e) break;
            pool.emplace_back(worker, b, e);
        }
        for (auto& th : pool) th.join();
    }
}

}  // namespace

uint32_t compute_sh_palette_size(uint32_t num_rows) {
    if (num_rows == 0) {
        throw std::runtime_error("compute_sh_palette_size requires num_rows > 0");
    }
    uint32_t p = 1u;
    while (p < 65536u && (p << 1) <= num_rows) {
        p <<= 1;
    }
    return p;
}

#if !defined(GAUSSIAN_SOG_HAS_CUDA) || !GAUSSIAN_SOG_HAS_CUDA
bool is_cuda_gpu_available(std::string* /*device_info*/) {
    return false;
}

KMeansResult kmeans_sh_cuda(
    const float* /*points*/,
    uint32_t /*num_rows*/,
    uint32_t /*dims*/,
    uint32_t /*k*/,
    uint32_t /*iterations*/,
    uint64_t /*seed*/) {
    throw std::runtime_error("gaussian_sog_worker was built without CUDA support");
}
#endif

KMeansResult kmeans_sh_interleaved(
    const float* points,
    uint32_t num_rows,
    uint32_t dims,
    uint32_t k,
    uint32_t iterations,
    uint32_t num_threads,
    uint64_t seed,
    ShSearchMode search_mode,
    uint32_t ivf_nprobe,
    GpuMode gpu_mode) {
    if (num_rows == 0 || dims == 0 || k == 0) {
        throw std::runtime_error("kmeans_sh_interleaved requires positive num_rows, dims, and k");
    }
    if (k > 65536u) {
        throw std::runtime_error("kmeans_sh_interleaved supports at most 65536 clusters");
    }

    // Identity fast-path preserved before any GPU/scan/tree/IVF logic.
    if (num_rows <= k) {
        KMeansResult out;
        out.dims = dims;
        out.num_centroids = num_rows;
        out.centroids.assign(points, points + static_cast<size_t>(num_rows) * dims);
        out.labels.resize(num_rows);
        for (uint32_t i = 0; i < num_rows; ++i) {
            out.labels[i] = static_cast<uint16_t>(i);
        }
        return out;
    }

    if (gpu_mode == GpuMode::Cuda) {
        return kmeans_sh_cuda(points, num_rows, dims, k, iterations, seed);
    }
    if (gpu_mode == GpuMode::Auto && k > 512u && is_cuda_gpu_available(nullptr)) {
        return kmeans_sh_cuda(points, num_rows, dims, k, iterations, seed);
    }

    KMeansResult out;
    out.dims = dims;
    out.num_centroids = k;
    out.centroids.resize(static_cast<size_t>(k) * dims);
    out.labels.assign(num_rows, 0);

    std::mt19937_64 rng(seed);
    std::mt19937_64 coarse_rng(seed ^ 0xd1b54a32d192ed03ULL);

    std::vector<uint32_t> init_idx = pick_random_indices(num_rows, k, rng);
    for (uint32_t i = 0; i < k; ++i) {
        const float* src = points + static_cast<size_t>(init_idx[i]) * dims;
        float* dst = out.centroids.data() + static_cast<size_t>(i) * dims;
        std::copy(src, src + dims, dst);
    }

    const uint32_t threads = std::max<uint32_t>(1u, std::min<uint32_t>(num_threads, num_rows / 1024u + 1u));
    std::vector<double> sums(static_cast<size_t>(k) * dims, 0.0);
    std::vector<uint32_t> counts(k, 0);
    std::vector<float> persistent_coarse;

    const uint32_t nlist = std::max<uint32_t>(
        16u, std::min<uint32_t>(256u, static_cast<uint32_t>(std::lround(std::sqrt(static_cast<double>(k))))));
    const uint32_t nprobe = std::max<uint32_t>(1u, ivf_nprobe);

    const uint32_t actual_iters = std::max<uint32_t>(1u, iterations);
    for (uint32_t step = 0; step < actual_iters; ++step) {
        if (k <= 512u) {
            // Contiguous flat scan is exact and fastest for small k.
            assign_flat_scan(points, num_rows, dims, out.centroids.data(), k, threads, out.labels);
        } else if (search_mode == ShSearchMode::Ivf) {
            const uint32_t coarse_iters = (step == 0) ? 3u : 1u;
            CentroidIvfIndex ivf(
                out.centroids.data(),
                k,
                dims,
                nlist,
                coarse_iters,
                threads,
                persistent_coarse,
                coarse_rng);
            const bool has_prev = (step > 0);
            auto worker = [&](uint32_t begin, uint32_t end) {
                for (uint32_t r = begin; r < end; ++r) {
                    const uint32_t id = ivf.find_nearest(
                        points + static_cast<size_t>(r) * dims,
                        nprobe,
                        has_prev,
                        out.labels[r],
                        out.centroids.data());
                    out.labels[r] = static_cast<uint16_t>(id);
                }
            };
            if (threads == 1) {
                worker(0, num_rows);
            } else {
                std::vector<std::thread> pool;
                pool.reserve(threads);
                const uint32_t chunk = (num_rows + threads - 1u) / threads;
                for (uint32_t t = 0; t < threads; ++t) {
                    const uint32_t b = t * chunk;
                    const uint32_t e = std::min(num_rows, b + chunk);
                    if (b >= e) break;
                    pool.emplace_back(worker, b, e);
                }
                for (auto& th : pool) th.join();
            }
        } else {
            CentroidKdTree tree(out.centroids.data(), k, dims);
            if (threads == 1) {
                for (uint32_t r = 0; r < num_rows; ++r) {
                    out.labels[r] = static_cast<uint16_t>(
                        tree.find_nearest(points + static_cast<size_t>(r) * dims));
                }
            } else {
                std::vector<std::thread> workers;
                workers.reserve(threads);
                const uint32_t chunk = (num_rows + threads - 1u) / threads;
                for (uint32_t t = 0; t < threads; ++t) {
                    const uint32_t begin = t * chunk;
                    const uint32_t end = std::min(num_rows, begin + chunk);
                    if (begin >= end) break;
                    workers.emplace_back([&, begin, end]() {
                        for (uint32_t r = begin; r < end; ++r) {
                            out.labels[r] = static_cast<uint16_t>(
                                tree.find_nearest(points + static_cast<size_t>(r) * dims));
                        }
                    });
                }
                for (auto& w : workers) w.join();
            }
        }

        // Deterministic single-pass float64 accumulation (order-independent across threads).
        std::fill(sums.begin(), sums.end(), 0.0);
        std::fill(counts.begin(), counts.end(), 0u);
        for (uint32_t r = 0; r < num_rows; ++r) {
            const uint32_t c = out.labels[r];
            counts[c]++;
            double* sb = sums.data() + static_cast<size_t>(c) * dims;
            const float* pb = points + static_cast<size_t>(r) * dims;
            for (uint32_t d = 0; d < dims; ++d) {
                sb[d] += static_cast<double>(pb[d]);
            }
        }

        std::uniform_int_distribution<uint32_t> row_dist(0, num_rows - 1u);
        for (uint32_t i = 0; i < k; ++i) {
            float* cb = out.centroids.data() + static_cast<size_t>(i) * dims;
            if (counts[i] == 0) {
                const float* src = points + static_cast<size_t>(row_dist(rng)) * dims;
                std::copy(src, src + dims, cb);
            } else {
                const double inv = 1.0 / static_cast<double>(counts[i]);
                const double* sb = sums.data() + static_cast<size_t>(i) * dims;
                for (uint32_t d = 0; d < dims; ++d) {
                    cb[d] = static_cast<float>(sb[d] * inv);
                }
            }
        }
    }

    return out;
}

}  // namespace sog
