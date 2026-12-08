// SPDX-License-Identifier: GPL-3.0-or-later
// Zero-external-DLL CUDA k-means (links only CUDA::cudart_static; no cuBLAS dependency).
// Uses a 2D register-tiled fused L2 distance + argmin kernel computing exact direct
// sum((x_d - c_d)^2) with zero intermediate distance matrix and no cancellation error.

#include "sog/kmeans_sh.hpp"

#include <cuda_runtime.h>

#include <algorithm>
#include <cfloat>
#include <cmath>
#include <random>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_set>
#include <vector>

namespace sog {

namespace {

void check_cuda(cudaError_t err, const char* what) {
    if (err != cudaSuccess) {
        throw std::runtime_error(std::string("CUDA error (") + what + "): " + cudaGetErrorString(err));
    }
}

template <typename T>
struct DeviceBuffer {
    T* ptr = nullptr;
    size_t count = 0;

    DeviceBuffer() = default;
    explicit DeviceBuffer(size_t n) : count(n) {
        if (n > 0) {
            check_cuda(cudaMalloc(&ptr, n * sizeof(T)), "cudaMalloc");
        }
    }
    ~DeviceBuffer() {
        if (ptr) cudaFree(ptr);
    }
    DeviceBuffer(const DeviceBuffer&) = delete;
    DeviceBuffer& operator=(const DeviceBuffer&) = delete;
};

std::vector<uint32_t> pick_random_indices_cuda(uint32_t n, uint32_t m, std::mt19937_64& rng) {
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

// Tiny probe kernel to verify actual kernel launch & execution on the target GPU architecture.
__global__ void probe_noop_kernel(int* out) {
    if (threadIdx.x == 0 && blockIdx.x == 0) {
        *out = 42;
    }
}

__device__ __forceinline__ void reduce_row_8(float& dist, uint32_t& id) {
    // Reduce across 8 contiguous lanes (tx in [0, 7]) inside a 32-lane warp.
    // Tie-break deterministically toward the smaller centroid ID.
    const unsigned mask = 0xffffffffu;
    #pragma unroll
    for (int offset = 4; offset >= 1; offset >>= 1) {
        const float other_d = __shfl_xor_sync(mask, dist, offset, 8);
        const uint32_t other_id = __shfl_xor_sync(mask, id, offset, 8);
        if (other_d < dist || (other_d == dist && other_id < id)) {
            dist = other_d;
            id = other_id;
        }
    }
}

// 2D register-tiled fused L2 + argmin kernel for fixed SH dimension D (9, 24, or 45):
// - 128 threads/CTA: 16 rows (ty = tid >> 3) x 8 col groups (tx = tid & 7)
// - BM = 32 points per CTA (each thread handles 2 rows: ty and ty + 16)
// - BN = 32 centroids per shared-memory tile (each thread handles 4 cols: tx*4 .. tx*4+3)
// - 8 distance accumulators per thread, zero intermediate distance matrix in global memory.
template <int D>
__global__ void assign_fused_l2_kernel(
    const float* __restrict__ points,    // [batch_rows, D]
    const float* __restrict__ centroids, // [k, D]
    uint16_t* __restrict__ out_labels,   // [batch_rows]
    uint32_t batch_rows,
    uint32_t k) {
    constexpr int BM = 32;
    constexpr int BN = 32;
    constexpr int D_PAD = D + 1;  // +1 padding avoids shared-memory bank conflicts

    __shared__ float s_pts[BM][D_PAD];
    __shared__ float s_cen[BN][D_PAD];

    const uint32_t tid = threadIdx.x;
    const uint32_t block_row_base = blockIdx.x * BM;
    const uint32_t ty = tid >> 3;  // 0..15
    const uint32_t tx = tid & 7;   // 0..7

    // Cooperatively load BM points into shared memory once for the entire k-loop.
    const uint32_t total_pt_elems = BM * D;
    for (uint32_t idx = tid; idx < total_pt_elems; idx += 128u) {
        const uint32_t r = idx / D;
        const uint32_t d = idx - r * D;
        const uint32_t gr = block_row_base + r;
        s_pts[r][d] = (gr < batch_rows) ? points[static_cast<size_t>(gr) * D + d] : 0.0f;
    }

    float best_d0 = FLT_MAX;
    uint32_t best_id0 = 0;
    float best_d1 = FLT_MAX;
    uint32_t best_id1 = 0;

    const uint32_t r0 = ty;
    const uint32_t r1 = ty + 16u;
    const uint32_t c_base_local = tx * 4u;

    for (uint32_t c_tile = 0; c_tile < k; c_tile += BN) {
        const uint32_t tile_n = (c_tile + BN <= k) ? BN : (k - c_tile);
        const uint32_t total_cen_elems = tile_n * D;
        for (uint32_t idx = tid; idx < total_cen_elems; idx += 128u) {
            const uint32_t c = idx / D;
            const uint32_t d = idx - c * D;
            s_cen[c][d] = centroids[static_cast<size_t>(c_tile + c) * D + d];
        }
        __syncthreads();

        float a00 = 0.0f, a01 = 0.0f, a02 = 0.0f, a03 = 0.0f;
        float a10 = 0.0f, a11 = 0.0f, a12 = 0.0f, a13 = 0.0f;

        if (c_base_local + 3u < tile_n) {
            #pragma unroll 8
            for (int d = 0; d < D; ++d) {
                const float p0 = s_pts[r0][d];
                const float p1 = s_pts[r1][d];
                const float c0 = s_cen[c_base_local + 0u][d];
                const float c1 = s_cen[c_base_local + 1u][d];
                const float c2 = s_cen[c_base_local + 2u][d];
                const float c3 = s_cen[c_base_local + 3u][d];

                float t;
                t = p0 - c0; a00 += t * t;
                t = p0 - c1; a01 += t * t;
                t = p0 - c2; a02 += t * t;
                t = p0 - c3; a03 += t * t;

                t = p1 - c0; a10 += t * t;
                t = p1 - c1; a11 += t * t;
                t = p1 - c2; a12 += t * t;
                t = p1 - c3; a13 += t * t;
            }
        } else {
            // Tail tile handling when k is not a multiple of BN.
            const bool v0 = (c_base_local + 0u) < tile_n;
            const bool v1 = (c_base_local + 1u) < tile_n;
            const bool v2 = (c_base_local + 2u) < tile_n;
            const bool v3 = (c_base_local + 3u) < tile_n;
            if (!v0) { a00 = FLT_MAX; a10 = FLT_MAX; }
            if (!v1) { a01 = FLT_MAX; a11 = FLT_MAX; }
            if (!v2) { a02 = FLT_MAX; a12 = FLT_MAX; }
            if (!v3) { a03 = FLT_MAX; a13 = FLT_MAX; }
            for (int d = 0; d < D; ++d) {
                const float p0 = s_pts[r0][d];
                const float p1 = s_pts[r1][d];
                if (v0) {
                    const float c0 = s_cen[c_base_local + 0u][d];
                    float t0 = p0 - c0; a00 += t0 * t0;
                    float t1 = p1 - c0; a10 += t1 * t1;
                }
                if (v1) {
                    const float c1 = s_cen[c_base_local + 1u][d];
                    float t0 = p0 - c1; a01 += t0 * t0;
                    float t1 = p1 - c1; a11 += t1 * t1;
                }
                if (v2) {
                    const float c2 = s_cen[c_base_local + 2u][d];
                    float t0 = p0 - c2; a02 += t0 * t0;
                    float t1 = p1 - c2; a12 += t1 * t1;
                }
                if (v3) {
                    const float c3 = s_cen[c_base_local + 3u][d];
                    float t0 = p0 - c3; a03 += t0 * t0;
                    float t1 = p1 - c3; a13 += t1 * t1;
                }
            }
        }

        // Local best over the 4 centroids owned by this thread.
        float td0 = a00;
        uint32_t ti0 = c_tile + c_base_local;
        if (a01 < td0) { td0 = a01; ti0 = c_tile + c_base_local + 1u; }
        if (a02 < td0) { td0 = a02; ti0 = c_tile + c_base_local + 2u; }
        if (a03 < td0) { td0 = a03; ti0 = c_tile + c_base_local + 3u; }

        float td1 = a10;
        uint32_t ti1 = c_tile + c_base_local;
        if (a11 < td1) { td1 = a11; ti1 = c_tile + c_base_local + 1u; }
        if (a12 < td1) { td1 = a12; ti1 = c_tile + c_base_local + 2u; }
        if (a13 < td1) { td1 = a13; ti1 = c_tile + c_base_local + 3u; }

        // Warp-shuffle reduce across the 8 threads sharing the same row.
        reduce_row_8(td0, ti0);
        reduce_row_8(td1, ti1);

        if (td0 < best_d0 || (td0 == best_d0 && ti0 < best_id0)) {
            best_d0 = td0;
            best_id0 = ti0;
        }
        if (td1 < best_d1 || (td1 == best_d1 && ti1 < best_id1)) {
            best_d1 = td1;
            best_id1 = ti1;
        }

        __syncthreads();
    }

    if (tx == 0) {
        const uint32_t gr0 = block_row_base + r0;
        const uint32_t gr1 = block_row_base + r1;
        if (gr0 < batch_rows) out_labels[gr0] = static_cast<uint16_t>(best_id0);
        if (gr1 < batch_rows) out_labels[gr1] = static_cast<uint16_t>(best_id1);
    }
}

// Generic fallback kernel for any dimension D not in {9, 24, 45}.
__global__ void assign_fused_l2_generic_kernel(
    const float* __restrict__ points,
    const float* __restrict__ centroids,
    uint16_t* __restrict__ out_labels,
    uint32_t batch_rows,
    uint32_t k,
    uint32_t dims) {
    const uint32_t r = blockIdx.x * blockDim.x + threadIdx.x;
    if (r >= batch_rows) return;
    const float* p = points + static_cast<size_t>(r) * dims;
    float best_d = FLT_MAX;
    uint32_t best_id = 0;
    for (uint32_t c = 0; c < k; ++c) {
        const float* cb = centroids + static_cast<size_t>(c) * dims;
        float acc = 0.0f;
        for (uint32_t d = 0; d < dims; ++d) {
            const float diff = p[d] - cb[d];
            acc += diff * diff;
        }
        if (acc < best_d) {
            best_d = acc;
            best_id = c;
        }
    }
    out_labels[r] = static_cast<uint16_t>(best_id);
}

int select_verified_cuda_device(std::string* device_info) {
    int count = 0;
    cudaError_t err = cudaGetDeviceCount(&count);
    if (err != cudaSuccess || count <= 0) {
        cudaGetLastError();
        return -1;
    }
    for (int dev = 0; dev < count; ++dev) {
        if (cudaSetDevice(dev) != cudaSuccess) {
            cudaGetLastError();
            continue;
        }
        int* d_flag = nullptr;
        if (cudaMalloc(&d_flag, sizeof(int)) != cudaSuccess) {
            cudaGetLastError();
            continue;
        }
        probe_noop_kernel<<<1, 1>>>(d_flag);
        cudaError_t launch_err = cudaGetLastError();
        cudaError_t sync_err = (launch_err == cudaSuccess) ? cudaDeviceSynchronize() : launch_err;
        int host_flag = 0;
        if (sync_err == cudaSuccess) {
            sync_err = cudaMemcpy(&host_flag, d_flag, sizeof(int), cudaMemcpyDeviceToHost);
        }
        cudaFree(d_flag);
        if (sync_err != cudaSuccess || host_flag != 42) {
            cudaGetLastError();
            continue;
        }
        cudaDeviceProp prop{};
        if (cudaGetDeviceProperties(&prop, dev) != cudaSuccess) {
            cudaGetLastError();
            continue;
        }
        if (device_info) {
            std::ostringstream oss;
            oss << prop.name << " (SM " << prop.major << "." << prop.minor << ", "
                << (prop.totalGlobalMem / (1024ULL * 1024ULL)) << " MiB)";
            *device_info = oss.str();
        }
        return dev;
    }
    return -1;
}

}  // namespace

bool is_cuda_gpu_available(std::string* device_info) {
    return select_verified_cuda_device(device_info) >= 0;
}

KMeansResult kmeans_sh_cuda(
    const float* points,
    uint32_t num_rows,
    uint32_t dims,
    uint32_t k,
    uint32_t iterations,
    uint64_t seed) {
    if (num_rows == 0 || dims == 0 || k == 0) {
        throw std::runtime_error("kmeans_sh_cuda requires positive num_rows, dims, and k");
    }
    if (k > 65536u) {
        throw std::runtime_error("kmeans_sh_cuda supports at most 65536 clusters");
    }

    KMeansResult out;
    out.dims = dims;
    if (num_rows <= k) {
        out.num_centroids = num_rows;
        out.centroids.assign(points, points + static_cast<size_t>(num_rows) * dims);
        out.labels.resize(num_rows);
        for (uint32_t i = 0; i < num_rows; ++i) {
            out.labels[i] = static_cast<uint16_t>(i);
        }
        return out;
    }

    const int dev = select_verified_cuda_device(nullptr);
    if (dev < 0) {
        throw std::runtime_error("No usable CUDA GPU device found");
    }
    check_cuda(cudaSetDevice(dev), "cudaSetDevice");

    out.num_centroids = k;
    out.centroids.resize(static_cast<size_t>(k) * dims);
    out.labels.assign(num_rows, 0);

    std::mt19937_64 rng(seed);
    std::vector<uint32_t> init_idx = pick_random_indices_cuda(num_rows, k, rng);
    for (uint32_t i = 0; i < k; ++i) {
        const float* src = points + static_cast<size_t>(init_idx[i]) * dims;
        float* dst = out.centroids.data() + static_cast<size_t>(i) * dims;
        std::copy(src, src + dims, dst);
    }

    const size_t points_elems = static_cast<size_t>(num_rows) * dims;
    const size_t centroids_elems = static_cast<size_t>(k) * dims;
    DeviceBuffer<float> d_points(points_elems);
    DeviceBuffer<float> d_centroids(centroids_elems);
    DeviceBuffer<uint16_t> d_labels(num_rows);

    check_cuda(
        cudaMemcpy(d_points.ptr, points, points_elems * sizeof(float), cudaMemcpyHostToDevice),
        "cudaMemcpy points");

    // Batch point rows per kernel launch to keep individual launches short under Windows WDDM TDR.
    const uint32_t batch_rows = 32768u;
    std::vector<double> sums(centroids_elems, 0.0);
    std::vector<uint32_t> counts(k, 0);
    const uint32_t actual_iters = std::max<uint32_t>(1u, iterations);

    for (uint32_t step = 0; step < actual_iters; ++step) {
        check_cuda(
            cudaMemcpy(d_centroids.ptr, out.centroids.data(), centroids_elems * sizeof(float), cudaMemcpyHostToDevice),
            "cudaMemcpy centroids");

        for (uint32_t base = 0; base < num_rows; base += batch_rows) {
            const uint32_t b = std::min(batch_rows, num_rows - base);
            const float* d_pbatch = d_points.ptr + static_cast<size_t>(base) * dims;
            uint16_t* d_lbatch = d_labels.ptr + base;
            const uint32_t blocks = (b + 31u) / 32u;

            if (dims == 45u) {
                assign_fused_l2_kernel<45><<<blocks, 128>>>(d_pbatch, d_centroids.ptr, d_lbatch, b, k);
            } else if (dims == 24u) {
                assign_fused_l2_kernel<24><<<blocks, 128>>>(d_pbatch, d_centroids.ptr, d_lbatch, b, k);
            } else if (dims == 9u) {
                assign_fused_l2_kernel<9><<<blocks, 128>>>(d_pbatch, d_centroids.ptr, d_lbatch, b, k);
            } else {
                const uint32_t gblocks = (b + 127u) / 128u;
                assign_fused_l2_generic_kernel<<<gblocks, 128>>>(d_pbatch, d_centroids.ptr, d_lbatch, b, k, dims);
            }
            check_cuda(cudaGetLastError(), "assign_fused_l2_kernel");
        }
        check_cuda(cudaDeviceSynchronize(), "cudaDeviceSynchronize");

        check_cuda(
            cudaMemcpy(out.labels.data(), d_labels.ptr, static_cast<size_t>(num_rows) * sizeof(uint16_t), cudaMemcpyDeviceToHost),
            "cudaMemcpy labels");

        // Deterministic host float64 cluster mean update & empty cluster re-seeding.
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
