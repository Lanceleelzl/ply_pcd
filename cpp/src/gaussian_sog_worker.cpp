// SPDX-License-Identifier: GPL-3.0-or-later
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

#include "sog/kmeans_sh.hpp"
#include "sog/ply_lod_reader.hpp"
#include "sog/streamed_sog_writer.hpp"

namespace {

void print_usage() {
    std::cerr
        << "Usage: gaussian_sog_worker --lod <level> <ply_path> [--lod <level> <ply_path> ...] "
        << "--output <path/to/lod-meta.json> [options]\n"
        << "Options:\n"
        << "  --quality <fast|balanced|high>  Quality preset (default: balanced)\n"
        << "                                    fast     : sh_bands=0, sh_search=ivf, sh_iterations=10\n"
        << "                                    balanced : sh_bands=-1, sh_search=ivf, sh_iterations=10\n"
        << "                                    high     : sh_bands=-1, sh_search=exact, sh_iterations=10\n"
        << "  --sh-bands <b|-1>               Max SH bands 0..3 or -1 to keep source (overrides preset)\n"
        << "  --sh-search <ivf|exact>         SH k-means nearest-neighbor mode (overrides preset)\n"
        << "  --sh-iterations <n>             K-means iterations for shN (overrides preset)\n"
        << "  --ivf-nprobe <n>                Coarse buckets probed per point in ivf mode (default: 12)\n"
        << "  --gpu <auto|cuda|cpu>           Compute backend for shN k-means (default: auto)\n"
        << "  --probe-gpu                     Check CUDA GPU availability and exit (0=ready, 1=unavailable)\n"
        << "  --chunk-count <k>               Approx gaussians per chunk in K (default: 512)\n"
        << "  --chunk-extent <m>              Max chunk extent in world units (default: 16)\n"
        << "  --chunk-min <k>                 Min gaussians to split by extent in K (default: 8)\n"
        << "  --threads <n>                   Worker thread budget (default: hardware_concurrency)\n"
        << "  --seed <u64>                    RNG seed for shN k-means\n";
}

#ifdef _WIN32
std::string wide_to_utf8(const wchar_t* wstr) {
    if (!wstr || !*wstr) return {};
    int len = WideCharToMultiByte(CP_UTF8, 0, wstr, -1, nullptr, 0, nullptr, nullptr);
    if (len <= 1) return {};
    std::string out(static_cast<size_t>(len - 1), '\0');
    WideCharToMultiByte(CP_UTF8, 0, wstr, -1, out.data(), len - 1, nullptr, nullptr);
    return out;
}
#endif

sog::ShSearchMode parse_sh_search(const std::string& val) {
    if (val == "ivf") return sog::ShSearchMode::Ivf;
    if (val == "exact") return sog::ShSearchMode::Exact;
    throw std::runtime_error("Invalid --sh-search value '" + val + "' (expected ivf or exact)");
}

sog::GpuMode parse_gpu_mode(const std::string& val) {
    if (val == "auto") return sog::GpuMode::Auto;
    if (val == "cuda") return sog::GpuMode::Cuda;
    if (val == "cpu") return sog::GpuMode::Cpu;
    throw std::runtime_error("Invalid --gpu value '" + val + "' (expected auto, cuda, or cpu)");
}

int run_main(const std::vector<std::string>& args) {
    sog::StreamedSogOptions opts;

    // Collect explicit flags first so argument order never changes effective settings.
    std::string quality = "balanced";
    std::optional<int> explicit_sh_bands;
    std::optional<sog::ShSearchMode> explicit_sh_search;
    std::optional<uint32_t> explicit_sh_iterations;

    for (size_t i = 1; i < args.size(); ++i) {
        const std::string& arg = args[i];
        if (arg == "--help" || arg == "-h") {
            print_usage();
            return 0;
        } else if (arg == "--probe-gpu") {
            std::string info;
            if (sog::is_cuda_gpu_available(&info)) {
                std::fprintf(stdout, "CUDA_AVAILABLE %s\n", info.c_str());
                std::fflush(stdout);
                return 0;
            }
            std::fprintf(stdout, "CUDA_UNAVAILABLE\n");
            std::fflush(stdout);
            return 1;
        } else if (arg == "--gpu") {
            if (i + 1 >= args.size()) throw std::runtime_error("--gpu requires auto|cuda|cpu");
            opts.gpu_mode = parse_gpu_mode(args[++i]);
        } else if (arg == "--lod") {
            if (i + 2 >= args.size()) {
                throw std::runtime_error("--lod requires <level> <path>");
            }
            int level = std::stoi(args[++i]);
            std::filesystem::path p = sog::path_from_utf8(args[++i]);
            opts.inputs.push_back(sog::LodInputSpec{level, std::move(p)});
        } else if (arg == "--output" || arg == "-o") {
            if (i + 1 >= args.size()) {
                throw std::runtime_error("--output requires <path>");
            }
            opts.output_meta_path = sog::path_from_utf8(args[++i]);
        } else if (arg == "--quality") {
            if (i + 1 >= args.size()) throw std::runtime_error("--quality requires fast|balanced|high");
            quality = args[++i];
        } else if (arg == "--sh-search") {
            if (i + 1 >= args.size()) throw std::runtime_error("--sh-search requires ivf|exact");
            explicit_sh_search = parse_sh_search(args[++i]);
        } else if (arg == "--ivf-nprobe") {
            if (i + 1 >= args.size()) throw std::runtime_error("--ivf-nprobe requires a value");
            int val = std::stoi(args[++i]);
            if (val <= 0) throw std::runtime_error("--ivf-nprobe must be positive");
            opts.ivf_nprobe = static_cast<uint32_t>(val);
        } else if (arg == "--chunk-count") {
            if (i + 1 >= args.size()) throw std::runtime_error("--chunk-count requires a value");
            opts.chunk_count_k = static_cast<uint32_t>(std::stoul(args[++i]));
        } else if (arg == "--chunk-extent") {
            if (i + 1 >= args.size()) throw std::runtime_error("--chunk-extent requires a value");
            opts.chunk_extent = std::stof(args[++i]);
        } else if (arg == "--chunk-min") {
            if (i + 1 >= args.size()) throw std::runtime_error("--chunk-min requires a value");
            opts.chunk_min_k = static_cast<uint32_t>(std::stoul(args[++i]));
        } else if (arg == "--sh-iterations") {
            if (i + 1 >= args.size()) throw std::runtime_error("--sh-iterations requires a value");
            int val = std::stoi(args[++i]);
            if (val <= 0) throw std::runtime_error("--sh-iterations must be >= 1");
            explicit_sh_iterations = static_cast<uint32_t>(val);
        } else if (arg == "--sh-bands") {
            if (i + 1 >= args.size()) throw std::runtime_error("--sh-bands requires a value");
            int val = std::stoi(args[++i]);
            if (val < -1 || val > 3) throw std::runtime_error("--sh-bands must be -1 or 0..3");
            explicit_sh_bands = val;
        } else if (arg == "--threads") {
            if (i + 1 >= args.size()) throw std::runtime_error("--threads requires a value");
            opts.num_threads = static_cast<uint32_t>(std::stoul(args[++i]));
        } else if (arg == "--seed") {
            if (i + 1 >= args.size()) throw std::runtime_error("--seed requires a value");
            opts.seed = std::stoull(args[++i]);
        } else {
            throw std::runtime_error("Unknown argument: " + arg);
        }
    }

    if (opts.inputs.empty() || opts.output_meta_path.empty()) {
        print_usage();
        return 2;
    }

    // Resolve preset base values, then apply explicit overrides.
    if (quality == "fast") {
        opts.sh_bands = 0;
        opts.sh_search = sog::ShSearchMode::Ivf;
        opts.sh_iterations = 10;
    } else if (quality == "balanced") {
        opts.sh_bands = -1;
        opts.sh_search = sog::ShSearchMode::Ivf;
        opts.sh_iterations = 10;
    } else if (quality == "high") {
        opts.sh_bands = -1;
        opts.sh_search = sog::ShSearchMode::Exact;
        opts.sh_iterations = 10;
    } else {
        throw std::runtime_error("Invalid --quality preset '" + quality + "' (expected fast, balanced, or high)");
    }

    if (explicit_sh_bands.has_value()) opts.sh_bands = *explicit_sh_bands;
    if (explicit_sh_search.has_value()) opts.sh_search = *explicit_sh_search;
    if (explicit_sh_iterations.has_value()) opts.sh_iterations = *explicit_sh_iterations;

    opts.progress_cb = [](const std::string& phase, int percent) {
        std::fprintf(stdout, "PROGRESS %s %d\n", phase.c_str(), percent);
        std::fflush(stdout);
    };

    const sog::StreamedSogSummary summary = sog::write_streamed_sog(opts);
    std::fprintf(
        stdout,
        "RESULT {\"lodLevels\":%d,\"totalCount\":%llu,\"units\":%u,\"bytesWritten\":%llu}\n",
        summary.lod_levels,
        static_cast<unsigned long long>(summary.total_count),
        summary.num_units,
        static_cast<unsigned long long>(summary.total_bytes_written));
    std::fflush(stdout);
    return 0;
}

}  // namespace

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
    SetConsoleOutputCP(CP_UTF8);
    std::vector<std::string> args;
    args.reserve(static_cast<size_t>(argc));
    for (int i = 0; i < argc; ++i) {
        args.push_back(wide_to_utf8(argv[i]));
    }
    try {
        return run_main(args);
    } catch (const std::exception& ex) {
        std::fprintf(stderr, "ERROR: %s\n", ex.what());
        std::fflush(stderr);
        return 1;
    }
}
#else
int main(int argc, char** argv) {
    std::vector<std::string> args;
    args.reserve(static_cast<size_t>(argc));
    for (int i = 0; i < argc; ++i) {
        args.emplace_back(argv[i]);
    }
    try {
        return run_main(args);
    } catch (const std::exception& ex) {
        std::fprintf(stderr, "ERROR: %s\n", ex.what());
        std::fflush(stderr);
        return 1;
    }
}
#endif
