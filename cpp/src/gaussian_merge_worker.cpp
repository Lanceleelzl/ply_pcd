// SPDX-License-Identifier: GPL-3.0-or-later
// High-throughput multi-threaded Gaussian PLY clipper and LOD merger.
// Invoked as a standalone child process by service/gaussian_merge.py to bypass
// the Python GIL and accelerate per-point transforms, polygon clipping, and IO.

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

namespace {

enum class ScalarType : uint8_t {
    Int8,
    UInt8,
    Int16,
    UInt16,
    Int32,
    UInt32,
    Float32,
    Float64,
};

ScalarType parse_scalar_type(const std::string& code) {
    if (code == "b") return ScalarType::Int8;
    if (code == "B") return ScalarType::UInt8;
    if (code == "h") return ScalarType::Int16;
    if (code == "H") return ScalarType::UInt16;
    if (code == "i") return ScalarType::Int32;
    if (code == "I") return ScalarType::UInt32;
    if (code == "f") return ScalarType::Float32;
    if (code == "d") return ScalarType::Float64;
    throw std::runtime_error("Unsupported scalar type code: " + code);
}

inline double read_scalar(const uint8_t* ptr, ScalarType type) {
    switch (type) {
        case ScalarType::Int8: {
            int8_t v;
            std::memcpy(&v, ptr, sizeof(v));
            return static_cast<double>(v);
        }
        case ScalarType::UInt8: {
            uint8_t v;
            std::memcpy(&v, ptr, sizeof(v));
            return static_cast<double>(v);
        }
        case ScalarType::Int16: {
            int16_t v;
            std::memcpy(&v, ptr, sizeof(v));
            return static_cast<double>(v);
        }
        case ScalarType::UInt16: {
            uint16_t v;
            std::memcpy(&v, ptr, sizeof(v));
            return static_cast<double>(v);
        }
        case ScalarType::Int32: {
            int32_t v;
            std::memcpy(&v, ptr, sizeof(v));
            return static_cast<double>(v);
        }
        case ScalarType::UInt32: {
            uint32_t v;
            std::memcpy(&v, ptr, sizeof(v));
            return static_cast<double>(v);
        }
        case ScalarType::Float32: {
            float v;
            std::memcpy(&v, ptr, sizeof(v));
            return static_cast<double>(v);
        }
        case ScalarType::Float64: {
            double v;
            std::memcpy(&v, ptr, sizeof(v));
            return v;
        }
    }
    return 0.0;
}

inline void write_scalar(uint8_t* ptr, ScalarType type, double value) {
    switch (type) {
        case ScalarType::Int8: {
            int8_t v = static_cast<int8_t>(value);
            std::memcpy(ptr, &v, sizeof(v));
            break;
        }
        case ScalarType::UInt8: {
            uint8_t v = static_cast<uint8_t>(value);
            std::memcpy(ptr, &v, sizeof(v));
            break;
        }
        case ScalarType::Int16: {
            int16_t v = static_cast<int16_t>(value);
            std::memcpy(ptr, &v, sizeof(v));
            break;
        }
        case ScalarType::UInt16: {
            uint16_t v = static_cast<uint16_t>(value);
            std::memcpy(ptr, &v, sizeof(v));
            break;
        }
        case ScalarType::Int32: {
            int32_t v = static_cast<int32_t>(value);
            std::memcpy(ptr, &v, sizeof(v));
            break;
        }
        case ScalarType::UInt32: {
            uint32_t v = static_cast<uint32_t>(value);
            std::memcpy(ptr, &v, sizeof(v));
            break;
        }
        case ScalarType::Float32: {
            float v = static_cast<float>(value);
            std::memcpy(ptr, &v, sizeof(v));
            break;
        }
        case ScalarType::Float64: {
            std::memcpy(ptr, &value, sizeof(value));
            break;
        }
    }
}

struct FieldSpec {
    ScalarType type = ScalarType::Float32;
    size_t offset = 0;
};

struct CopySpan {
    size_t dst_pos = 0;
    size_t src_pos = 0;
    size_t length = 0;
};

struct CastField {
    ScalarType dst_type = ScalarType::Float32;
    size_t dst_pos = 0;
    ScalarType src_type = ScalarType::Float32;
    size_t src_pos = 0;
};

enum class RegionKind : uint8_t {
    PerModel,
    Clip,
    Select,
    Keep,
    Remove,
};

enum class PerModelAction : uint8_t {
    None,
    RemoveInside,
    RemoveOutside,
};

struct Region {
    RegionKind kind = RegionKind::PerModel;
    bool side_inside = true; // for Clip / Select
    int owner_model = -1;    // for Keep / Remove
    std::vector<PerModelAction> actions; // for PerModel
    std::vector<uint8_t> model_mask;     // for Clip / Select
    double min_x = 0.0;
    double max_x = 0.0;
    double min_y = 0.0;
    double max_y = 0.0;
    std::vector<double> poly_x;
    std::vector<double> poly_y;
};

struct ModelSpec {
    std::string path;
    uint64_t count = 0;
    size_t stride = 0;
    uint64_t data_start = 0;

