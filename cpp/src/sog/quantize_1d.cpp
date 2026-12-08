// SPDX-License-Identifier: GPL-3.0-or-later
#include "sog/quantize_1d.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>

namespace sog {

namespace {

std::vector<float> quantize_finite(
    const float* sorted_data,
    size_t n,
    uint32_t k_target,
    double alpha) {
    const double v_min = static_cast<double>(sorted_data[0]);
    const double v_max = static_cast<double>(sorted_data[n - 1]);
    const size_t H = std::min<size_t>(1024, n);
    const double v_range = v_max - v_min;

    const double iqr =
        static_cast<double>(sorted_data[static_cast<size_t>(std::floor(static_cast<double>(n) * 0.75))]) -
        static_cast<double>(sorted_data[static_cast<size_t>(std::floor(static_cast<double>(n) * 0.25))]);
    const double beta = std::max(0.5, std::min(0.999, 1.0 - iqr / v_range));

    std::vector<double> counts(H, 0.0);
    std::vector<double> sums(H, 0.0);
    const double inv_n = 1.0 / static_cast<double>(n);
    const double inv_range = 1.0 / v_range;
    const double Hd = static_cast<double>(H);

    for (size_t i = 0; i < n; ++i) {
        const double val = static_cast<double>(sorted_data[i]);
        const double uniform_pos = (val - v_min) * inv_range;
        const double quantile_pos = static_cast<double>(i) * inv_n;
        double pos = Hd * (beta * quantile_pos + (1.0 - beta) * uniform_pos);
        size_t bin = pos <= 0.0 ? 0 : static_cast<size_t>(std::floor(pos));
        if (bin >= H) bin = H - 1;
        counts[bin] += 1.0;
        sums[bin] += val;
    }

    std::vector<double> centers(H, 0.0);
    std::vector<double> weights(H, 0.0);
    size_t non_empty = 0;
    for (size_t i = 0; i < H; ++i) {
        if (counts[i] > 0.0) {
            centers[i] = sums[i] / counts[i];
            weights[i] = std::pow(counts[i], alpha);
            ++non_empty;
        } else {
            centers[i] = v_min + (static_cast<double>(i) + 0.5) / Hd * v_range;
            weights[i] = 0.0;
        }
    }

    std::vector<double> pref_w(H + 1, 0.0);
    std::vector<double> pref_wx(H + 1, 0.0);
    std::vector<double> pref_wxx(H + 1, 0.0);
    for (size_t i = 0; i < H; ++i) {
        pref_w[i + 1] = pref_w[i] + weights[i];
        pref_wx[i + 1] = pref_wx[i] + weights[i] * centers[i];
        pref_wxx[i + 1] = pref_wxx[i] + weights[i] * centers[i] * centers[i];
    }

    auto range_cost = [&](size_t a, size_t b) -> double {
        const double w = pref_w[b + 1] - pref_w[a];
        if (w <= 0.0) return 0.0;
        const double wx = pref_wx[b + 1] - pref_wx[a];
        const double wxx = pref_wxx[b + 1] - pref_wxx[a];
        const double c = wxx - (wx * wx) / w;
        return c < 0.0 ? 0.0 : c;
    };

    auto range_mean = [&](size_t a, size_t b) -> double {
        const double w = pref_w[b + 1] - pref_w[a];
        if (w <= 0.0) return (centers[a] + centers[b]) * 0.5;
        return (pref_wx[b + 1] - pref_wx[a]) / w;
    };

    const size_t effective_k = std::min<size_t>(k_target, non_empty);
    if (effective_k == 0) {
        return {};
    }

    constexpr double kInf = 1e30;
    std::vector<double> dp_prev(H, kInf);
    std::vector<double> dp_curr(H, kInf);
    std::vector<int32_t> split_table((effective_k + 1) * H, -1);

    for (size_t j = 0; j < H; ++j) {
        dp_prev[j] = range_cost(0, j);
        split_table[1 * H + j] = -1;
    }

    for (size_t m = 2; m <= effective_k; ++m) {
        std::fill(dp_curr.begin(), dp_curr.end(), kInf);
        int32_t* split_m = &split_table[m * H];
        for (size_t j = m - 1; j < H; ++j) {
            double best_cost = kInf;
            int32_t best_s = static_cast<int32_t>(m - 2);
            for (size_t s = m - 2; s < j; ++s) {
                const double cost = dp_prev[s] + range_cost(s + 1, j);
                if (cost < best_cost) {
                    best_cost = cost;
                    best_s = static_cast<int32_t>(s);
                }
            }
            dp_curr[j] = best_cost;
            split_m[j] = best_s;
        }
        std::swap(dp_prev, dp_curr);
    }

    std::vector<float> centroids(effective_k);
    int32_t j = static_cast<int32_t>(H - 1);
    for (size_t m = effective_k; m >= 1; --m) {
        const int32_t s = m > 1 ? split_table[m * H + static_cast<size_t>(j)] : -1;
        centroids[m - 1] = static_cast<float>(range_mean(static_cast<size_t>(s + 1), static_cast<size_t>(j)));
        j = s;
    }
    std::sort(centroids.begin(), centroids.end());
    return centroids;
}

}  // namespace

Quantize1DResult quantize_1d_columns(
    const std::vector<const float*>& columns,
    uint32_t num_rows,
    uint32_t k,
    double alpha) {
    if (k == 0 || k > 256) {
        throw std::runtime_error("quantize_1d_columns requires 1 <= k <= 256");
    }

    const size_t num_cols = columns.size();
    const size_t total_n = static_cast<size_t>(num_rows) * num_cols;

    Quantize1DResult out;
    out.centroids.assign(k, 0.0f);
    out.labels.resize(num_cols);
    for (size_t c = 0; c < num_cols; ++c) {
        out.labels[c].assign(num_rows, 0);
    }
    if (total_n == 0) {
        return out;
    }

    std::vector<float> finite;
    finite.reserve(total_n);
    bool has_neg_inf = false;
    bool has_pos_inf = false;

    for (size_t c = 0; c < num_cols; ++c) {
        const float* col = columns[c];
        for (uint32_t r = 0; r < num_rows; ++r) {
            const float v = col[r];
            if (std::isfinite(v)) {
                finite.push_back(v);
            } else if (std::isinf(v) && v < 0.0f) {
                has_neg_inf = true;
            } else if (std::isinf(v) && v > 0.0f) {
                has_pos_inf = true;
            }
        }
    }

    std::sort(finite.begin(), finite.end());

    constexpr float kInfMargin = 20.0f;
    const uint32_t lo_slots = has_neg_inf ? 1u : 0u;
    const uint32_t hi_slots = has_pos_inf ? 1u : 0u;
    const size_t num_finite = finite.size();
    const float neg_inf_centroid = (num_finite > 0 ? finite.front() : 0.0f) - kInfMargin;
    const float pos_inf_centroid = (num_finite > 0 ? finite.back() : 0.0f) + kInfMargin;

    if (lo_slots == 0 && hi_slots == 0 && num_finite > 0 &&
        static_cast<double>(finite.back()) - static_cast<double>(finite.front()) < 1e-20) {
        std::fill(out.centroids.begin(), out.centroids.end(), finite.front());
        return out;
    }

    const uint32_t k_finite = (k > lo_slots + hi_slots) ? (k - lo_slots - hi_slots) : 0u;
    std::vector<float> centroid_values;
    if (num_finite == 0 || k_finite == 0) {
        // Sentinels only
    } else if (static_cast<double>(finite.back()) - static_cast<double>(finite.front()) < 1e-20) {
        centroid_values.push_back(finite.front());
    } else {
        centroid_values = quantize_finite(finite.data(), num_finite, k_finite, alpha);
    }

    const size_t effective_k = centroid_values.size();
    for (size_t i = 0; i < effective_k; ++i) {
        out.centroids[lo_slots + i] = centroid_values[i];
    }
    const float pad_value = effective_k > 0
                                ? centroid_values.back()
                                : (has_neg_inf ? neg_inf_centroid : pos_inf_centroid);
    for (uint32_t i = lo_slots + static_cast<uint32_t>(effective_k); i < k - hi_slots; ++i) {
        out.centroids[i] = pad_value;
    }
    if (lo_slots > 0) {
        out.centroids[0] = neg_inf_centroid;
    }
    if (hi_slots > 0) {
        out.centroids[k - 1] = pos_inf_centroid;
    }

    // Binary search nearest centroid (midpoint tie goes right, matching splat-transform).
    const float* cb = out.centroids.data();
    for (size_t c = 0; c < num_cols; ++c) {
        const float* col = columns[c];
        uint8_t* dst = out.labels[c].data();
        for (uint32_t r = 0; r < num_rows; ++r) {
            const float v = col[r];
            uint32_t lo = 0;
            uint32_t hi = k - 1;
            while (lo < hi) {
                const uint32_t mid = (lo + hi) >> 1;
                const double midpoint = (static_cast<double>(cb[mid]) + static_cast<double>(cb[mid + 1])) * 0.5;
                if (static_cast<double>(v) < midpoint) {
                    hi = mid;
                } else {
                    lo = mid + 1;
                }
            }
            dst[r] = static_cast<uint8_t>(lo);
        }
    }

    return out;
}

}  // namespace sog
