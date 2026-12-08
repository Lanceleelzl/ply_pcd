# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded-memory Gaussian PLY clipping and LOD merging."""
from __future__ import annotations

import json
import math
import os
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable

from service.ply_coordinates import read_ply_coordinates


_TYPES = {"char": "b", "uchar": "B", "short": "h", "ushort": "H", "int": "i", "uint": "I",
          "float": "f", "double": "d", "int8": "b", "uint8": "B", "int16": "h", "uint16": "H",
          "int32": "i", "uint32": "I", "float32": "f", "float64": "d"}


@dataclass(frozen=True)
class PlyLayout:
    path: Path
    count: int
    stride: int
    data_start: int
    fields: tuple[tuple[str, str, int], ...]
    header: tuple[str, ...]
    epsg: str
    offset: tuple[float, float, float]

    def field(self, name: str) -> tuple[str, int]:
        for field_name, code, position in self.fields:
            if field_name == name:
                return code, position
        raise ValueError(f"PLY 缺少 {name} 属性：{self.path.name}")


def sh_degree_from_fields(fields: Iterable[tuple[str, str, int]] | Iterable[str]) -> int:
    rest_count = 0
    for item in fields:
        name = item[0] if isinstance(item, tuple) else item
        if isinstance(name, str) and name.startswith("f_rest_"):
            rest_count += 1
    if rest_count >= 45:
        return 3
    if rest_count >= 24:
        return 2
    if rest_count >= 9:
        return 1
    return 0


def read_layout(path: Path, require_geo: bool = False) -> PlyLayout:
    lines: list[str] = []
    with path.open("rb") as source:
        for _ in range(4096):
            raw = source.readline(8192)
            if not raw:
                raise ValueError("PLY 文件头不完整")
            line = raw.decode("ascii", "strict").rstrip("\r\n")
            lines.append(line)
            if line == "end_header":
                break
        else:
            raise ValueError("PLY 文件头过长")
        data_start = source.tell()
    if lines[:2] != ["ply", "format binary_little_endian 1.0"]:
        raise ValueError("合并目前需要二进制小端 Gaussian PLY")
    elements = [line.split() for line in lines if line.startswith("element ")]
    if len(elements) != 1 or elements[0][1] != "vertex":
        raise ValueError("PLY 仅支持单一 vertex 元素")
    count = int(elements[0][2])
    fields: list[tuple[str, str, int]] = []
    position = 0
    for line in lines:
        if not line.startswith("property "):
            continue
        parts = line.split()
        if len(parts) != 3 or parts[1] not in _TYPES:
            raise ValueError("PLY 含有不支持的属性")
        code = _TYPES[parts[1]]
        fields.append((parts[2], code, position))
        position += struct.calcsize("<" + code)
    if position == 0 or not all(any(field[0] == axis for field in fields) for axis in "xyz"):
        raise ValueError("PLY 缺少 XYZ 属性")
    required = ["opacity", *(f"f_dc_{axis}" for axis in range(3)),
                *(f"scale_{axis}" for axis in range(3)), *(f"rot_{axis}" for axis in range(4))]
    if any(not any(field[0] == name for field in fields) for name in required):
        raise ValueError("PLY 缺少 Gaussian 颜色、透明度、尺度或旋转属性")
    if path.stat().st_size != data_start + count * position:
        raise ValueError("PLY 数据长度与 vertex 数量不一致")
    location = read_ply_coordinates(path)
    if require_geo and (not location["epsg"] or any(value is None for value in location["offset"])):
        raise ValueError("PLY 必须包含 EPSG 和 offsetx／y／z")
    offset = tuple(float(value or 0) for value in location["offset"])
    return PlyLayout(path, count, position, data_start, tuple(fields), tuple(lines),
                     location["epsg"], offset)  # type: ignore[arg-type]


def _contains(polygon: list[list[float]], x: float, y: float) -> bool:
    inside = False
    previous = polygon[-1]
    for current in polygon:
        x1, y1 = previous
        x2, y2 = current
        cross = (x - x1) * (y2 - y1) - (y - y1) * (x2 - x1)
        if abs(cross) <= 1e-9 and min(x1, x2) - 1e-9 <= x <= max(x1, x2) + 1e-9 \
                and min(y1, y2) - 1e-9 <= y <= max(y1, y2) + 1e-9:
            return True
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
        previous = current
    return inside


def _cross(a: list[float], b: list[float], c: list[float]) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _proper_cross(a: list[float], b: list[float], c: list[float], d: list[float]) -> bool:
    return _cross(a, b, c) * _cross(a, b, d) < 0 and _cross(c, d, a) * _cross(c, d, b) < 0