    FieldSpec xyz[3];
    FieldSpec scale[3];
    FieldSpec rot[4];

    int axes[3] = {1, 2, 3};
    double factor = 1.0;
    double shift[3] = {0.0, 0.0, 0.0};
    double rotation[4] = {1.0, 0.0, 0.0, 0.0};
    bool has_registration = false;
    double reg_matrix[3][4] = {
        {1.0, 0.0, 0.0, 0.0},
        {0.0, 1.0, 0.0, 0.0},
        {0.0, 0.0, 1.0, 0.0},
    };

    double size_adjustment = 0.0;
    bool has_size_adjustment = false;
    double file_rotation[4] = {1.0, 0.0, 0.0, 0.0};
    bool has_file_rotation = false;

    bool direct_copy = true;
    std::vector<CopySpan> copy_spans;
    std::vector<CastField> cast_fields;

    // Precomputed affine transform: scene_point = affine_m * source_point + affine_t
    double affine_m[3][3] = {};
    double affine_t[3] = {};
};

struct JobSpec {
    std::string output_path;
    size_t out_stride = 0;
    FieldSpec out_xyz[3];
    FieldSpec out_scale[3];
    FieldSpec out_rot[4];
    int target_axes[3] = {1, 2, 3};
    double target_factor = 1.0;
    int threads = 0;
    std::vector<std::string> header_lines;
    std::vector<ModelSpec> models;
    std::vector<Region> regions;
};

inline void rotate_point_3d(const double q[4], const double p[3], double out[3]) {
    const double w = q[0], x = q[1], y = q[2], z = q[3];
    if (x == 0.0 && y == 0.0 && z == 0.0) {
        out[0] = p[0];
        out[1] = p[1];
        out[2] = p[2];
        return;
    }
    const double tx = 2.0 * (y * p[2] - z * p[1]);
    const double ty = 2.0 * (z * p[0] - x * p[2]);
    const double tz = 2.0 * (x * p[1] - y * p[0]);
    out[0] = p[0] + w * tx + y * tz - z * ty;
    out[1] = p[1] + w * ty + z * tx - x * tz;
    out[2] = p[2] + w * tz + x * ty - y * tx;
}

inline void multiply_quat(const double a[4], const double b[4], double out[4]) {
    out[0] = a[0] * b[0] - a[1] * b[1] - a[2] * b[2] - a[3] * b[3];
    out[1] = a[0] * b[1] + a[1] * b[0] + a[2] * b[3] - a[3] * b[2];
    out[2] = a[0] * b[2] - a[1] * b[3] + a[2] * b[0] + a[3] * b[1];
    out[3] = a[0] * b[3] + a[1] * b[2] - a[2] * b[1] + a[3] * b[0];
}

void precompute_model_affine(ModelSpec& m) {
    // Evaluate the exact Python transform on basis vectors e0, e1, e2 and origin 0
    // so that scene_point = affine_m * source_point + affine_t matches identically.
    auto eval = [&](const double src[3], double out[3]) {
        double sv[3];
        for (int i = 0; i < 3; ++i) {
            const int ax = m.axes[i];
            sv[i] = src[std::abs(ax) - 1] * (ax > 0 ? 1.0 : -1.0) * m.factor;
        }
        double reg[3];
        if (m.has_registration) {
            for (int r = 0; r < 3; ++r) {
                reg[r] = m.reg_matrix[r][0] * sv[0] + m.reg_matrix[r][1] * sv[1] +
                         m.reg_matrix[r][2] * sv[2] + m.reg_matrix[r][3];
            }
        } else {
            reg[0] = sv[0];
            reg[1] = sv[1];
            reg[2] = sv[2];
        }
        double rot[3];
        rotate_point_3d(m.rotation, reg, rot);
        out[0] = rot[0] + m.shift[0];
        out[1] = rot[1] + m.shift[1];
        out[2] = rot[2] + m.shift[2];
    };

    const double zero[3] = {0.0, 0.0, 0.0};
    eval(zero, m.affine_t);
    for (int col = 0; col < 3; ++col) {
        double basis[3] = {0.0, 0.0, 0.0};
        basis[col] = 1.0;
        double img[3];
        eval(basis, img);
        for (int row = 0; row < 3; ++row) {
            m.affine_m[row][col] = img[row] - m.affine_t[row];
        }
    }
}

inline bool polygon_contains(const Region& region, double x, double y) {
    const size_t n = region.poly_x.size();
    bool inside = false;
    double x1 = region.poly_x[n - 1];
    double y1 = region.poly_y[n - 1];
    for (size_t i = 0; i < n; ++i) {
        const double x2 = region.poly_x[i];
        const double y2 = region.poly_y[i];
        const double cross = (x - x1) * (y2 - y1) - (y - y1) * (x2 - x1);
        if (std::abs(cross) <= 1e-9 &&
            std::min(x1, x2) - 1e-9 <= x && x <= std::max(x1, x2) + 1e-9 &&
            std::min(y1, y2) - 1e-9 <= y && y <= std::max(y1, y2) + 1e-9) {
            return true;
        }
        if ((y1 > y) != (y2 > y) && x < (x2 - x1) * (y - y1) / (y2 - y1) + x1) {
            inside = !inside;
        }
        x1 = x2;
        y1 = y2;
    }
    return inside;
}

struct ModelRegionPlan {
    std::vector<const Region*> filter_regions; // per_model / clip / select / remove affecting this model
    std::vector<const Region*> keep_regions;   // all keep regions (needed for owner check)
};

ModelRegionPlan build_model_region_plan(int model_idx, const std::vector<Region>& regions) {
    ModelRegionPlan plan;
    for (const auto& r : regions) {
        switch (r.kind) {
            case RegionKind::PerModel:
                if (model_idx < static_cast<int>(r.actions.size()) &&
                    r.actions[model_idx] != PerModelAction::None) {
                    plan.filter_regions.push_back(&r);
                }
                break;
            case RegionKind::Clip:
                if (model_idx < static_cast<int>(r.model_mask.size()) && r.model_mask[model_idx]) {
                    plan.filter_regions.push_back(&r);
                }
                break;
            case RegionKind::Select:
                if (model_idx < static_cast<int>(r.model_mask.size()) && !r.model_mask[model_idx]) {
                    plan.filter_regions.push_back(&r);
                }
                break;
            case RegionKind::Remove:
                if (r.owner_model == model_idx) {
                    plan.filter_regions.push_back(&r);
                }
                break;
            case RegionKind::Keep:
                plan.keep_regions.push_back(&r);
                break;
        }
    }
    return plan;
}

enum class KeepResult : uint8_t {
    Keep,
    Drop,
    Conflict,
};

inline KeepResult evaluate_keep(double x, double y, int model_idx, const ModelRegionPlan& plan) {
    for (const Region* r : plan.filter_regions) {
        const bool in_bbox = (r->min_x <= x && x <= r->max_x && r->min_y <= y && y <= r->max_y);
        const bool inside = in_bbox && polygon_contains(*r, x, y);
        switch (r->kind) {
            case RegionKind::PerModel: {
                const auto action = r->actions[model_idx];
                if ((action == PerModelAction::RemoveInside && inside) ||
                    (action == PerModelAction::RemoveOutside && !inside)) {
                    return KeepResult::Drop;
                }
                break;
            }
            case RegionKind::Clip:
                if (inside != r->side_inside) {
                    return KeepResult::Drop;
                }
                break;
            case RegionKind::Select:
                if (inside == r->side_inside) {
                    return KeepResult::Drop;
                }
                break;
            case RegionKind::Remove:
                if (inside) {
                    return KeepResult::Drop;
                }
                break;
            case RegionKind::Keep:
                break;
        }
    }
    if (!plan.keep_regions.empty()) {
        int owner = -1;
        for (const Region* r : plan.keep_regions) {
            if (r->min_x <= x && x <= r->max_x && r->min_y <= y && y <= r->max_y &&
                polygon_contains(*r, x, y)) {
                if (owner != -1 && owner != r->owner_model) {
                    return KeepResult::Conflict;
                }
                owner = r->owner_model;
            }
        }
        if (owner != -1 && owner != model_idx) {
            return KeepResult::Drop;
        }
    }
    return KeepResult::Keep;
}

std::filesystem::path path_from_utf8(const std::string& utf8) {
#ifdef _WIN32
    if (utf8.empty()) return {};
    int wide_len = MultiByteToWideChar(CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), nullptr, 0);
    std::wstring wide(static_cast<size_t>(wide_len), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), wide.data(), wide_len);
    return std::filesystem::path(wide);
