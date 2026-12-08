// SPDX-License-Identifier: GPL-3.0-or-later
#include <array>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <numeric>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

#include "sog/kmeans_sh.hpp"
#include "sog/ply_lod_reader.hpp"
#include "sog/quantize_1d.hpp"
#include "sog/sog_encoder.hpp"
#include "sog/spatial_partition.hpp"
#include "sog/streamed_sog_writer.hpp"

namespace {

#define EXPECT_TRUE(cond)                                                              \
    do {                                                                               \
        if (!(cond)) {                                                                 \
            throw std::runtime_error(std::string("Assertion failed at line ") +        \
                                     std::to_string(__LINE__) + ": " + #cond);         \
        }                                                                              \
    } while (0)

#define EXPECT_NEAR(a, b, tol)                                                         \
    do {                                                                               \
        double _a = static_cast<double>(a);                                            \
        double _b = static_cast<double>(b);                                            \
        if (std::fabs(_a - _b) > static_cast<double>(tol)) {                           \
            throw std::runtime_error(std::string("EXPECT_NEAR failed at line ") +      \
                                     std::to_string(__LINE__) + ": " +                 \
                                     std::to_string(_a) + " vs " + std::to_string(_b));\
        }                                                                              \
    } while (0)

struct TempDir {
    std::filesystem::path path;
    explicit TempDir(const std::string& name) {
        path = std::filesystem::temp_directory_path() / sog::path_from_utf8(name);
        std::filesystem::remove_all(path);
        std::filesystem::create_directories(path);
    }
    ~TempDir() {
        std::error_code ec;
        std::filesystem::remove_all(path, ec);
    }
};

struct SyntheticGaussian {
    float x, y, z;
    float rot[4];
    float scale[3];
    float opacity;
    float f_dc[3];
    std::vector<float> f_rest;
};

void write_synthetic_ply(
    const std::filesystem::path& path,
    const std::vector<SyntheticGaussian>& pts,
    int sh_bands,
    bool truncate = false,
    const std::string& extra_comments = "") {
    const int rest_count = sh_bands == 0 ? 0 : (sh_bands == 1 ? 9 : (sh_bands == 2 ? 24 : 45));
    std::ofstream ofs(path, std::ios::binary | std::ios::trunc);
    EXPECT_TRUE(ofs.good());
    ofs << "ply\n"
        << "format binary_little_endian 1.0\n"
        << extra_comments
        << "element vertex " << pts.size() << "\n"
        << "property float x\n"
        << "property float y\n"
        << "property float z\n"
        << "property float f_dc_0\n"
        << "property float f_dc_1\n"
        << "property float f_dc_2\n";
    for (int i = 0; i < rest_count; ++i) {
        ofs << "property float f_rest_" << i << "\n";
    }
    ofs << "property float opacity\n"
        << "property float scale_0\n"
        << "property float scale_1\n"
        << "property float scale_2\n"
        << "property float rot_0\n"
        << "property float rot_1\n"
        << "property float rot_2\n"
        << "property float rot_3\n"
        << "end_header\n";

    const size_t write_count = truncate && pts.size() > 1 ? pts.size() - 1 : pts.size();
    for (size_t i = 0; i < write_count; ++i) {
        const auto& g = pts[i];
        ofs.write(reinterpret_cast<const char*>(&g.x), sizeof(float));
        ofs.write(reinterpret_cast<const char*>(&g.y), sizeof(float));
        ofs.write(reinterpret_cast<const char*>(&g.z), sizeof(float));
        ofs.write(reinterpret_cast<const char*>(g.f_dc), 3 * sizeof(float));
        for (int r = 0; r < rest_count; ++r) {
            float v = r < static_cast<int>(g.f_rest.size()) ? g.f_rest[static_cast<size_t>(r)] : 0.0f;
            ofs.write(reinterpret_cast<const char*>(&v), sizeof(float));
        }
        ofs.write(reinterpret_cast<const char*>(&g.opacity), sizeof(float));
        ofs.write(reinterpret_cast<const char*>(g.scale), 3 * sizeof(float));
        ofs.write(reinterpret_cast<const char*>(g.rot), 4 * sizeof(float));
    }
    EXPECT_TRUE(ofs.good());
}

void test_sh_palette_sizes() {
    EXPECT_TRUE(sog::compute_sh_palette_size(1) == 1);
    EXPECT_TRUE(sog::compute_sh_palette_size(63) == 32);
    EXPECT_TRUE(sog::compute_sh_palette_size(64) == 64);
    EXPECT_TRUE(sog::compute_sh_palette_size(255) == 128);
    EXPECT_TRUE(sog::compute_sh_palette_size(256) == 256);
    EXPECT_TRUE(sog::compute_sh_palette_size(257) == 256);
    EXPECT_TRUE(sog::compute_sh_palette_size(1023) == 512);
    EXPECT_TRUE(sog::compute_sh_palette_size(1024) == 1024);
    EXPECT_TRUE(sog::compute_sh_palette_size(1025) == 1024);
    EXPECT_TRUE(sog::compute_sh_palette_size(100000) == 65536);
}

void test_rotated_box_bound() {
    // Local half-extents (2, 1, 1) rotated 45 deg around Z axis.
    // Reference rotated box X half-extent = |cos45|*2 + |sin45|*1 = 3/sqrt(2) ~= 2.12132034.
    const float pos[3] = {10.0f, 20.0f, 30.0f};
    const float half_angle = 3.14159265358979323846f / 8.0f;  // 22.5 deg
    // PLY order: (w, x, y, z)
    const float rot[4] = {std::cos(half_angle), 0.0f, 0.0f, std::sin(half_angle)};
    const float scale[3] = {std::log(2.0f), std::log(1.0f), std::log(1.0f)};

    std::array<double, 3> bmin = {1e30, 1e30, 1e30};
    std::array<double, 3> bmax = {-1e30, -1e30, -1e30};
    bool ok = sog::accumulate_rotated_box_bound(pos, rot, scale, 1, bmin, bmax);
    EXPECT_TRUE(ok);
    const double expected_xy = 3.0 / std::sqrt(2.0);
    EXPECT_NEAR(bmax[0] - 10.0, expected_xy, 1e-4);
    EXPECT_NEAR(10.0 - bmin[0], expected_xy, 1e-4);
    EXPECT_NEAR(bmax[1] - 20.0, expected_xy, 1e-4);
    EXPECT_NEAR(bmax[2] - 30.0, 1.0, 1e-4);
}

void test_special_values_contract() {
    sog::GatheredUnitData d;
    d.count = 1;
    d.sh_bands = 0;
    d.sh_rest_count = 0;
    d.pos = {1.0f, 2.0f, 3.0f};
    d.rot = {1.0f, 0.0f, 0.0f, 0.0f};
    d.scale = {-std::numeric_limits<float>::infinity(), -2.0f, -3.0f};
    d.opacity = {std::numeric_limits<float>::infinity()};
    d.f_dc = {0.1f, 0.2f, 0.3f};

    // Valid: -Inf scale and +Inf opacity must be accepted.
    sog::validate_gaussian_values(d, 0, nullptr);

    // Invalid: zero quaternion.
    auto bad_rot = d;
    bad_rot.rot = {0.0f, 0.0f, 0.0f, 0.0f};
    bool threw = false;
    try { sog::validate_gaussian_values(bad_rot, 0, nullptr); } catch (const std::runtime_error&) { threw = true; }
    EXPECT_TRUE(threw);

    // Invalid: +Inf scale.
    auto bad_scale = d;
    bad_scale.scale[0] = std::numeric_limits<float>::infinity();
    threw = false;
    try { sog::validate_gaussian_values(bad_scale, 0, nullptr); } catch (const std::runtime_error&) { threw = true; }
    EXPECT_TRUE(threw);

    // Invalid: -Inf opacity.
    auto bad_op = d;
    bad_op.opacity[0] = -std::numeric_limits<float>::infinity();
    threw = false;
    try { sog::validate_gaussian_values(bad_op, 0, nullptr); } catch (const std::runtime_error&) { threw = true; }
    EXPECT_TRUE(threw);
}

void test_quantize_1d_edge_cases() {
    // 1. Constant values
    std::vector<float> cvals(100, 3.5f);
    auto q1 = sog::quantize_1d_columns({cvals.data()}, 100, 256, 0.5);
    EXPECT_TRUE(q1.centroids.size() == 256);
    EXPECT_NEAR(q1.centroids[0], 3.5f, 1e-6);
    EXPECT_NEAR(q1.centroids[255], 3.5f, 1e-6);

    // 2. -Inf sentinel slot
    std::vector<float> vals = {-std::numeric_limits<float>::infinity(), -5.0f, -1.0f, 0.0f, 2.0f};
    auto q2 = sog::quantize_1d_columns({vals.data()}, static_cast<uint32_t>(vals.size()), 256, 0.5);
    EXPECT_NEAR(q2.centroids[0], -25.0f, 1e-5);
    EXPECT_TRUE(q2.labels[0][0] == 0);
    EXPECT_TRUE(q2.labels[0][4] > 0);
}

void test_morton_degenerate_and_refine() {
    // 300 points: 280 clustered at (0,0,0) with slight jitter, 20 at (1000,1000,1000).
    std::vector<float> x(300), y(300), z(300);
    for (int i = 0; i < 280; ++i) {
        x[static_cast<size_t>(i)] = static_cast<float>(i) * 1e-4f;
        y[static_cast<size_t>(i)] = 0.0f;
        z[static_cast<size_t>(i)] = 0.0f;
    }
    for (int i = 280; i < 300; ++i) {
        x[static_cast<size_t>(i)] = 1000.0f;
        y[static_cast<size_t>(i)] = 1000.0f;
        z[static_cast<size_t>(i)] = 1000.0f;
    }
    std::vector<uint32_t> idx(300);
    std::iota(idx.begin(), idx.end(), 0u);
    sog::sort_morton_subset(x.data(), y.data(), z.data(), idx.data(), 300);

    // Verify permutation integrity.
    std::vector<bool> seen(300, false);
    for (uint32_t v : idx) {
        EXPECT_TRUE(v < 300 && !seen[v]);
        seen[v] = true;
    }
}

void test_truncated_ply_rejected() {
    TempDir tmp("gaussian_sog_test_trunc");
    std::vector<SyntheticGaussian> pts(10);
    for (int i = 0; i < 10; ++i) {
        pts[static_cast<size_t>(i)] = {
            static_cast<float>(i), 0.0f, 0.0f,
            {1.0f, 0.0f, 0.0f, 0.0f},
            {-2.0f, -2.0f, -2.0f},
            0.0f,
            {0.5f, 0.5f, 0.5f},
            {}
        };
    }
    const auto p = tmp.path / "truncated.ply";
    write_synthetic_ply(p, pts, 0, true);
    bool threw = false;
    try {
        (void)sog::open_ply_lod_file(p, 0);
    } catch (const std::runtime_error& e) {
        threw = std::string(e.what()).find("Truncated") != std::string::npos;
    }
    EXPECT_TRUE(threw);
}

void test_unit_roundtrip_and_multilod_unicode() {
    TempDir tmp("gaussian_sog_test_中文路径 空格");

    auto make_cloud = [](uint32_t n, int sh_bands) {
        const int rest = sh_bands == 0 ? 0 : (sh_bands == 1 ? 9 : (sh_bands == 2 ? 24 : 45));
        std::vector<SyntheticGaussian> pts(n);
        for (uint32_t i = 0; i < n; ++i) {
            float t = static_cast<float>(i) / static_cast<float>(std::max(1u, n));
            SyntheticGaussian g;
            g.x = -5.0f + 10.0f * t;
            g.y = std::sin(t * 12.0f) * 3.0f;
            g.z = std::cos(t * 7.0f) * 2.0f;
            g.rot[0] = 0.8f;
            g.rot[1] = 0.2f * std::sin(t);
            g.rot[2] = 0.3f * std::cos(t);
            g.rot[3] = 0.1f;
            g.scale[0] = (i == 0) ? -std::numeric_limits<float>::infinity() : (-3.0f + t);
            g.scale[1] = -2.5f + 0.5f * t;
            g.scale[2] = -2.0f;
            g.opacity = (i == 0) ? std::numeric_limits<float>::infinity() : (-1.0f + 2.0f * t);
            g.f_dc[0] = -0.5f + t;
            g.f_dc[1] = 0.2f - 0.4f * t;
            g.f_dc[2] = 0.1f + 0.3f * t;
            g.f_rest.resize(static_cast<size_t>(rest));
            for (int r = 0; r < rest; ++r) {
                g.f_rest[static_cast<size_t>(r)] = 0.05f * std::sin(t * 10.0f + static_cast<float>(r));
            }
            pts[i] = std::move(g);
        }
        return pts;
    };

    // Test small counts & SH3 (n=63 -> paletteSize=32) + multi-LOD end-to-end.
    const auto lod0 = tmp.path / "lod-0.ply";
    const auto lod1 = tmp.path / "lod-1.ply";
    write_synthetic_ply(lod0, make_cloud(1025, 3), 3);
    write_synthetic_ply(lod1, make_cloud(63, 3), 3);

    const auto out_meta = tmp.path / "out_streamed" / "lod-meta.json";
    sog::StreamedSogOptions opts;
    opts.inputs = {{0, lod0}, {1, lod1}};
    opts.output_meta_path = out_meta;
    opts.chunk_count_k = 512;
    opts.chunk_extent = 16.0f;
    opts.chunk_min_k = 8;
    opts.sh_iterations = 4;
    opts.num_threads = 2;

    const auto summary = sog::write_streamed_sog(opts);
    EXPECT_TRUE(summary.lod_levels == 2);
    EXPECT_TRUE(summary.total_count == 1088);
    EXPECT_TRUE(summary.counts.size() == 2 && summary.counts[0] == 1025 && summary.counts[1] == 63);
    EXPECT_TRUE(std::filesystem::is_regular_file(out_meta));

    // Verify WebP files decode cleanly via libwebp.
    const auto unit0_dir = out_meta.parent_path() / "0_0";
    const auto unit1_dir = out_meta.parent_path() / "1_0";
    for (const auto& udir : {unit0_dir, unit1_dir}) {
        EXPECT_TRUE(std::filesystem::is_regular_file(udir / "meta.json"));
        for (const char* name : {"means_l.webp", "means_u.webp", "quats.webp", "scales.webp", "sh0.webp",
                                 "shN_centroids.webp", "shN_labels.webp"}) {
            const auto wp = udir / name;
            EXPECT_TRUE(std::filesystem::is_regular_file(wp));
            std::ifstream ifs(wp, std::ios::binary);
            std::vector<uint8_t> bytes((std::istreambuf_iterator<char>(ifs)), {});
            uint32_t w = 0, h = 0;
            auto rgba = sog::decode_webp_rgba(bytes.data(), bytes.size(), w, h);
            EXPECT_TRUE(w > 0 && h > 0 && rgba.size() == static_cast<size_t>(w) * h * 4);
        }
    }
}

void test_kmeans_ivf_vs_exact_and_reproducibility() {
    // k=1024 (>512 triggers IVF vs Exact), dims=45, num_rows=2500.
    const uint32_t n = 2500;
    const uint32_t dims = 45;
    const uint32_t k = 1024;
    std::vector<float> pts(static_cast<size_t>(n) * dims);
    for (uint32_t i = 0; i < n; ++i) {
        const float cluster = static_cast<float>(i % 64) * 0.25f;
        for (uint32_t d = 0; d < dims; ++d) {
            pts[static_cast<size_t>(i) * dims + d] =
                cluster + 0.02f * std::sin(static_cast<float>(i * 7 + d * 13));
        }
    }

    auto compute_sse = [&](const sog::KMeansResult& km) {
        double sse = 0.0;
        for (uint32_t i = 0; i < n; ++i) {
            EXPECT_TRUE(km.labels[i] < km.num_centroids);
            const float* p = pts.data() + static_cast<size_t>(i) * dims;
            const float* c = km.centroids.data() + static_cast<size_t>(km.labels[i]) * dims;
            for (uint32_t d = 0; d < dims; ++d) {
                double diff = static_cast<double>(p[d]) - static_cast<double>(c[d]);
                sse += diff * diff;
            }
        }
        return sse;
    };

    // 1. Reproducibility: 1 thread vs 4 threads with same seed must match bit-for-bit.
    auto ivf_t1 = sog::kmeans_sh_interleaved(pts.data(), n, dims, k, 4, 1, 12345ULL, sog::ShSearchMode::Ivf, 12, sog::GpuMode::Cpu);
    auto ivf_t4 = sog::kmeans_sh_interleaved(pts.data(), n, dims, k, 4, 4, 12345ULL, sog::ShSearchMode::Ivf, 12, sog::GpuMode::Cpu);
    EXPECT_TRUE(ivf_t1.labels == ivf_t4.labels);
    EXPECT_TRUE(ivf_t1.centroids == ivf_t4.centroids);

    // 2. Compare IVF SSE against Exact KD-tree SSE on the same data.
    auto exact = sog::kmeans_sh_interleaved(pts.data(), n, dims, k, 4, 4, 12345ULL, sog::ShSearchMode::Exact, 12, sog::GpuMode::Cpu);
    const double sse_ivf = compute_sse(ivf_t4);
    const double sse_exact = compute_sse(exact);
    // IVF reconstruction SSE should stay close to exact.
    EXPECT_TRUE(sse_ivf <= sse_exact * 1.15 + 1e-4);

    // 3. Full-probe IVF (nprobe >= nlist) should match exact SSE tightly.
    auto ivf_full = sog::kmeans_sh_interleaved(pts.data(), n, dims, k, 4, 4, 12345ULL, sog::ShSearchMode::Ivf, 512, sog::GpuMode::Cpu);
    const double sse_full = compute_sse(ivf_full);
    EXPECT_NEAR(sse_full, sse_exact, sse_exact * 0.02 + 1e-3);

    // 4. If CUDA GPU is available, verify cuBLAS GPU exact k-means matches CPU Exact SSE closely.
    std::string gpu_info;
    if (sog::is_cuda_gpu_available(&gpu_info)) {
        auto gpu_res = sog::kmeans_sh_interleaved(
            pts.data(), n, dims, k, 4, 4, 12345ULL, sog::ShSearchMode::Exact, 12, sog::GpuMode::Cuda);
        const double sse_gpu = compute_sse(gpu_res);
        EXPECT_NEAR(sse_gpu, sse_exact, sse_exact * 0.10 + 1e-3);

        // Realistic SH-range [-0.5, 0.5] points should match CPU exact within < 1%.
        std::vector<float> sh_pts(static_cast<size_t>(n) * dims);
        for (uint32_t i = 0; i < n; ++i) {
            for (uint32_t d = 0; d < dims; ++d) {
                sh_pts[static_cast<size_t>(i) * dims + d] =
                    0.35f * std::sin(static_cast<float>(i % 64) * 0.3f + static_cast<float>(d) * 0.2f) +
                    0.05f * std::cos(static_cast<float>(i * 11 + d * 7));
            }
        }
        auto sh_cpu = sog::kmeans_sh_interleaved(
            sh_pts.data(), n, dims, k, 4, 4, 12345ULL, sog::ShSearchMode::Exact, 12, sog::GpuMode::Cpu);
        auto sh_gpu = sog::kmeans_sh_interleaved(
            sh_pts.data(), n, dims, k, 4, 4, 12345ULL, sog::ShSearchMode::Exact, 12, sog::GpuMode::Cuda);
        double sh_sse_cpu = 0.0, sh_sse_gpu = 0.0;
        for (uint32_t i = 0; i < n; ++i) {
            for (uint32_t d = 0; d < dims; ++d) {
                double dc = static_cast<double>(sh_pts[static_cast<size_t>(i) * dims + d]) -
                            static_cast<double>(sh_cpu.centroids[static_cast<size_t>(sh_cpu.labels[i]) * dims + d]);
                double dg = static_cast<double>(sh_pts[static_cast<size_t>(i) * dims + d]) -
                            static_cast<double>(sh_gpu.centroids[static_cast<size_t>(sh_gpu.labels[i]) * dims + d]);
                sh_sse_cpu += dc * dc;
                sh_sse_gpu += dg * dg;
            }
        }
        EXPECT_NEAR(sh_sse_gpu, sh_sse_cpu, sh_sse_cpu * 0.01 + 1e-4);
        std::cout << "CUDA k-means verified on " << gpu_info
                  << " (SH-range SSE gpu=" << sh_sse_gpu << " vs cpu=" << sh_sse_cpu << ")\n";
    }
}

void test_fast_quality_drops_shn() {
    TempDir tmp("gaussian_sog_test_fast_sh0");
    std::vector<SyntheticGaussian> pts(100);
    for (int i = 0; i < 100; ++i) {
        pts[static_cast<size_t>(i)] = {
            static_cast<float>(i) * 0.1f, 0.0f, 0.0f,
            {1.0f, 0.0f, 0.0f, 0.0f},
            {-2.0f, -2.0f, -2.0f},
            0.5f,
            {0.2f, 0.3f, 0.4f},
            std::vector<float>(45, 0.05f),
        };
    }
    const auto lod0 = tmp.path / "lod-0.ply";
    write_synthetic_ply(lod0, pts, 3);

    const auto out_meta = tmp.path / "out" / "lod-meta.json";
    sog::StreamedSogOptions opts;
    opts.inputs = {{0, lod0}};
    opts.output_meta_path = out_meta;
    opts.sh_bands = 0;  // fast preset
    const auto summary = sog::write_streamed_sog(opts);
    EXPECT_TRUE(summary.total_count == 100);
    const auto udir = out_meta.parent_path() / "0_0";
    EXPECT_TRUE(!std::filesystem::exists(udir / "shN_centroids.webp"));
    EXPECT_TRUE(!std::filesystem::exists(udir / "shN_labels.webp"));
}

void test_streamed_sog_inherits_geo_origin() {
    TempDir tmp("gaussian_sog_test_geo_origin");
    std::vector<SyntheticGaussian> pts(16);
    for (int i = 0; i < 16; ++i) {
        pts[static_cast<size_t>(i)] = {
            static_cast<float>(i) * 0.5f, 1.0f, -2.0f,
            {1.0f, 0.0f, 0.0f, 0.0f},
            {-2.0f, -2.0f, -2.0f},
            0.5f,
            {0.2f, 0.3f, 0.4f},
            {},
        };
    }
    const std::string geo_ok =
        "comment epsg 4549\n"
        "comment offsetx 552806.7807693705\n"
        "comment offsety 3078179.024898595\n"
        "comment offsetz 104.08879491042471\n"
        "comment shiftx 0.0\n"
        "comment shifty 0.0\n"
        "comment shiftz 0.0\n"
        "comment scalex 1.0\n"
        "comment scaley 1.0\n"
        "comment scalez 1.0\n";
    const auto lod0 = tmp.path / "lod-0.ply";
    const auto lod1 = tmp.path / "lod-1.ply";
    write_synthetic_ply(lod0, pts, 0, false, geo_ok);
    write_synthetic_ply(lod1, pts, 0, false, geo_ok);

    const auto out_ok = tmp.path / "out_ok" / "lod-meta.json";
    sog::StreamedSogOptions opts;
    opts.inputs = {{0, lod0}, {1, lod1}};
    opts.output_meta_path = out_ok;
    opts.sh_bands = 0;
    sog::write_streamed_sog(opts);

    std::ifstream ifs_ok(out_ok);
    std::string content_ok((std::istreambuf_iterator<char>(ifs_ok)), std::istreambuf_iterator<char>());
    EXPECT_TRUE(content_ok.find("\"epsg\":4549") != std::string::npos);
    const size_t off_pos = content_ok.find("\"offset\":[");
    EXPECT_TRUE(off_pos != std::string::npos);
    double ox = 0.0, oy = 0.0, oz = 0.0;
    char c1 = 0, c2 = 0, c3 = 0;
    std::istringstream off_ss(content_ok.substr(off_pos + 10));
    EXPECT_TRUE(static_cast<bool>(off_ss >> ox >> c1 >> oy >> c2 >> oz >> c3));
    EXPECT_TRUE(c1 == ',' && c2 == ',' && c3 == ']');
    EXPECT_NEAR(ox, 552806.7807693705, 1e-9);
    EXPECT_NEAR(oy, 3078179.024898595, 1e-9);
    EXPECT_NEAR(oz, 104.08879491042471, 1e-9);

    // Mismatched EPSG across LODs must NOT emit epsg/offset.
    const std::string geo_mismatch =
        "comment epsg 4548\n"
        "comment offsetx 552806.7807693705\n"
        "comment offsety 3078179.024898595\n"
        "comment offsetz 104.08879491042471\n";
    const auto lod1_bad = tmp.path / "lod-1-bad.ply";
    write_synthetic_ply(lod1_bad, pts, 0, false, geo_mismatch);
    const auto out_bad = tmp.path / "out_bad" / "lod-meta.json";
    opts.inputs = {{0, lod0}, {1, lod1_bad}};
    opts.output_meta_path = out_bad;
    sog::write_streamed_sog(opts);

    std::ifstream ifs_bad(out_bad);
    std::string content_bad((std::istreambuf_iterator<char>(ifs_bad)), std::istreambuf_iterator<char>());
    EXPECT_TRUE(content_bad.find("\"epsg\"") == std::string::npos);
    EXPECT_TRUE(content_bad.find("\"offset\":[") == std::string::npos);
}

}  // namespace

int main() {
    try {
        test_sh_palette_sizes();
        test_rotated_box_bound();
        test_special_values_contract();
        test_quantize_1d_edge_cases();
        test_morton_degenerate_and_refine();
        test_truncated_ply_rejected();
        test_unit_roundtrip_and_multilod_unicode();
        test_kmeans_ivf_vs_exact_and_reproducibility();
        test_fast_quality_drops_shn();
        test_streamed_sog_inherits_geo_origin();
        std::cout << "All gaussian_sog_tests passed!\n";
        return 0;
    } catch (const std::exception& ex) {
        std::cerr << "TEST FAILURE: " << ex.what() << "\n";
        return 1;
    }
}