def _strict_inside(polygon: list[list[float]], point: list[float]) -> bool:
    if any(abs(_cross(polygon[index - 1], polygon[index], point)) <= 1e-9 and
           min(polygon[index - 1][0], polygon[index][0]) <= point[0] <= max(polygon[index - 1][0], polygon[index][0]) and
           min(polygon[index - 1][1], polygon[index][1]) <= point[1] <= max(polygon[index - 1][1], polygon[index][1])
           for index in range(len(polygon))):
        return False
    return _contains(polygon, point[0], point[1])


def _polygons_overlap(first: list[list[float]], second: list[list[float]]) -> bool:
    if max(point[0] for point in first) <= min(point[0] for point in second) or \
            max(point[0] for point in second) <= min(point[0] for point in first) or \
            max(point[1] for point in first) <= min(point[1] for point in second) or \
            max(point[1] for point in second) <= min(point[1] for point in first):
        return False
    if {tuple(point) for point in first} == {tuple(point) for point in second}:
        return True
    if any(_strict_inside(second, point) for point in first) or any(
            _strict_inside(first, point) for point in second):
        return True
    return any(_proper_cross(first[i - 1], first[i], second[j - 1], second[j])
               for i in range(len(first)) for j in range(len(second)))


def validate_regions(regions: list[dict], model_count: int) -> None:
    for region in regions:
        polygon = region.get("polygon")
        if not isinstance(polygon, list) or len(polygon) < 3 or len(polygon) > 256:
            raise ValueError("每个裁剪范围至少需要三个顶点")
        if any(not isinstance(point, list) or len(point) != 2 or
               any(not isinstance(value, (int, float)) or not math.isfinite(value) for value in point)
               for point in polygon):
            raise ValueError("裁剪范围坐标无效")
        if region.get("kind") == "per_model":
            actions = region.get("actions")
            if not isinstance(actions, list) or len(actions) != model_count or \
                    any(type(action) is not str or action not in {"none", "remove_inside", "remove_outside"}
                        for action in actions):
                raise ValueError("裁剪范围的逐模型处理方式无效")
        elif region.get("kind") in {"clip", "select"}:
            models = region.get("models")
            if not isinstance(models, list) or not models or \
                    any(type(model) is not int or not 0 <= model < model_count for model in models) or \
                    len(set(models)) != len(models) or \
                    region.get("side") not in {"inside", "outside"}:
                raise ValueError("裁剪范围作用模型或保留方向无效")
        elif region.get("kind") not in {"keep", "remove"} or type(region.get("model")) is not int \
                or not 0 <= region["model"] < model_count:
            raise ValueError("裁剪范围目标模型无效")
        if abs(sum(_cross([0, 0], polygon[index - 1], polygon[index])
                   for index in range(len(polygon)))) <= 1e-9:
            raise ValueError("裁剪多边形面积为零")
        for first in range(len(polygon)):
            for second in range(first + 2, len(polygon)):
                if first == 0 and second == len(polygon) - 1:
                    continue
                if _proper_cross(polygon[first], polygon[(first + 1) % len(polygon)],
                                 polygon[second], polygon[(second + 1) % len(polygon)]):
                    raise ValueError("裁剪多边形不能自相交")
    keep_regions = [region for region in regions if region["kind"] == "keep"]
    for index, first in enumerate(keep_regions):
        for second in keep_regions[index + 1:]:
            if first["model"] != second["model"] and _polygons_overlap(first["polygon"], second["polygon"]):
                raise ValueError("重叠范围存在互相冲突的保留模型规则")


def _keep(x: float, y: float, model: int, regions: list[dict]) -> bool:
    for region in regions:
        if region["kind"] not in {"clip", "select", "per_model"}:
            continue
        if region["kind"] == "per_model" and region["actions"][model] == "none":
            continue
        inside = region["bounds"][0] <= x <= region["bounds"][1] and \
            region["bounds"][2] <= y <= region["bounds"][3] and _contains(region["polygon"], x, y)
        if region["kind"] == "per_model":
            action = region["actions"][model]
            if (action == "remove_inside" and inside) or (action == "remove_outside" and not inside):
                return False
        if region["kind"] == "clip" and model in region["models"] and \
                inside != (region["side"] == "inside"):
            return False
        if region["kind"] == "select" and inside == (region["side"] == "inside") and \
                model not in region["models"]:
            return False
    owners = {region["model"] for region in regions if region["kind"] == "keep"
              and region["bounds"][0] <= x <= region["bounds"][1]
              and region["bounds"][2] <= y <= region["bounds"][3]
              and _contains(region["polygon"], x, y)}
    if len(owners) > 1:
        raise ValueError("重叠范围存在互相冲突的保留模型规则")
    if any(region["kind"] == "remove" and region["model"] == model
           and region["bounds"][0] <= x <= region["bounds"][1]
           and region["bounds"][2] <= y <= region["bounds"][3]
           and _contains(region["polygon"], x, y) for region in regions):
        return False
    return not owners or model in owners