#else
    return std::filesystem::path(utf8);
#endif
}

FILE* open_file_utf8(const std::string& utf8, const char* mode) {
#ifdef _WIN32
    auto wpath = path_from_utf8(utf8).wstring();
    std::wstring wmode;
    for (const char* p = mode; *p; ++p) wmode.push_back(static_cast<wchar_t>(*p));
    FILE* f = nullptr;
    if (_wfopen_s(&f, wpath.c_str(), wmode.c_str()) != 0) {
        return nullptr;
    }
    return f;
#else
    return std::fopen(utf8.c_str(), mode);
#endif
}

int seek64(FILE* f, uint64_t offset) {
#ifdef _WIN32
    return _fseeki64(f, static_cast<__int64>(offset), SEEK_SET);
#else
    return fseeko(f, static_cast<off_t>(offset), SEEK_SET);
#endif
}

std::vector<std::string> split_tabs(const std::string& line) {
    std::vector<std::string> parts;
    size_t start = 0;
    while (true) {
        size_t pos = line.find('\t', start);
        if (pos == std::string::npos) {
            parts.push_back(line.substr(start));
            break;
        }
        parts.push_back(line.substr(start, pos - start));
        start = pos + 1;
    }
    return parts;
}

JobSpec parse_job_file(const std::string& job_path) {
    std::ifstream in(path_from_utf8(job_path), std::ios::binary);
    if (!in) {
        throw std::runtime_error("Cannot open job spec file");
    }
    JobSpec job;
    std::string line;
    ModelSpec* current_model = nullptr;
    Region* current_region = nullptr;

    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) continue;
        auto parts = split_tabs(line);
        const std::string& tag = parts[0];

        if (tag == "OUTPUT") {
            job.output_path = parts.at(1);
        } else if (tag == "OUT_STRIDE") {
            job.out_stride = std::stoull(parts.at(1));
        } else if (tag == "OUT_XYZ") {
            for (int i = 0; i < 3; ++i) {
                job.out_xyz[i].type = parse_scalar_type(parts.at(1 + i * 2));
                job.out_xyz[i].offset = std::stoull(parts.at(2 + i * 2));
            }
        } else if (tag == "OUT_SCALE") {
            for (int i = 0; i < 3; ++i) {
                job.out_scale[i].type = parse_scalar_type(parts.at(1 + i * 2));
                job.out_scale[i].offset = std::stoull(parts.at(2 + i * 2));
            }
        } else if (tag == "OUT_ROT") {
            for (int i = 0; i < 4; ++i) {
                job.out_rot[i].type = parse_scalar_type(parts.at(1 + i * 2));
                job.out_rot[i].offset = std::stoull(parts.at(2 + i * 2));
            }
        } else if (tag == "TARGET_TRANSFORM") {
            job.target_axes[0] = std::stoi(parts.at(1));
            job.target_axes[1] = std::stoi(parts.at(2));
            job.target_axes[2] = std::stoi(parts.at(3));
            job.target_factor = std::stod(parts.at(4));
        } else if (tag == "THREADS") {
            job.threads = std::stoi(parts.at(1));
        } else if (tag == "HEADER_LINE") {
            job.header_lines.push_back(parts.size() > 1 ? parts[1] : "");
        } else if (tag == "MODEL") {
            job.models.emplace_back();
            current_model = &job.models.back();
            current_region = nullptr;
            current_model->path = parts.at(1);
            current_model->count = std::stoull(parts.at(2));
            current_model->stride = std::stoull(parts.at(3));
            current_model->data_start = std::stoull(parts.at(4));
        } else if (tag == "MODEL_XYZ" && current_model) {
            for (int i = 0; i < 3; ++i) {
                current_model->xyz[i].type = parse_scalar_type(parts.at(1 + i * 2));
                current_model->xyz[i].offset = std::stoull(parts.at(2 + i * 2));
            }
        } else if (tag == "MODEL_SCALE" && current_model) {
            for (int i = 0; i < 3; ++i) {
                current_model->scale[i].type = parse_scalar_type(parts.at(1 + i * 2));
                current_model->scale[i].offset = std::stoull(parts.at(2 + i * 2));
            }
        } else if (tag == "MODEL_ROT" && current_model) {
            for (int i = 0; i < 4; ++i) {
                current_model->rot[i].type = parse_scalar_type(parts.at(1 + i * 2));
                current_model->rot[i].offset = std::stoull(parts.at(2 + i * 2));
            }
        } else if (tag == "MODEL_TRANSFORM" && current_model) {
            current_model->axes[0] = std::stoi(parts.at(1));
            current_model->axes[1] = std::stoi(parts.at(2));
            current_model->axes[2] = std::stoi(parts.at(3));
            current_model->factor = std::stod(parts.at(4));
            current_model->shift[0] = std::stod(parts.at(5));
            current_model->shift[1] = std::stod(parts.at(6));
            current_model->shift[2] = std::stod(parts.at(7));
            for (int i = 0; i < 4; ++i) {
                current_model->rotation[i] = std::stod(parts.at(8 + i));
            }
            current_model->size_adjustment = std::stod(parts.at(12));
            current_model->has_size_adjustment = (current_model->size_adjustment != 0.0);
            for (int i = 0; i < 4; ++i) {
                current_model->file_rotation[i] = std::stod(parts.at(13 + i));
            }
            current_model->has_file_rotation =
                (current_model->file_rotation[1] != 0.0 ||
                 current_model->file_rotation[2] != 0.0 ||
                 current_model->file_rotation[3] != 0.0);
        } else if (tag == "MODEL_REG" && current_model) {
            current_model->has_registration = true;
            for (int r = 0; r < 3; ++r) {
                for (int c = 0; c < 4; ++c) {
                    current_model->reg_matrix[r][c] = std::stod(parts.at(1 + r * 4 + c));
                }
            }
        } else if (tag == "MODEL_DIRECT_COPY" && current_model) {
            current_model->direct_copy = (parts.at(1) == "1");
        } else if (tag == "MODEL_COPY_SPAN" && current_model) {
            current_model->copy_spans.push_back(CopySpan{
                std::stoull(parts.at(1)),
                std::stoull(parts.at(2)),
                std::stoull(parts.at(3)),
            });
        } else if (tag == "MODEL_CAST_FIELD" && current_model) {
            current_model->cast_fields.push_back(CastField{
                parse_scalar_type(parts.at(1)),
                std::stoull(parts.at(2)),
                parse_scalar_type(parts.at(3)),
                std::stoull(parts.at(4)),
            });
        } else if (tag == "REGION") {
            job.regions.emplace_back();
            current_region = &job.regions.back();
            current_model = nullptr;
            const std::string& kind = parts.at(1);
            if (kind == "per_model") {
                current_region->kind = RegionKind::PerModel;
                for (size_t i = 2; i < parts.size(); ++i) {
                    if (parts[i] == "remove_inside") {
                        current_region->actions.push_back(PerModelAction::RemoveInside);
                    } else if (parts[i] == "remove_outside") {
                        current_region->actions.push_back(PerModelAction::RemoveOutside);
                    } else {
                        current_region->actions.push_back(PerModelAction::None);
                    }
                }
            } else if (kind == "clip" || kind == "select") {
                current_region->kind = (kind == "clip") ? RegionKind::Clip : RegionKind::Select;
                current_region->side_inside = (parts.at(2) == "inside");
                current_region->model_mask.assign(job.models.size(), 0);
                for (size_t i = 3; i < parts.size(); ++i) {
                    int idx = std::stoi(parts[i]);
                    if (idx >= 0 && static_cast<size_t>(idx) < current_region->model_mask.size()) {
                        current_region->model_mask[idx] = 1;
                    }
                }
            } else if (kind == "keep" || kind == "remove") {
                current_region->kind = (kind == "keep") ? RegionKind::Keep : RegionKind::Remove;
                current_region->owner_model = std::stoi(parts.at(2));
            } else {
                throw std::runtime_error("Unknown region kind: " + kind);
            }
        } else if (tag == "REGION_POLY" && current_region) {
            const size_t n = (parts.size() - 1) / 2;
            current_region->poly_x.reserve(n);
            current_region->poly_y.reserve(n);
            double min_x = std::numeric_limits<double>::infinity();
            double max_x = -std::numeric_limits<double>::infinity();
            double min_y = std::numeric_limits<double>::infinity();
            double max_y = -std::numeric_limits<double>::infinity();
            for (size_t i = 0; i < n; ++i) {
                double px = std::stod(parts.at(1 + i * 2));
                double py = std::stod(parts.at(2 + i * 2));
                current_region->poly_x.push_back(px);
                current_region->poly_y.push_back(py);
                if (px < min_x) min_x = px;
                if (px > max_x) max_x = px;
                if (py < min_y) min_y = py;
                if (py > max_y) max_y = py;
            }
            current_region->min_x = min_x;
            current_region->max_x = max_x;
            current_region->min_y = min_y;
            current_region->max_y = max_y;
        }
    }

    for (auto& m : job.models) {
        precompute_model_affine(m);
    }
    return job;
}

std::string build_header_string(const std::vector<std::string>& lines, uint64_t vertex_count, size_t fixed_pad_target) {
    // Replace the placeholder "element vertex {COUNT}" with the real count,
    // and insert a fixed-width comment padding line right before end_header so
    // the header byte length is identical before and after writing binary data.
    std::string body;
    body.reserve(2048);
    for (const auto& line : lines) {
        if (line == "element vertex {COUNT}") {
            body += "element vertex ";
            body += std::to_string(vertex_count);
            body += '\n';
        } else if (line == "end_header") {
            if (fixed_pad_target > 0) {
                const std::string end_str = "end_header\n";
                const std::string pad_prefix = "comment pad ";
                const size_t current_len = body.size() + pad_prefix.size() + 1 + end_str.size();
                if (current_len > fixed_pad_target) {
                    throw std::runtime_error("Header overflowed reserved pad size");
                }
                body += pad_prefix;
                body.append(fixed_pad_target - current_len, ' ');
                body += '\n';
            }
            body += "end_header\n";
        } else {
            body += line;
            body += '\n';
        }
    }
    return body;
}

struct WorkerSliceResult {
    std::vector<uint8_t> out_bytes;
    uint64_t kept = 0;
    double bmin[3] = {
        std::numeric_limits<double>::infinity(),
        std::numeric_limits<double>::infinity(),
        std::numeric_limits<double>::infinity(),
    };
    double bmax[3] = {
        -std::numeric_limits<double>::infinity(),
        -std::numeric_limits<double>::infinity(),
        -std::numeric_limits<double>::infinity(),
    };
    bool conflict = false;
};