def _iter_records(layout: PlyLayout, source: BinaryIO) -> Iterable[memoryview]:
    source.seek(layout.data_start)
    remaining = layout.count
    while remaining:
        batch = min(8192, remaining)
        data = source.read(batch * layout.stride)
        if len(data) != batch * layout.stride:
            raise ValueError("PLY 数据读取中断")
        view = memoryview(data)
        for index in range(batch):
            yield view[index * layout.stride:(index + 1) * layout.stride]
        remaining -= batch


def rotate_point(rotation: tuple[float, float, float, float] | list[float],
                 point: list[float]) -> list[float]:
    w, x, y, z = rotation
    if x == y == z == 0:
        return point
    tx, ty, tz = (2 * (y * point[2] - z * point[1]),
                  2 * (z * point[0] - x * point[2]),
                  2 * (x * point[1] - y * point[0]))
    return [point[0] + w * tx + y * tz - z * ty,
            point[1] + w * ty + z * tx - x * tz,
            point[2] + w * tz + x * ty - y * tx]


def multiply_rotation(first: tuple[float, float, float, float],
                      second: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    a, b, c, d = first
    w, x, y, z = second
    return (a * w - b * x - c * y - d * z, a * x + b * w + c * z - d * y,
            a * y - b * z + c * w + d * x, a * z + b * y - c * x + d * w)


UNIT_METERS = {"m": 1.0, "cm": 0.01, "mm": 0.001}


def model_transform(model: dict, fallback_axes: tuple[int, int, int] = (1, 2, 3)
                    ) -> tuple[tuple[int, int, int], float]:
    axes = tuple(model.get("axes", fallback_axes))
    unit = model.get("unit", "m")
    scale = model.get("scale", 1.0)
    if axes not in ((1, 2, 3), (1, -3, 2)) or unit not in UNIT_METERS or \
            type(scale) not in (int, float) or not math.isfinite(scale) or scale <= 0:
        raise ValueError("模型单位、比例或上方向无效")
    return axes, UNIT_METERS[unit] * scale


def scene_vector(point: list[float] | tuple[float, ...], axes: tuple[int, int, int],
                 factor: float) -> list[float]:
    return [point[abs(axis) - 1] * (1 if axis > 0 else -1) * factor for axis in axes]


def file_vector(point: list[float], axes: tuple[int, int, int], factor: float) -> list[float]:
    result = [0.0, 0.0, 0.0]
    for scene_axis, file_axis in enumerate(axes):
        result[abs(file_axis) - 1] = point[scene_axis] * (1 if file_axis > 0 else -1) / factor
    return result


def axes_rotation(axes: tuple[int, int, int]) -> tuple[float, float, float, float]:
    return (1.0, 0.0, 0.0, 0.0) if axes == (1, 2, 3) else (
        math.sqrt(0.5), math.sqrt(0.5), 0.0, 0.0)


def conjugate(rotation: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    return (rotation[0], -rotation[1], -rotation[2], -rotation[3])


def registration_components(matrix: list[list[float]] | None) -> tuple[float, tuple[float, float, float, float], list[float]]:
    """Validate a scene-local similarity matrix and return scale, rotation, translation."""
    if matrix is None:
        return 1.0, (1.0, 0.0, 0.0, 0.0), [0.0, 0.0, 0.0]
    if (not isinstance(matrix, list) or len(matrix) != 4 or
            any(not isinstance(row, list) or len(row) != 4 or
                any(type(value) not in (int, float) or not math.isfinite(value) for value in row)
                for row in matrix) or matrix[3] != [0, 0, 0, 1]):
        raise ValueError("配准矩阵必须是有限的 4×4 仿射矩阵，末行为 0 0 0 1")
    columns = [[matrix[row][column] for row in range(3)] for column in range(3)]
    lengths = [math.sqrt(sum(value * value for value in column)) for column in columns]
    scale = sum(lengths) / 3
    if not 1e-6 <= scale <= 1e6 or any(abs(length - scale) > scale * 1e-5 for length in lengths):
        raise ValueError("配准矩阵仅支持正数等比缩放")
    rotation = [[matrix[row][column] / scale for column in range(3)] for row in range(3)]
    if any(abs(sum(rotation[row][left] * rotation[row][right] for row in range(3))) > 1e-5
           for left in range(3) for right in range(left + 1, 3)):
        raise ValueError("配准矩阵不能包含剪切")
    determinant = (rotation[0][0] * (rotation[1][1] * rotation[2][2] - rotation[1][2] * rotation[2][1])
                   - rotation[0][1] * (rotation[1][0] * rotation[2][2] - rotation[1][2] * rotation[2][0])
                   + rotation[0][2] * (rotation[1][0] * rotation[2][1] - rotation[1][1] * rotation[2][0]))
    if abs(determinant - 1) > 1e-5:
        raise ValueError("配准矩阵不能包含镜像或退化变换")
    trace = sum(rotation[index][index] for index in range(3))
    if trace > 0:
        root = math.sqrt(trace + 1) * 2
        quaternion = (root / 4, (rotation[2][1] - rotation[1][2]) / root,
                      (rotation[0][2] - rotation[2][0]) / root, (rotation[1][0] - rotation[0][1]) / root)
    else:
        index = max(range(3), key=lambda axis: rotation[axis][axis])
        next_axis, last_axis = (index + 1) % 3, (index + 2) % 3
        root = math.sqrt(1 + rotation[index][index] - rotation[next_axis][next_axis]
                         - rotation[last_axis][last_axis]) * 2
        values = [0.0, 0.0, 0.0]
        values[index] = root / 4
        values[next_axis] = (rotation[next_axis][index] + rotation[index][next_axis]) / root
        values[last_axis] = (rotation[last_axis][index] + rotation[index][last_axis]) / root
        quaternion = ((rotation[last_axis][next_axis] - rotation[next_axis][last_axis]) / root, *values)
    return scale, quaternion, [matrix[row][3] for row in range(3)]


def apply_registration(matrix: list[list[float]] | None, point: list[float]) -> list[float]:
    if matrix is None:
        return point
    return [sum(matrix[row][column] * point[column] for column in range(3)) + matrix[row][3]
            for row in range(3)]


_SH_REST_COUNTS = {0: 0, 1: 9, 2: 24, 3: 45}


def _cap_sh_degree(layout: PlyLayout, target_sh_degree: int) -> PlyLayout:
    """Return a derived PlyLayout aligned to `target_sh_degree` (0, 1, 2, or 3)."""
    if target_sh_degree not in _SH_REST_COUNTS:
        raise ValueError("SH 阶数上限仅支持 0、1、2 或 3")
    limit = _SH_REST_COUNTS[target_sh_degree]

    def keep_field(name: str) -> bool:
        if not name.startswith("f_rest_"):
            return True
        suffix = name[7:]
        return suffix.isdigit() and int(suffix) < limit

    existing_rest = {
        int(name[7:]) for name, _, _ in layout.fields
        if name.startswith("f_rest_") and name[7:].isdigit()
    }
    missing_rest = [idx for idx in range(limit) if idx not in existing_rest]

    new_fields: list[tuple[str, str, int]] = []
    pos = 0
    inserted = False
    for name, code, _ in layout.fields:
        if not keep_field(name):
            continue
        new_fields.append((name, code, pos))
        pos += struct.calcsize("<" + code)
        if not inserted and missing_rest and name == "f_dc_2":
            for idx in missing_rest:
                new_fields.append((f"f_rest_{idx}", "f", pos))
                pos += 4
            inserted = True
    if not inserted and missing_rest:
        for idx in missing_rest:
            new_fields.append((f"f_rest_{idx}", "f", pos))
            pos += 4

    new_header: list[str] = []
    header_inserted = False
    for line in layout.header:
        if line.startswith("property "):
            parts = line.split()
            if len(parts) == 3 and not keep_field(parts[2]):
                continue
            new_header.append(line)
            if not header_inserted and missing_rest and len(parts) == 3 and parts[2] == "f_dc_2":
                for idx in missing_rest:
                    new_header.append(f"property float f_rest_{idx}")
                header_inserted = True
            continue
        if line == "end_header" and not header_inserted and missing_rest:
            for idx in missing_rest:
                new_header.append(f"property float f_rest_{idx}")
            header_inserted = True
        new_header.append(line)
    return PlyLayout(
        layout.path,
        layout.count,
        pos,
        layout.data_start,
        tuple(new_fields),
        tuple(new_header),
        layout.epsg,
        layout.offset,
    )


def _select_output_layout(layouts: list[PlyLayout], target_model: int) -> PlyLayout:
    """Choose the richest Gaussian PLY schema (highest SH order, then most fields, preferring target_model)."""
    def rank(item: tuple[int, PlyLayout]) -> tuple[int, int, int]:
        index, layout = item
        sh_rest = sum(1 for name, _, _ in layout.fields if name.startswith("f_rest_"))
        return (sh_rest, len(layout.fields), 1 if index == target_model else 0)

    return max(enumerate(layouts), key=rank)[1]


def _compile_record_plan(
    source: PlyLayout,
    target: PlyLayout,
) -> tuple[bool, list[tuple[int, int, int]], list[tuple[str, int, str, int]]]:
    """Precompute contiguous byte copy spans and type-cast fields from source layout to target layout."""
    if source.fields == target.fields:
        return True, [], []
    src_map = {name: (code, pos) for name, code, pos in source.fields}
    copy_spans: list[tuple[int, int, int]] = []
    cast_fields: list[tuple[str, int, str, int]] = []
    for name, dst_code, dst_pos in target.fields:
        src_entry = src_map.get(name)
        if src_entry is None:
            continue
        src_code, src_pos = src_entry
        if src_code == dst_code:
            size = struct.calcsize("<" + dst_code)
            if copy_spans:
                prev_dst, prev_src, prev_len = copy_spans[-1]
                if prev_dst + prev_len == dst_pos and prev_src + prev_len == src_pos:
                    copy_spans[-1] = (prev_dst, prev_src, prev_len + size)
                    continue
            copy_spans.append((dst_pos, src_pos, size))
        else:
            cast_fields.append((dst_code, dst_pos, src_code, src_pos))
    return False, copy_spans, cast_fields


def find_merge_worker() -> Path | None:
    """Locate the native C++ gaussian_merge_worker binary if built/bundled."""
    configured = os.getenv("GAUSSIAN_MERGE_WORKER_PATH", "").strip()
    if configured:
        candidate = Path(configured)
        if candidate.is_file():
            return candidate
    repo_root = Path(__file__).resolve().parents[1]
    exe = "gaussian_merge_worker.exe" if os.name == "nt" else "gaussian_merge_worker"
    candidates = [
        repo_root / "runtime-bin" / ("win32-x64" if os.name == "nt" else sys.platform) / exe,
        repo_root / "build" / "windows-release" / "Release" / exe,
        repo_root / "build" / "windows-debug" / "Debug" / exe,
        repo_root / "build" / exe,
        Path("/usr/local/bin") / exe,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _build_header_template(output_layout: PlyLayout, geo: dict) -> list[str]:
    header: list[str] = []
    for line in output_layout.header:
        if line.startswith("element vertex "):
            line = "element vertex {COUNT}"
        elif line.lower().startswith("comment offset") or line.lower().startswith("comment epsg "):
            continue
        header.append(line)
        if line == "format binary_little_endian 1.0":
            if geo.get("offset") is not None:
                header.append(f"comment epsg {geo['epsg']}")
                for axis, value in zip("xyz", geo["offset"]):
                    header.append(f"comment offset{axis} {value:.17g}")
    return header


def _run_cpp_merge(
    worker: Path,
    layouts: list[PlyLayout],
    destination: Path,
    regions: list[dict],
    transforms: list[tuple[tuple[int, int, int], float]],
    shifts: list[list[float]],
    rotations: list[tuple[float, float, float, float]],
    registration: list[tuple[float, tuple[float, float, float, float], list[float]]],
    registration_matrices: list[list[list[float]] | None],
    file_rotations: list[tuple[float, float, float, float]],
    target_axes: tuple[int, int, int],
    target_factor: float,
    output_layout: PlyLayout,
    record_plans: list[tuple[bool, list[tuple[int, int, int]], list[tuple[str, int, str, int]]]],
    xyz: list[list[tuple[str, int]]],
    sizes: list[list[tuple[str, int]]],
    orientation: list[list[tuple[str, int]]],
    out_xyz: list[tuple[str, int]],
    out_sizes: list[tuple[str, int]],
    out_orientation: list[tuple[str, int]],
    geo: dict,
    progress=None,
) -> dict:
    def fmt(value: float) -> str:
        return f"{float(value):.17g}"

    lines: list[str] = [
        f"OUTPUT\t{destination}",
        f"OUT_STRIDE\t{output_layout.stride}",
        "OUT_XYZ\t" + "\t".join(f"{code}\t{pos}" for code, pos in out_xyz),
        "OUT_SCALE\t" + "\t".join(f"{code}\t{pos}" for code, pos in out_sizes),
        "OUT_ROT\t" + "\t".join(f"{code}\t{pos}" for code, pos in out_orientation),
        f"TARGET_TRANSFORM\t{target_axes[0]}\t{target_axes[1]}\t{target_axes[2]}\t{fmt(target_factor)}",
    ]
    env_threads = os.getenv("GAUSSIAN_MERGE_THREADS", "").strip()
    if env_threads.isdigit() and int(env_threads) > 0:
        lines.append(f"THREADS\t{int(env_threads)}")

    for header_line in _build_header_template(output_layout, geo):
        lines.append(f"HEADER_LINE\t{header_line}")

    for index, layout in enumerate(layouts):
        model_axes, factor = transforms[index]
        size_adjustment = math.log(factor * registration[index][0] / target_factor)
        lines.append(f"MODEL\t{layout.path}\t{layout.count}\t{layout.stride}\t{layout.data_start}")
        lines.append("MODEL_XYZ\t" + "\t".join(f"{code}\t{pos}" for code, pos in xyz[index]))
        lines.append("MODEL_SCALE\t" + "\t".join(f"{code}\t{pos}" for code, pos in sizes[index]))
        lines.append("MODEL_ROT\t" + "\t".join(f"{code}\t{pos}" for code, pos in orientation[index]))
        lines.append(
            "MODEL_TRANSFORM\t"
            + "\t".join([
                str(model_axes[0]), str(model_axes[1]), str(model_axes[2]),
                fmt(factor),
                *(fmt(v) for v in shifts[index]),
                *(fmt(v) for v in rotations[index]),
                fmt(size_adjustment),
                *(fmt(v) for v in file_rotations[index]),
            ])
        )
        reg_matrix = registration_matrices[index]
        if reg_matrix is not None:
            flat = [fmt(reg_matrix[r][c]) for r in range(3) for c in range(4)]
            lines.append("MODEL_REG\t" + "\t".join(flat))
        direct_copy, copy_spans, cast_fields = record_plans[index]
        lines.append(f"MODEL_DIRECT_COPY\t{1 if direct_copy else 0}")
        for dst_pos, src_pos, span_len in copy_spans:
            lines.append(f"MODEL_COPY_SPAN\t{dst_pos}\t{src_pos}\t{span_len}")
        for dst_code, dst_pos, src_code, src_pos in cast_fields:
            lines.append(f"MODEL_CAST_FIELD\t{dst_code}\t{dst_pos}\t{src_code}\t{src_pos}")

    for region in regions:
        kind = region["kind"]
        if kind == "per_model":
            lines.append("REGION\tper_model\t" + "\t".join(region["actions"]))
        elif kind in {"clip", "select"}:
            lines.append(f"REGION\t{kind}\t{region['side']}\t" + "\t".join(str(m) for m in region["models"]))
        else:
            lines.append(f"REGION\t{kind}\t{region['model']}")
        poly_coords = [fmt(coord) for point in region["polygon"] for coord in point]
        lines.append("REGION_POLY\t" + "\t".join(poly_coords))

    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".mergejob", delete=False) as handle:
        handle.write("\n".join(lines) + "\n")
        job_file = Path(handle.name)

    proc: subprocess.Popen[str] | None = None
    try:
        with subprocess.Popen(
            [str(worker), str(job_file)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        ) as proc:
            done_payload: dict | None = None
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                text_line = raw_line.strip()
                if not text_line:
                    continue
                try:
                    event = json.loads(text_line)
                except ValueError:
                    continue
                event_type = event.get("type")
                if event_type == "progress":
                    if progress:
                        progress(int(event["processed"]), int(event["total"]))
                elif event_type == "done":
                    done_payload = event
            stderr_text = proc.stderr.read().strip() if proc.stderr is not None else ""
            returncode = proc.wait()
        if returncode != 0:
            for prefix in ("CONFLICT:", "EMPTY:", "ERROR:"):
                if prefix in stderr_text:
                    raise ValueError(stderr_text.split(prefix, 1)[1].strip())
            raise RuntimeError(stderr_text or f"C++ 合并进程异常退出（code={returncode}）")
        if done_payload is None:
            raise RuntimeError("C++ 合并进程未返回结果摘要")
        return {
            "count": int(done_payload["count"]),
            "by_model": [int(v) for v in done_payload["by_model"]],
            "bounds": done_payload["bounds"],
            "epsg": geo["epsg"] or None,
            "offset": geo["offset"],
        }
    except BaseException:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        destination.unlink(missing_ok=True)
        raise
    finally:
        job_file.unlink(missing_ok=True)


def merge_level(inputs: list[Path], destination: Path, regions: list[dict],
                correction: list[tuple[float, float, float]] | None = None,
                axes: tuple[int, int, int] = (1, 2, 3), target_model: int = 0,
                coordinates: list[dict] | None = None, output_geography: dict | None = None,
                progress=None, rotations: list[tuple[float, float, float, float]] | None = None,
                registration_matrices: list[list[list[float]] | None] | None = None,
                engine: str | None = None,
                max_sh_degree: int | None = None) -> dict:
    """Two sequential passes avoid holding an output layer or temporary copy in memory."""
    layouts = [read_layout(path) for path in inputs]
    if not layouts:
        raise ValueError("至少需要一份 PLY")
    if not isinstance(target_model, int) or not 0 <= target_model < len(layouts):
        raise ValueError("目标模型无效")
    if coordinates is None:
        coordinates = []
        for layout in layouts:
            raw = read_ply_coordinates(layout.path)
            coordinates.append({"epsg": layout.epsg,
                                "offset": layout.offset if layout.epsg and all(
                                    value is not None for value in raw["offset"]) else None})
    if len(coordinates) != len(layouts):
        raise ValueError("模型坐标数量不匹配")
    known_epsg = {item["epsg"] for item in coordinates if item.get("offset") is not None}
    if len(known_epsg) > 1:
        raise ValueError("已确认模型的 EPSG 不一致")
    output_layout = _select_output_layout(layouts, target_model)
    input_sh_degrees = [sh_degree_from_fields(layout.fields) for layout in layouts]
    if max_sh_degree is not None:
        output_layout = _cap_sh_degree(output_layout, max_sh_degree)
    elif len(set(input_sh_degrees)) > 1:
        output_layout = _cap_sh_degree(output_layout, min(input_sh_degrees))
    record_plans = [_compile_record_plan(layout, output_layout) for layout in layouts]
    out_xyz = [output_layout.field(axis) for axis in "xyz"]
    out_sizes = [output_layout.field(f"scale_{axis}") for axis in range(3)]
    out_orientation = [output_layout.field(f"rot_{axis}") for axis in range(4)]
    out_stride = output_layout.stride
    validate_regions(regions, len(layouts))
    regions = [dict(region, bounds=(min(point[0] for point in region["polygon"]),
                                    max(point[0] for point in region["polygon"]),
                                    min(point[1] for point in region["polygon"]),
                                    max(point[1] for point in region["polygon"]))) for region in regions]
    if sorted(abs(axis) for axis in axes) != [1, 2, 3]:
        raise ValueError("东北上轴向必须分别对应不同文件轴")
    corrections = correction or [(0.0, 0.0, 0.0)] * len(layouts)
    if len(corrections) != len(layouts) or any(len(item) != 3 or not all(math.isfinite(v) for v in item)
                                                  for item in corrections):
        raise ValueError("模型校正平移无效")
    rotations = rotations or [(1.0, 0.0, 0.0, 0.0)] * len(layouts)
    if len(rotations) != len(layouts) or any(len(item) != 4 or not all(math.isfinite(v) for v in item)
                                                or abs(sum(v * v for v in item) - 1) > 1e-4
                                                for item in rotations):
        raise ValueError("模型校正旋转无效")
    if registration_matrices is None:
        registration_matrices = [None] * len(layouts)
    if len(registration_matrices) != len(layouts) or registration_matrices[target_model] is not None:
        raise ValueError("配准矩阵只能作用于待合入模型")
    if any(matrix is not None and coordinates[index].get("offset") is not None
           for index, matrix in enumerate(registration_matrices)):
        raise ValueError("已有坐标的模型无需输入配准矩阵")
    transforms = [model_transform(item, axes) for item in coordinates]
    registration = [registration_components(matrix) for matrix in registration_matrices]
    target_axes, target_factor = transforms[target_model]
    target_inverse = conjugate(axes_rotation(target_axes))
    file_rotations = [multiply_rotation(target_inverse, multiply_rotation(
        rotation, multiply_rotation(registration[index][1], axes_rotation(model_axes))))
        for index, (rotation, (model_axes, _)) in enumerate(zip(rotations, transforms))]
    orientation = [[layout.field(f"rot_{axis}") for axis in range(4)] for layout in layouts]
    shifts = []
    for index, (model_axes, factor) in enumerate(transforms):
        shift = scene_vector(corrections[index], model_axes, factor)
        source_geo, target_geo = coordinates[index], coordinates[target_model]
        if registration_matrices[index] is None and source_geo.get("offset") is not None and target_geo.get("offset") is not None:
            shift = [value + source_geo["offset"][axis] - target_geo["offset"][axis]
                     for axis, value in enumerate(shift)]
        shifts.append(shift)
    xyz = [[layout.field(axis) for axis in "xyz"] for layout in layouts]
    sizes = [[layout.field(f"scale_{axis}") for axis in range(3)] for layout in layouts]
    selected_engine = (engine or os.getenv("GAUSSIAN_MERGE_ENGINE", "auto")).strip().lower()
    if selected_engine in {"auto", "cpp"}:
        worker = find_merge_worker()
        if worker is not None:
            geo = output_geography or coordinates[target_model]
            return _run_cpp_merge(
                worker, layouts, destination, regions, transforms, shifts, rotations,
                registration, registration_matrices, file_rotations, target_axes, target_factor,
                output_layout, record_plans, xyz, sizes, orientation, out_xyz, out_sizes,
                out_orientation, geo, progress=progress,
            )
        if selected_engine == "cpp":
            raise RuntimeError("未找到 C++ 合并工具 gaussian_merge_worker")
    counts = [0] * len(layouts)
    bounds_min = [math.inf] * 3
    bounds_max = [-math.inf] * 3
    processed = 0
    total_records = 2 * sum(layout.count for layout in layouts)
    for writing in (False, True):
        if writing and sum(counts) == 0:
            raise ValueError("裁剪后没有保留任何高斯，请调整多边形范围")
        output = destination.open("wb") if writing else None
        try:
            if output:
                header = []
                for line in output_layout.header:
                    if line.startswith("element vertex "):
                        line = f"element vertex {sum(counts)}"
                    elif line.lower().startswith("comment offset") or line.lower().startswith("comment epsg "):
                        continue
                    header.append(line)
                    if line == "format binary_little_endian 1.0":
                        geo = output_geography or coordinates[target_model]
                        if geo.get("offset") is not None:
                            header.append(f"comment epsg {geo['epsg']}")
                            for axis, value in zip("xyz", geo["offset"]):
                                header.append(f"comment offset{axis} {value:.17g}")
                output.write(("\n".join(header) + "\n").encode("ascii"))
            for model, layout in enumerate(layouts):
                direct_copy, copy_spans, cast_fields = record_plans[model]
                with layout.path.open("rb") as source:
                    for record in _iter_records(layout, source):
                        processed += 1
                        if progress and processed % 100000 == 0:
                            progress(processed, total_records)
                        source_point = [struct.unpack_from("<" + code, record, position)[0]
                                        for code, position in xyz[model]]
                        model_axes, factor = transforms[model]
                        scene_point = rotate_point(rotations[model], apply_registration(
                            registration_matrices[model], scene_vector(source_point, model_axes, factor)))
                        scene_point = [value + shifts[model][axis] for axis, value in enumerate(scene_point)]
                        point = file_vector(scene_point, target_axes, target_factor)
                        if not all(math.isfinite(value) for value in point):
                            continue
                        if not _keep(scene_point[0], scene_point[1], model, regions):
                            continue
                        if output:
                            if direct_copy:
                                data = bytearray(record)
                            else:
                                data = bytearray(out_stride)
                                for dst_pos, src_pos, span_len in copy_spans:
                                    data[dst_pos:dst_pos + span_len] = record[src_pos:src_pos + span_len]
                                for dst_code, dst_pos, src_code, src_pos in cast_fields:
                                    value = struct.unpack_from("<" + src_code, record, src_pos)[0]
                                    struct.pack_into("<" + dst_code, data, dst_pos, value)
                            for axis, (code, position) in enumerate(out_xyz):
                                struct.pack_into("<" + code, data, position, point[axis])
                            size_adjustment = math.log(factor * registration[model][0] / target_factor)
                            if size_adjustment:
                                for (src_code, src_pos), (dst_code, dst_pos) in zip(sizes[model], out_sizes):
                                    original_size = struct.unpack_from("<" + src_code, record, src_pos)[0]
                                    struct.pack_into("<" + dst_code, data, dst_pos, original_size + size_adjustment)
                            if file_rotations[model][1:] != (0.0, 0.0, 0.0):
                                original = tuple(struct.unpack_from("<" + code, record, position)[0]
                                                 for code, position in orientation[model])
                                rotated = multiply_rotation(file_rotations[model], original)
                                for value, (code, position) in zip(rotated, out_orientation):
                                    struct.pack_into("<" + code, data, position, value)
                            output.write(data)
                        else:
                            counts[model] += 1
                            for axis in range(3):
                                bounds_min[axis] = min(bounds_min[axis], point[axis])
                                bounds_max[axis] = max(bounds_max[axis], point[axis])
        finally:
            if output:
                output.close()
    if progress:
        progress(total_records, total_records)
    return {"count": sum(counts), "by_model": counts, "bounds": {"min": bounds_min, "max": bounds_max},
            "epsg": (output_geography or coordinates[target_model])["epsg"] or None,
            "offset": (output_geography or coordinates[target_model])["offset"]}