void process_slice(
    const JobSpec& job,
    int model_idx,
    const ModelSpec& model,
    const ModelRegionPlan& region_plan,
    const uint8_t* src_buf,
    size_t start_idx,
    size_t end_idx,
    WorkerSliceResult& res
) {
    const size_t out_stride = job.out_stride;
    const size_t in_stride = model.stride;
    const size_t slice_count = end_idx - start_idx;
    res.out_bytes.clear();
    res.out_bytes.reserve(slice_count * out_stride);
    res.kept = 0;
    res.conflict = false;
    res.bmin[0] = res.bmin[1] = res.bmin[2] = std::numeric_limits<double>::infinity();
    res.bmax[0] = res.bmax[1] = res.bmax[2] = -std::numeric_limits<double>::infinity();

    // Target file_vector mapping: result[abs(file_axis)-1] = scene[scene_axis] * sign / target_factor
    int dst_axis_idx[3];
    double dst_axis_mul[3];
    const double inv_target = 1.0 / job.target_factor;
    for (int s = 0; s < 3; ++s) {
        const int fa = job.target_axes[s];
        dst_axis_idx[s] = std::abs(fa) - 1;
        dst_axis_mul[s] = (fa > 0 ? 1.0 : -1.0) * inv_target;
    }

    const auto& M = model.affine_m;
    const auto& T = model.affine_t;

    const bool no_regions = region_plan.filter_regions.empty() && region_plan.keep_regions.empty();

    std::vector<uint8_t> record_buf(out_stride);
    uint8_t* out_rec = record_buf.data();

    for (size_t i = start_idx; i < end_idx; ++i) {
        const uint8_t* rec = src_buf + i * in_stride;

        const double sx = read_scalar(rec + model.xyz[0].offset, model.xyz[0].type);
        const double sy = read_scalar(rec + model.xyz[1].offset, model.xyz[1].type);
        const double sz = read_scalar(rec + model.xyz[2].offset, model.xyz[2].type);

        const double px = M[0][0] * sx + M[0][1] * sy + M[0][2] * sz + T[0];
        const double py = M[1][0] * sx + M[1][1] * sy + M[1][2] * sz + T[1];
        const double pz = M[2][0] * sx + M[2][1] * sy + M[2][2] * sz + T[2];

        double pt[3];
        pt[dst_axis_idx[0]] = px * dst_axis_mul[0];
        pt[dst_axis_idx[1]] = py * dst_axis_mul[1];
        pt[dst_axis_idx[2]] = pz * dst_axis_mul[2];

        if (!std::isfinite(pt[0]) || !std::isfinite(pt[1]) || !std::isfinite(pt[2])) {
            continue;
        }

        if (!no_regions) {
            const KeepResult kr = evaluate_keep(px, py, model_idx, region_plan);
            if (kr == KeepResult::Drop) {
                continue;
            }
            if (kr == KeepResult::Conflict) {
                res.conflict = true;
                return;
            }
        }

        if (model.direct_copy) {
            std::memcpy(out_rec, rec, out_stride);
        } else {
            std::memset(out_rec, 0, out_stride);
            for (const auto& sp : model.copy_spans) {
                std::memcpy(out_rec + sp.dst_pos, rec + sp.src_pos, sp.length);
            }
            for (const auto& cf : model.cast_fields) {
                const double val = read_scalar(rec + cf.src_pos, cf.src_type);
                write_scalar(out_rec + cf.dst_pos, cf.dst_type, val);
            }
        }

        write_scalar(out_rec + job.out_xyz[0].offset, job.out_xyz[0].type, pt[0]);
        write_scalar(out_rec + job.out_xyz[1].offset, job.out_xyz[1].type, pt[1]);
        write_scalar(out_rec + job.out_xyz[2].offset, job.out_xyz[2].type, pt[2]);

        if (model.has_size_adjustment) {
            for (int a = 0; a < 3; ++a) {
                const double orig = read_scalar(rec + model.scale[a].offset, model.scale[a].type);
                write_scalar(out_rec + job.out_scale[a].offset, job.out_scale[a].type, orig + model.size_adjustment);
            }
        }

        if (model.has_file_rotation) {
            double orig_q[4];
            for (int a = 0; a < 4; ++a) {
                orig_q[a] = read_scalar(rec + model.rot[a].offset, model.rot[a].type);
            }
            double rot_q[4];
            multiply_quat(model.file_rotation, orig_q, rot_q);
            for (int a = 0; a < 4; ++a) {
                write_scalar(out_rec + job.out_rot[a].offset, job.out_rot[a].type, rot_q[a]);
            }
        }

        res.out_bytes.insert(res.out_bytes.end(), out_rec, out_rec + out_stride);
        res.kept += 1;
        for (int a = 0; a < 3; ++a) {
            if (pt[a] < res.bmin[a]) res.bmin[a] = pt[a];
            if (pt[a] > res.bmax[a]) res.bmax[a] = pt[a];
        }
    }
}

int run_merge(const JobSpec& job) {
    uint64_t total_records = 0;
    for (const auto& m : job.models) total_records += m.count;

    // Reserve fixed header size with enough headroom for a 20-digit vertex count + pad line.
    const std::string max_header = build_header_string(job.header_lines, 18446744073709551615ULL, 0);
    const size_t reserved_header_len = max_header.size() + std::string("comment pad \n").size() + 32;
    const std::string placeholder_header = build_header_string(job.header_lines, 0, reserved_header_len);

    FILE* out_file = open_file_utf8(job.output_path, "wb");
    if (!out_file) {
        std::cerr << "Cannot open output PLY for writing: " << job.output_path << "\n";
        return 2;
    }

    // Large 8 MB stdio write buffer
    std::vector<char> out_stdio_buf(8 * 1024 * 1024);
    std::setvbuf(out_file, out_stdio_buf.data(), _IOFBF, out_stdio_buf.size());

    if (std::fwrite(placeholder_header.data(), 1, placeholder_header.size(), out_file) != placeholder_header.size()) {
        std::fclose(out_file);
        std::cerr << "Failed to write PLY header\n";
        return 2;
    }

    const int hw_threads = static_cast<int>(std::thread::hardware_concurrency());
    int num_threads = job.threads > 0 ? job.threads : std::max(1, std::min(hw_threads > 0 ? hw_threads : 4, 8));

    std::vector<uint64_t> counts(job.models.size(), 0);
    double bounds_min[3] = {
        std::numeric_limits<double>::infinity(),
        std::numeric_limits<double>::infinity(),
        std::numeric_limits<double>::infinity(),
    };
    double bounds_max[3] = {
        -std::numeric_limits<double>::infinity(),
        -std::numeric_limits<double>::infinity(),
        -std::numeric_limits<double>::infinity(),
    };

    uint64_t processed = 0;
    uint64_t last_reported = 0;
    bool conflict_detected = false;

    std::vector<uint8_t> read_buf;
    std::vector<WorkerSliceResult> slice_results(static_cast<size_t>(num_threads));

    for (size_t model_idx = 0; model_idx < job.models.size(); ++model_idx) {
        const auto& model = job.models[model_idx];
        const auto region_plan = build_model_region_plan(static_cast<int>(model_idx), job.regions);

        FILE* in_file = open_file_utf8(model.path, "rb");
        if (!in_file) {
            std::fclose(out_file);
            std::filesystem::remove(path_from_utf8(job.output_path));
            std::cerr << "Cannot open input PLY: " << model.path << "\n";
            return 2;
        }
        if (seek64(in_file, model.data_start) != 0) {
            std::fclose(in_file);
            std::fclose(out_file);
            std::filesystem::remove(path_from_utf8(job.output_path));
            std::cerr << "Failed to seek input PLY\n";
            return 2;
        }

        // Target ~16 MB read chunk per batch
        const size_t target_chunk_bytes = 16 * 1024 * 1024;
        const size_t batch_records = std::max<size_t>(1024, target_chunk_bytes / std::max<size_t>(1, model.stride));
        read_buf.resize(batch_records * model.stride);

        uint64_t remaining = model.count;
        while (remaining > 0) {
            const size_t current_batch = static_cast<size_t>(std::min<uint64_t>(remaining, batch_records));
            const size_t bytes_to_read = current_batch * model.stride;
            if (std::fread(read_buf.data(), 1, bytes_to_read, in_file) != bytes_to_read) {
                std::fclose(in_file);
                std::fclose(out_file);
                std::filesystem::remove(path_from_utf8(job.output_path));
                std::cerr << "PLY 数据读取中断\n";
                return 3;
            }

            const int active_threads = (current_batch < 4096) ? 1 : std::min<int>(num_threads, static_cast<int>(current_batch));
            if (active_threads <= 1) {
                process_slice(job, static_cast<int>(model_idx), model, region_plan,
                              read_buf.data(), 0, current_batch, slice_results[0]);
            } else {
                std::vector<std::thread> workers;
                workers.reserve(static_cast<size_t>(active_threads - 1));
                const size_t per_thread = (current_batch + active_threads - 1) / active_threads;
                for (int t = 1; t < active_threads; ++t) {
                    const size_t s = static_cast<size_t>(t) * per_thread;
                    const size_t e = std::min(current_batch, s + per_thread);
                    if (s >= e) {
                        slice_results[t].out_bytes.clear();
                        slice_results[t].kept = 0;
                        slice_results[t].conflict = false;
                        continue;
                    }
                    workers.emplace_back(process_slice, std::cref(job), static_cast<int>(model_idx),
                                         std::cref(model), std::cref(region_plan),
                                         read_buf.data(), s, e, std::ref(slice_results[t]));
                }
                process_slice(job, static_cast<int>(model_idx), model, region_plan,
                              read_buf.data(), 0, std::min(current_batch, per_thread), slice_results[0]);
                for (auto& w : workers) w.join();
            }

            for (int t = 0; t < active_threads; ++t) {
                const auto& sr = slice_results[t];
                if (sr.conflict) {
                    conflict_detected = true;
                    break;
                }
                if (!sr.out_bytes.empty()) {
                    if (std::fwrite(sr.out_bytes.data(), 1, sr.out_bytes.size(), out_file) != sr.out_bytes.size()) {
                        std::fclose(in_file);
                        std::fclose(out_file);
                        std::filesystem::remove(path_from_utf8(job.output_path));
                        std::cerr << "Failed to write merged PLY records\n";
                        return 2;
                    }
                }
                if (sr.kept > 0) {
                    counts[model_idx] += sr.kept;
                    for (int a = 0; a < 3; ++a) {
                        if (sr.bmin[a] < bounds_min[a]) bounds_min[a] = sr.bmin[a];
                        if (sr.bmax[a] > bounds_max[a]) bounds_max[a] = sr.bmax[a];
                    }
                }
            }

            if (conflict_detected) {
                std::fclose(in_file);
                std::fclose(out_file);
                std::filesystem::remove(path_from_utf8(job.output_path));
                std::cerr << "CONFLICT:重叠范围存在互相冲突的保留模型规则\n";
                return 4;
            }

            remaining -= current_batch;
            processed += current_batch;
            if (processed - last_reported >= 200000 || processed == total_records) {
                last_reported = processed;
                std::cout << "{\"type\":\"progress\",\"processed\":" << processed
                          << ",\"total\":" << total_records << "}\n" << std::flush;
            }
        }
        std::fclose(in_file);
    }

    uint64_t total_kept = 0;
    for (uint64_t c : counts) total_kept += c;

    if (total_kept == 0) {
        std::fclose(out_file);
        std::filesystem::remove(path_from_utf8(job.output_path));
        std::cerr << "EMPTY:裁剪后没有保留任何高斯，请调整多边形范围\n";
        return 5;
    }

    // Rewrite final header in-place at offset 0 with exact byte length
    const std::string final_header = build_header_string(job.header_lines, total_kept, reserved_header_len);
    if (final_header.size() != placeholder_header.size()) {
        std::fclose(out_file);
        std::filesystem::remove(path_from_utf8(job.output_path));
        std::cerr << "Internal header size mismatch\n";
        return 2;
    }
    std::fflush(out_file);
    if (seek64(out_file, 0) != 0 ||
        std::fwrite(final_header.data(), 1, final_header.size(), out_file) != final_header.size()) {
        std::fclose(out_file);
        std::filesystem::remove(path_from_utf8(job.output_path));
        std::cerr << "Failed to finalize PLY header\n";
        return 2;
    }
    std::fclose(out_file);

    std::cout << std::setprecision(17);
    std::cout << "{\"type\":\"done\",\"count\":" << total_kept << ",\"by_model\":[";
    for (size_t i = 0; i < counts.size(); ++i) {
        if (i) std::cout << ',';
        std::cout << counts[i];
    }
    std::cout << "],\"bounds\":{\"min\":[" << bounds_min[0] << ',' << bounds_min[1] << ',' << bounds_min[2]
              << "],\"max\":[" << bounds_max[0] << ',' << bounds_max[1] << ',' << bounds_max[2] << "]}}\n"
              << std::flush;
    return 0;
}

} // namespace

int main(int argc, char** argv) {
    if (argc != 2) {
        std::cerr << "Usage: gaussian_merge_worker <job_spec_file>\n";
        return 1;
    }
    try {
        JobSpec job = parse_job_file(argv[1]);
        return run_merge(job);
    } catch (const std::exception& ex) {
        std::cerr << "ERROR:" << ex.what() << "\n";
        return 2;
    }
}
