# SPDX-License-Identifier: GPL-3.0-or-later
"""Document 57 (设备监控〔2024〕57号) GIM semantic grouping, Multi-OBB extraction, and Gaussian labeling."""
from __future__ import annotations

import hashlib
import json
import math
import re
import struct
import threading
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from service.gaussian_editor_rules import contains as box_contains
from service.gaussian_merge import read_layout
from service.transform_math import transform_matrix


class SemanticTaskCancelled(RuntimeError):
    """Raised cooperatively when an async semantic task is cancelled."""

ALGORITHM_VERSION = "gim-semantic-v1"
LABEL_UNKNOWN = 0
LABEL_AMBIGUOUS = 65535

# Priority tiers (higher wins only within ambiguity margin; never overrides max_dist_m).
PRIORITY_COMPONENT = 40
PRIORITY_PRIMARY_DEVICE = 30
PRIORITY_SECONDARY_DEVICE = 25
PRIORITY_BUS_OR_WIRE = 10
PRIORITY_STRUCTURE = 5

# Non-semantic CAD sub-parts that should stay merged into their parent body.
IGNORED_SUBPART_KEYWORDS = (
    "底座", "瓷套下颈", "瓷套上颈", "瓷套底部", "底座下颈", "底座上平面",
    "底座底部", "接地端子", "土建接口", "铭牌", "组件", "元件", "爬梯",
)

# Document 57 Appendix A device_type catalog & default geometric tolerances.
DEVICE_TYPE_CATALOG: dict[str, dict[str, Any]] = {
    "1": {"name": "油浸式变压器(电抗器)", "padding_m": 0.12, "max_dist_m": 0.35, "priority": PRIORITY_PRIMARY_DEVICE,
          "virtual_points": ["油位表读数", "绕组/上层油温表读数", "套管末屏外观/测温", "引线接头测温", "地面油污观测区", "运行声音(声纹)"]},
    "2": {"name": "断路器", "padding_m": 0.10, "max_dist_m": 0.25, "priority": PRIORITY_PRIMARY_DEVICE,
          "virtual_points": ["分合闸位置指示", "动作计数器读数", "SF6压力表读数", "储能指示", "引线接头外观/测温", "接地引下线"]},
    "3": {"name": "组合电器", "padding_m": 0.10, "max_dist_m": 0.25, "priority": PRIORITY_PRIMARY_DEVICE,
          "virtual_points": ["SF6密度继电器(压力表)读数", "分合闸位置指示", "动作计数器读数", "储能指示", "汇控柜面板指示"]},
    "4": {"name": "隔离开关", "padding_m": 0.12, "max_dist_m": 0.30, "priority": PRIORITY_PRIMARY_DEVICE,
          "virtual_points": ["触头及导电臂测温", "操动机构位置指示", "机械闭锁外观", "接地引下线"]},
    "5": {"name": "开关柜", "padding_m": 0.08, "max_dist_m": 0.20, "priority": PRIORITY_PRIMARY_DEVICE,
          "virtual_points": ["SF6压力表读数", "机械位置指示", "储能指示", "动作计数器读数", "柜门带电显示"]},
    "6": {"name": "电流互感器", "padding_m": 0.10, "max_dist_m": 0.25, "priority": PRIORITY_PRIMARY_DEVICE,
          "virtual_points": ["油位表读数", "SF6密度继电器读数", "引线接头外观/测温", "接地引下线", "地面油污观测区"]},
    "7": {"name": "电压互感器", "padding_m": 0.10, "max_dist_m": 0.25, "priority": PRIORITY_PRIMARY_DEVICE,
          "virtual_points": ["油位表读数", "引线接头外观/测温", "二次接线盒", "地面油污观测区"]},
    "8": {"name": "避雷器", "padding_m": 0.08, "max_dist_m": 0.22, "priority": PRIORITY_PRIMARY_DEVICE,
          "virtual_points": ["泄漏电流表读数", "放电计数器读数", "接地引下线"]},
    "9": {"name": "并联电容器组", "padding_m": 0.10, "max_dist_m": 0.25, "priority": PRIORITY_PRIMARY_DEVICE,
          "virtual_points": ["油位表计读数", "避雷器泄漏电流表/计数器", "地面油污观测区"]},
    "10": {"name": "干式电抗器", "padding_m": 0.10, "max_dist_m": 0.28, "priority": PRIORITY_PRIMARY_DEVICE,
           "virtual_points": ["接地引下线", "引线接头测温"]},
    "12": {"name": "母线及绝缘子", "padding_m": 0.08, "max_dist_m": 0.20, "priority": PRIORITY_BUS_OR_WIRE,
           "virtual_points": ["金具外观/测温", "线夹及接头外观/测温"]},
    "13": {"name": "穿墙套管", "padding_m": 0.08, "max_dist_m": 0.22, "priority": PRIORITY_PRIMARY_DEVICE,
           "virtual_points": ["套管油位计读数", "套管接头外观/测温", "地面油污观测区"]},
    "14": {"name": "电力电缆及消弧线圈", "padding_m": 0.08, "max_dist_m": 0.22, "priority": PRIORITY_PRIMARY_DEVICE,
           "virtual_points": ["电缆终端油位计读数", "终端接头测温", "接地引线外观", "地面油污观测区"]},
    "20": {"name": "端子箱及检修电源箱", "padding_m": 0.08, "max_dist_m": 0.20, "priority": PRIORITY_SECONDARY_DEVICE,
           "virtual_points": ["柜门指示灯", "温湿度表读数", "空开/压板状态"]},
    "21": {"name": "站用变压器", "padding_m": 0.10, "max_dist_m": 0.25, "priority": PRIORITY_PRIMARY_DEVICE,
           "virtual_points": ["油位表计读数", "油温表读数", "吸湿器外观", "分接开关档位读数", "地面油污观测区"]},
    "22": {"name": "站用交流电源系统", "padding_m": 0.08, "max_dist_m": 0.20, "priority": PRIORITY_SECONDARY_DEVICE,
           "virtual_points": ["屏柜面板指示", "表计读数"]},
    "23": {"name": "站用直流电源系统", "padding_m": 0.08, "max_dist_m": 0.20, "priority": PRIORITY_SECONDARY_DEVICE,
           "virtual_points": ["蓄电池外观", "屏柜面板指示", "表计读数"]},
    "24": {"name": "设备构架", "padding_m": 0.10, "max_dist_m": 0.25, "priority": PRIORITY_STRUCTURE,
           "virtual_points": []},
    "26": {"name": "土建设施", "padding_m": 0.12, "max_dist_m": 0.35, "priority": PRIORITY_STRUCTURE,
           "virtual_points": ["环境温湿度表读数", "集水井水位线", "墙面/地面渗漏开裂观测区"]},
    "29": {"name": "二次屏柜", "padding_m": 0.08, "max_dist_m": 0.20, "priority": PRIORITY_SECONDARY_DEVICE,
           "virtual_points": ["面板指示灯", "压板/空开状态", "表计读数"]},
}

DEV_TYPE_TO_DOC57: dict[str, str] = {
    "OilImmersedTransformer": "1",
    "CircuitBreaker": "2",
    "GIS": "3",
    "ACIsolatingSwitch": "4",
    "ElectromagneticTa": "6",
    "ElectromagneticTv": "7",
    "LightningArrester": "8",
    "CollectiveCapacitor": "9",
    "DryTypeReactor": "10",
    "TubularBus": "12",
    "RectangularBus": "12",
    "FlexibleCircuitConductor": "12",
    "ACPillarInsulator": "12",
    "InsulatorsSring": "12",
    "ACWallBushing": "13",
    "CableTermination": "14",
    "SecondaryCabinet": "20",
    "GroupBattery": "23",
}

# Three-phase outdoor devices that GIM often splits into 3 sibling F4System nodes.
MERGEABLE_THREE_PHASE_TYPES = {"2", "4", "6", "7", "8", "10", "13"}
DECOMPOSABLE_DEVICE_TYPES = {"1", "3", "9", "21"}


# ---------------------------------------------------------------------------
# Column-major 4x4 matrix math matching PlayCanvas Mat4 in web/src/views/gim
# ---------------------------------------------------------------------------

def mat4_identity() -> list[float]:
    return [
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        0.0, 0.0, 0.0, 1.0,
    ]


def mat4_parse(raw: str | None) -> list[float]:
    if not raw:
        return mat4_identity()
    parts = [float(item) for item in raw.split(",")]
    if len(parts) != 16 or not all(math.isfinite(val) for val in parts):
        raise ValueError(f"构件变换矩阵无效: {raw[:60]}")
    return parts


def mat4_mul(a: list[float], b: list[float]) -> list[float]:
    """Column-major 4x4 matrix multiply matching PlayCanvas Mat4.mul2(a, b)."""
    out = [0.0] * 16
    for col in range(4):
        b0, b1, b2, b3 = b[col * 4], b[col * 4 + 1], b[col * 4 + 2], b[col * 4 + 3]
        for row in range(4):
            out[col * 4 + row] = (
                a[row] * b0
                + a[4 + row] * b1
                + a[8 + row] * b2
                + a[12 + row] * b3
            )
    return out


def mat4_transform_point(m: list[float], pt: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z = pt
    return (
        m[0] * x + m[4] * y + m[8] * z + m[12],
        m[1] * x + m[5] * y + m[9] * z + m[13],
        m[2] * x + m[6] * y + m[10] * z + m[14],
    )


def row_major_to_col_major(rm: list[list[float]]) -> list[float]:
    out = [0.0] * 16
    for col in range(4):
        for row in range(4):
            out[col * 4 + row] = float(rm[row][col])
    return out


def build_layer_to_common_matrix(
    layer_transform: dict[str, Any] | None = None,
    gim_scale: float = 0.001,
    gim_azimuth_deg: float = 0.0,
    origin_offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
    explicit_matrix_row_major: list[list[float]] | None = None,
) -> list[float]:
    """Build unified GIM(mm) -> common Gaussian(m) column-major 4x4 matrix."""
    # Step 1: GIM mm -> meters
    scale_m = [
        gim_scale, 0.0, 0.0, 0.0,
        0.0, gim_scale, 0.0, 0.0,
        0.0, 0.0, gim_scale, 0.0,
        0.0, 0.0, 0.0, 1.0,
    ]
    if explicit_matrix_row_major is not None:
        if len(explicit_matrix_row_major) != 4 or any(len(r) != 4 for r in explicit_matrix_row_major):
            raise ValueError("explicit_matrix_row_major 必须为 4x4 矩阵")
        return mat4_mul(row_major_to_col_major(explicit_matrix_row_major), scale_m)
    # Step 2: optional BLHA / station azimuth rotation around Z
    if abs(gim_azimuth_deg) > 1e-12:
        rad = math.radians(gim_azimuth_deg)
        c, s = math.cos(rad), math.sin(rad)
        az = [
            c, s, 0.0, 0.0,
            -s, c, 0.0, 0.0,
            0.0, 0.0, 1.0, 0.0,
            0.0, 0.0, 0.0, 1.0,
        ]
        m = mat4_mul(az, scale_m)
    else:
        m = scale_m
    # Step 3: registration layer transform (translation, rotation_degrees, scale)
    if layer_transform:
        lt = {
            "translation": layer_transform.get("translation", [0.0, 0.0, 0.0]),
            "rotation_degrees": layer_transform.get("rotation_degrees", [0.0, 0.0, 0.0]),
            "scale": layer_transform.get("scale", [1.0, 1.0, 1.0]),
        }
        m = mat4_mul(row_major_to_col_major(transform_matrix(lt)), m)
    # Step 4: origin offset between GIM origin and common Gaussian origin
    ox, oy, oz = origin_offset
    if ox or oy or oz:
        shift = mat4_identity()
        shift[12], shift[13], shift[14] = float(ox), float(oy), float(oz)
        m = mat4_mul(shift, m)
    return m


# ---------------------------------------------------------------------------
# GIM .mod XML and binary .stl vertex extraction (mirrors gim-geometry.ts)
# ---------------------------------------------------------------------------

def _safe_float(raw: str | None, default: float = 0.0) -> float:
    if not raw:
        return default
    try:
        val = float(raw)
        return val if math.isfinite(val) else default
    except ValueError:
        return default


def extract_geometry_vertices(raw: bytes, is_stl: bool) -> list[tuple[float, float, float]]:
    """Extract local-space (mm) surface vertices from GIM .mod XML or binary .stl."""
    vertices: list[tuple[float, float, float]] = []
    if is_stl:
        if len(raw) < 84:
            return vertices
        tri_count = struct.unpack_from("<I", raw, 80)[0]
        if 84 + 50 * tri_count != len(raw):
            return vertices
        for offset in range(84, len(raw), 50):
            for v_idx in range(3):
                k = offset + 12 + v_idx * 12
                vertices.append(struct.unpack_from("<3f", raw, k))
        return vertices

    try:
        root = ET.fromstring(raw.decode("utf-8-sig", errors="replace"))
    except ET.ParseError:
        return vertices

    def add_circle(m: list[float], radius: float, z: float, segs: int = 12) -> None:
        if radius <= 0:
            vertices.append(mat4_transform_point(m, (0.0, 0.0, z)))
            return
        for i in range(segs):
            ang = i * (2.0 * math.pi / segs)
            vertices.append(mat4_transform_point(m, (radius * math.cos(ang), radius * math.sin(ang), z)))

    for entity in root.iter("Entity"):
        if entity.attrib.get("Visible") == "false":
            continue
        shape = next(iter(entity), None)
        if shape is None:
            continue
        tm_node = entity.find("TransformMatrix")
        m = mat4_parse(tm_node.attrib.get("Value") if tm_node is not None else None)
        tag = shape.tag
        attr = shape.attrib
        h = _safe_float(attr.get("H"))
        r = _safe_float(attr.get("R"))

        if tag in {"Cuboid", "OffsetRectangularTable"}:
            bl = _safe_float(attr.get("L")) or _safe_float(attr.get("LL"))
            bw = _safe_float(attr.get("W")) or _safe_float(attr.get("LW"))
            tl = _safe_float(attr.get("L")) or _safe_float(attr.get("TL"))
            tw = _safe_float(attr.get("W")) or _safe_float(attr.get("TW"))
            xoff = _safe_float(attr.get("XOFF"))
            yoff = _safe_float(attr.get("YOFF"))
            for sx, sy in ((-0.5, -0.5), (0.5, -0.5), (0.5, 0.5), (-0.5, 0.5)):
                vertices.append(mat4_transform_point(m, (sx * bl, sy * bw, 0.0)))
                vertices.append(mat4_transform_point(m, (xoff + sx * tl, yoff + sy * tw, h)))
        elif tag in {"Cylinder", "TruncatedCone"}:
            br = r or _safe_float(attr.get("BR"))
            tr = r or _safe_float(attr.get("TR"))
            add_circle(m, br, 0.0)
            add_circle(m, (br + tr) * 0.5, h * 0.5)
            add_circle(m, tr, h)
        elif tag == "CircularGasket":
            ir, outer_r = _safe_float(attr.get("IR")), _safe_float(attr.get("OR"))
            for z_val in (0.0, h):
                add_circle(m, ir, z_val, 8)
                add_circle(m, outer_r, z_val, 12)
        elif tag == "Sphere":
            for i in range(9):
                phi = i * math.pi / 8.0
                add_circle(m, r * math.sin(phi), -r * math.cos(phi), 10)
        elif tag in {"PorcelainBushing", "ConePorcelainBushing"}:
            br = r or _safe_float(attr.get("BR"))
            tr = r or _safe_float(attr.get("TR"))
            r1 = _safe_float(attr.get("R1")) or _safe_float(attr.get("BR1")) or br
            r2 = _safe_float(attr.get("R2")) or _safe_float(attr.get("TR2")) or tr
            max_r = max(br, tr, r1, r2)
            for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                rad = br * (1.0 - frac) + tr * frac
                add_circle(m, max(rad, max_r * 0.85), h * frac, 10)
        elif tag == "StretchedBody":
            pts_raw = [p.split(",") for p in (attr.get("Array") or "").split(";") if p.strip()]
            pts = [(float(p[0]), float(p[1]), float(p[2])) for p in pts_raw if len(p) == 3]
            norm_raw = (attr.get("Normal") or "0,0,1").split(",")
            nx, ny, nz = (float(norm_raw[i]) for i in range(3)) if len(norm_raw) == 3 else (0.0, 0.0, 1.0)
            length = _safe_float(attr.get("L"))
            for px, py, pz in pts:
                vertices.append(mat4_transform_point(m, (px, py, pz)))
                vertices.append(mat4_transform_point(m, (px + length * nx, py + length * ny, pz + length * nz)))
        elif tag == "Ring":
            angle = _safe_float(attr.get("Rad")) or (2.0 * math.pi)
            dr = _safe_float(attr.get("DR"))
            for j in range(13):
                a = angle * j / 12.0
                for i in range(6):
                    b = i * (2.0 * math.pi / 6.0)
                    rad = r + dr * math.cos(b)
                    vertices.append(mat4_transform_point(m, (rad * math.cos(a), rad * math.sin(a), dr * math.sin(b))))
        elif tag == "RotationalEllipsoid":
            lr, wr = _safe_float(attr.get("LR")), _safe_float(attr.get("WR"))
            for j in range(7):
                b = j * math.pi / 6.0
                for i in range(10):
                    ang = i * (2.0 * math.pi / 10.0)
                    vertices.append(mat4_transform_point(
                        m, (lr * math.sin(b) * math.cos(ang), wr * math.sin(b) * math.sin(ang), h * math.cos(b))
                    ))
        elif tag == "Wire":
            raw_pts = attr.get("FitCoordArray") or f"{attr.get('StartCoord', '')};{attr.get('EndCoord', '')}"
            pts = []
            for seg in raw_pts.split(";"):
                nums = seg.split(",")
                if len(nums) == 3:
                    try:
                        vals = (float(nums[0]), float(nums[1]), float(nums[2]))
                        if all(math.isfinite(v) for v in vals):
                            pts.append(vals)
                    except ValueError:
                        pass
            rad = _safe_float(attr.get("D")) * 0.5
            for px, py, pz in pts:
                if rad > 0:
                    for ox, oy, oz in ((rad, 0, 0), (-rad, 0, 0), (0, rad, 0), (0, -rad, 0), (0, 0, rad), (0, 0, -rad)):
                        vertices.append(mat4_transform_point(m, (px + ox, py + oy, pz + oz)))
                else:
                    vertices.append(mat4_transform_point(m, (px, py, pz)))
    return vertices


# ---------------------------------------------------------------------------
# Compact OBB fitting via 3x3 symmetric Jacobi eigendecomposition (pure Python)
# ---------------------------------------------------------------------------

def _jacobi_eigen_3x3(cov: list[list[float]]) -> list[tuple[float, float, float]]:
    """Return 3 orthonormal right-handed eigenvectors of a 3x3 symmetric matrix."""
    a = [row[:] for row in cov]
    v = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    for _ in range(24):
        p, q = 0, 1
        max_val = abs(a[0][1])
        for i, j in ((0, 2), (1, 2)):
            if abs(a[i][j]) > max_val:
                max_val = abs(a[i][j])
                p, q = i, j
        if max_val < 1e-12:
            break
        diff = a[q][q] - a[p][p]
        theta = 0.5 * math.atan2(2.0 * a[p][q], diff) if abs(diff) > 1e-15 else math.pi / 4.0
        c, s = math.cos(theta), math.sin(theta)
        app, aqq, apq = a[p][p], a[q][q], a[p][q]
        a[p][p] = c * c * app - 2.0 * s * c * apq + s * s * aqq
        a[q][q] = s * s * app + 2.0 * s * c * apq + c * c * aqq
        a[p][q] = a[q][p] = 0.0
        for r in range(3):
            if r != p and r != q:
                arp, arq = a[r][p], a[r][q]
                a[r][p] = a[p][r] = c * arp - s * arq
                a[r][q] = a[q][r] = s * arp + c * arq
        for r in range(3):
            vrp, vrq = v[r][p], v[r][q]
            v[r][p] = c * vrp - s * vrq
            v[r][q] = s * vrp + c * vrq
    axes = [(v[0][col], v[1][col], v[2][col]) for col in range(3)]
    # Enforce right-handed basis (det = +1)
    c0, c1, c2 = axes
    cross = (
        c0[1] * c1[2] - c0[2] * c1[1],
        c0[2] * c1[0] - c0[0] * c1[2],
        c0[0] * c1[1] - c0[1] * c1[0],
    )
    if cross[0] * c2[0] + cross[1] * c2[1] + cross[2] * c2[2] < 0:
        axes[2] = (-c2[0], -c2[1], -c2[2])
    return axes


def _rotation_matrix_to_quaternion(axes: list[tuple[float, float, float]]) -> list[float]:
    """Convert 3 orthonormal column basis vectors [x_axis, y_axis, z_axis] to [w, qx, qy, qz]."""
    m00, m10, m20 = axes[0]
    m01, m11, m21 = axes[1]
    m02, m12, m22 = axes[2]
    trace = m00 + m11 + m22
    if trace > 0.0:
        s = 2.0 * math.sqrt(trace + 1.0)
        w = 0.25 * s
        x = (m21 - m12) / s
        y = (m02 - m20) / s
        z = (m10 - m01) / s
    elif m00 > m11 and m00 > m22:
        s = 2.0 * math.sqrt(max(1e-15, 1.0 + m00 - m11 - m22))
        w = (m21 - m12) / s
        x = 0.25 * s
        y = (m01 + m10) / s
        z = (m02 + m20) / s
    elif m11 > m22:
        s = 2.0 * math.sqrt(max(1e-15, 1.0 + m11 - m00 - m22))
        w = (m02 - m20) / s
        x = (m01 + m10) / s
        y = 0.25 * s
        z = (m12 + m21) / s
    else:
        s = 2.0 * math.sqrt(max(1e-15, 1.0 + m22 - m00 - m11))
        w = (m10 - m01) / s
        x = (m02 + m20) / s
        y = (m12 + m21) / s
        z = 0.25 * s
    norm = math.sqrt(w * w + x * x + y * y + z * z)
    return [w / norm, x / norm, y / norm, z / norm]


def fit_obb(
    points: list[tuple[float, float, float]],
    padding_m: float | tuple[float, float, float] = 0.08,
    min_extent_m: float = 0.05,
) -> dict[str, Any]:
    """Fit compact OBB compatible with gaussian_editor_rules.py box schema (center, size, rotation [w,x,y,z])."""
    if not points:
        raise ValueError("无法为空点集拟合 OBB")
    pad = (padding_m, padding_m, padding_m) if isinstance(padding_m, (int, float)) else padding_m

    # Candidate 1: world-axis-aligned box
    min_x = min(p[0] for p in points)
    max_x = max(p[0] for p in points)
    min_y = min(p[1] for p in points)
    max_y = max(p[1] for p in points)
    min_z = min(p[2] for p in points)
    max_z = max(p[2] for p in points)
    aabb_size = [
        max(min_extent_m, (max_x - min_x) + 2.0 * pad[0]),
        max(min_extent_m, (max_y - min_y) + 2.0 * pad[1]),
        max(min_extent_m, (max_z - min_z) + 2.0 * pad[2]),
    ]
    aabb_vol = aabb_size[0] * aabb_size[1] * aabb_size[2]
    best = {
        "type": "box",
        "action": "keep",
        "center": [(min_x + max_x) * 0.5, (min_y + max_y) * 0.5, (min_z + max_z) * 0.5],
        "size": aabb_size,
        "rotation": [1.0, 0.0, 0.0, 0.0],
        "aabb_min": [min_x - pad[0], min_y - pad[1], min_z - pad[2]],
        "aabb_max": [max_x + pad[0], max_y + pad[1], max_z + pad[2]],
    }
    if len(points) < 4:
        return best

    # Candidate 2: PCA OBB (downsample if huge for speed)
    step = max(1, len(points) // 1024)
    sample = points[::step]
    inv_n = 1.0 / len(sample)
    mx = sum(p[0] for p in sample) * inv_n
    my = sum(p[1] for p in sample) * inv_n
    mz = sum(p[2] for p in sample) * inv_n
    cxx = cxy = cxz = cyy = cyz = czz = 0.0
    for px, py, pz in sample:
        dx, dy, dz = px - mx, py - my, pz - mz
        cxx += dx * dx
        cxy += dx * dy
        cxz += dx * dz
        cyy += dy * dy
        cyz += dy * dz
        czz += dz * dz
    cov = [[cxx * inv_n, cxy * inv_n, cxz * inv_n],
           [cxy * inv_n, cyy * inv_n, cyz * inv_n],
           [cxz * inv_n, cyz * inv_n, czz * inv_n]]
    axes = _jacobi_eigen_3x3(cov)

    mins = [math.inf, math.inf, math.inf]
    maxs = [-math.inf, -math.inf, -math.inf]
    for px, py, pz in points:
        for i, ax in enumerate(axes):
            proj = px * ax[0] + py * ax[1] + pz * ax[2]
            if proj < mins[i]:
                mins[i] = proj
            if proj > maxs[i]:
                maxs[i] = proj
    pca_size = [max(min_extent_m, (maxs[i] - mins[i]) + 2.0 * pad[i]) for i in range(3)]
    pca_vol = pca_size[0] * pca_size[1] * pca_size[2]

    # Use PCA OBB only when strictly tighter than AABB (avoids jitter on axis-aligned boxes)
    if pca_vol < aabb_vol * 0.92:
        c_local = [(mins[i] + maxs[i]) * 0.5 for i in range(3)]
        center = [
            sum(axes[i][axis] * c_local[i] for i in range(3))
            for axis in range(3)
        ]
        quat = _rotation_matrix_to_quaternion(axes)
        # Recompute tight world AABB of the padded OBB for spatial hash indexing
        hx, hy, hz = pca_size[0] * 0.5, pca_size[1] * 0.5, pca_size[2] * 0.5
        ext = [
            abs(axes[0][axis]) * hx + abs(axes[1][axis]) * hy + abs(axes[2][axis]) * hz
            for axis in range(3)
        ]
        return {
            "type": "box",
            "action": "keep",
            "center": center,
            "size": pca_size,
            "rotation": quat,
            "aabb_min": [center[i] - ext[i] for i in range(3)],
            "aabb_max": [center[i] + ext[i] for i in range(3)],
        }
    return best


# ---------------------------------------------------------------------------
# GIM assembly tree builder & Document 57 rule-based merge/decompose
# ---------------------------------------------------------------------------

@dataclass
class GimNode:
    source: str
    kind: str
    label: str
    matrix: list[float]
    obj: dict[str, str]
    rows: list[list[str]]
    parent: GimNode | None = None
    children: list[GimNode] = field(default_factory=list)
    geometry: str | None = None
    dev_type: str = ""
    symbol_name: str = ""
    sys1: str = ""
    sys2: str = ""
    sys3: str = ""


def _field_value(rows: list[list[str]], key: str) -> str:
    for row in rows:
        if len(row) >= 3 and row[1] == key and row[2]:
            return row[2].strip()
    return ""


def build_gim_tree(index: dict[str, Any]) -> tuple[GimNode, list[GimNode]]:
    """Rebuild GIM assembly tree from scene.zip index.json, mirroring gim-data.ts."""
    objects: dict[str, dict[str, str]] = index["objects"]
    attrs: dict[str, list[list[str]]] = index["attrs"]
    project = objects.get("cbm/project.cbm", {})
    if not project.get("SUBSYSTEM"):
        raise ValueError("GIM 缺少工程装配树入口 cbm/project.cbm")

    nodes: list[GimNode] = []

    def visit(name: str, parent: GimNode | None = None, edge: str | None = None,
              child_index: dict[str, str] | None = None) -> GimNode:
        ext = name.rsplit(".", 1)[-1].lower()
        prefix = "mod" if ext in {"mod", "stl", "gl"} else ext
        source = f"{prefix}/{name.lower()}"
        cur = parent
        while cur is not None:
            if cur.source == source:
                raise ValueError(f"装配树存在循环引用: {source}")
            cur = cur.parent

        obj = objects.get(source, {})
        family = obj.get("BASEFAMILY")
        section = re.sub(r"\.[^.]+$", ".prop", source)
        family_prop = f"{ext}/{family.lower().replace('.fam', '.prop')}" if family else ""
        rows: list[list[str]] = list(attrs.get(section) or attrs.get(family_prop) or [])
        if family:
            rows.extend(attrs.get(f"{ext}/{family.lower()}", []))
        for fi in range(1, 5):
            bf = obj.get(f"BASEFAMILY{fi}")
            if not bf:
                continue
            bf_key = f"{ext}/{bf.lower()}"
            rows.extend(attrs.get(bf_key.replace(".fam", ".prop"), []))
            rows.extend(attrs.get(bf_key, []))

        ptr = obj.get("OBJECTMODELPOINTER", "").lower()
        ptr_dev = objects.get(f"dev/{ptr}", {}) if ptr else {}
        dev_type = obj.get("TYPE") or ptr_dev.get("TYPE", "")
        symbol_name = obj.get("SYMBOLNAME") or ptr_dev.get("SYMBOLNAME", "")
        label = (
            symbol_name
            or _field_value(rows, "工程名称")
            or _field_value(rows, "部件名称")
            or _field_value(rows, "工程中名称")
            or obj.get("SYSTEMNAME3")
            or obj.get("SYSTEMNAME2")
            or _field_value(rows, "名称")
            or obj.get("PARTNAME")
            or obj.get("SYSCLASSIFYNAME")
            or obj.get("ENTITYNAME")
            or name
        )
        local = mat4_mul(mat4_parse(edge), mat4_parse(obj.get("TRANSFORMMATRIX")))
        world = mat4_mul(parent.matrix, local) if parent is not None else local
        node = GimNode(
            source=source,
            kind=obj.get("ENTITYNAME") or ext,
            label=label,
            matrix=world,
            obj=obj,
            rows=rows,
            parent=parent,
            geometry=source if ext in {"mod", "stl"} else None,
            dev_type=dev_type,
            symbol_name=symbol_name,
            sys1=(obj.get("SYSTEMNAME1") or "").strip(),
            sys2=(obj.get("SYSTEMNAME2") or "").strip(),
            sys3=(obj.get("SYSTEMNAME3") or "").strip(),
        )
        nodes.append(node)

        indexed: dict[str, str] = {}
        if ext == "cbm":
            for key, value in obj.items():
                if re.fullmatch(r"SUBDEVICE\d+", key):
                    sub_ptr = objects.get(f"cbm/{value.lower()}", {}).get("OBJECTMODELPOINTER")
                    if sub_ptr:
                        indexed[sub_ptr.lower()] = value
        all_indexed = set(indexed.values())
        if obj.get("OBJECTMODELPOINTER"):
            node.children.append(visit(obj["OBJECTMODELPOINTER"], node, None, indexed))
        for key, value in obj.items():
            match = re.fullmatch(r"(SUBSYSTEM|SOLIDMODEL|SUBDEVICE)(\d+)", key)
            if not match or not value:
                continue
            if (
                ext == "cbm"
                and match.group(1) == "SUBDEVICE"
                and obj.get("OBJECTMODELPOINTER")
                and value in all_indexed
                and value not in indexed.values()
            ):
                continue
            child_name = child_index.pop(value.lower(), value) if child_index is not None else value
            node.children.append(visit(child_name, node, obj.get(f"TRANSFORMMATRIX{match.group(2)}")))
        return node

    root = visit(project["SUBSYSTEM"])
    return root, nodes


def classify_doc57_device_type(node: GimNode) -> tuple[str, str]:
    """Map a GIM F4System node to Document 57 device_type code and match basis."""
    if node.dev_type in DEV_TYPE_TO_DOC57:
        code = DEV_TYPE_TO_DOC57[node.dev_type]
        if code == "1" and ("站用变" in node.label or "接地变" in node.label):
            return "21", f"dev_type={node.dev_type}+keyword=站用变"
        return code, f"dev_type={node.dev_type}"

    # Fallback classification for OTHERS using symbol/name/SYSCLASSIFYNAME
    text = f"{node.label} {node.symbol_name} {node.obj.get('SYSCLASSIFYNAME', '')}"
    if any(k in text for k in ("站用变", "接地变", "消弧线圈")):
        return "21", "keyword=站用变/接地变"
    if any(k in text for k in ("变压器", "主变")):
        return "1", "keyword=变压器"
    if "断路器" in text:
        return "2", "keyword=断路器"
    if "隔离开关" in text or "刀闸" in text:
        return "4", "keyword=隔离开关"
    if "电流互感器" in text or re.search(r"\bLVB\b|\bLBGW\b", text):
        return "6", "keyword=电流互感器"
    if "电压互感器" in text or re.search(r"\bTYD\d|\bJDZXW", text):
        return "7", "keyword=电压互感器/TYD"
    if "避雷器" in text:
        return "8", "keyword=避雷器"
    if "电容器" in text:
        return "9", "keyword=电容器"
    if "电抗器" in text:
        return "10", "keyword=电抗器"
    if "绝缘子" in text or "母线" in text or "导线" in text:
        return "12", "keyword=母线/绝缘子"
    if "穿墙套管" in text:
        return "13", "keyword=穿墙套管"
    if "电缆" in text:
        return "14", "keyword=电缆"
    if any(k in text for k in ("端子箱", "汇控柜", "控制箱", "检修箱", "照明箱", "电源箱")):
        return "20", "keyword=箱柜"
    if "屏柜" in text or "保护屏" in text:
        return "29", "keyword=二次屏柜"
    return "0", "unmatched_others"


def _collect_geometry_leaves(node: GimNode, stop_at_partindex: bool = False) -> list[GimNode]:
    leaves: list[GimNode] = []

    def walk(cur: GimNode, is_root: bool) -> None:
        if not is_root and stop_at_partindex and cur.kind == "PARTINDEX":
            return
        if cur.geometry:
            leaves.append(cur)
        for child in cur.children:
            walk(child, False)

    walk(node, True)
    return leaves


def _collect_partindex_children(node: GimNode) -> list[GimNode]:
    parts: list[GimNode] = []

    def walk(cur: GimNode, is_root: bool) -> None:
        if not is_root and cur.kind == "PARTINDEX":
            parts.append(cur)
            return
        for child in cur.children:
            walk(child, False)

    walk(node, True)
    return parts


def _bay_context(node: GimNode) -> tuple[str, str]:
    cur = node.parent
    while cur is not None:
        if cur.kind == "F3System":
            area = cur.sys2 or cur.sys1 or "默认区域"
            bay = cur.sys3 or cur.label or cur.source
            return area, bay
        cur = cur.parent
    return "默认区域", "默认间隔"


def _strip_phase_suffix(name: str) -> str:
    cleaned = re.sub(r"[ABCabc]相", "", name)
    cleaned = re.sub(r"[_-]?[ABCabc]$", "", cleaned)
    return cleaned.strip() or name


@dataclass
class SemanticEntitySpec:
    label_id: int
    entity_id: str
    level: str  # "main_device" | "component"
    area_name: str
    bay_name: str
    main_device_name: str
    component_name: str
    device_type: str
    device_type_name: str
    priority: int
    padding_m: float
    max_dist_m: float
    mapping_basis: str
    status: str  # "confirmed" | "needs_review"
    source_nodes: list[str]
    obbs: list[dict[str, Any]]
    virtual_inspection_points: list[str]
    sample_points: list[tuple[float, float, float]] = field(default_factory=list)


def extract_semantic_entities(
    scene_zip: Path,
    layer_transform: dict[str, Any] | None = None,
    gim_scale: float = 0.001,
    gim_azimuth_deg: float = 0.0,
    origin_offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
    bay_filter: str | None = None,
    device_types_filter: set[str] | None = None,
    manual_overrides: dict[str, dict[str, Any]] | None = None,
    max_surface_samples_per_entity: int = 2000,
    explicit_matrix_row_major: list[list[float]] | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Parse scene.zip, apply Document 57 merge/decompose rules, and generate Multi-OBBs in common coordinates."""
    def check_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise SemanticTaskCancelled("语义化任务已取消")

    check_cancel()
    layer_mat = build_layer_to_common_matrix(
        layer_transform, gim_scale, gim_azimuth_deg, origin_offset, explicit_matrix_row_major
    )
    overrides = manual_overrides or {}

    if progress_cb:
        progress_cb(0, 1, "正在解析 GIM 装配树")

    with zipfile.ZipFile(scene_zip, "r") as zf:
        index = json.loads(zf.read("index.json").decode("utf-8"))
        check_cancel()
        root, all_nodes = build_gim_tree(index)
        ifc_files = sorted(name for name in zf.namelist() if name.endswith(".ifc"))

        geom_cache: dict[str, list[tuple[float, float, float]]] = {}

        def world_vertices_for_leaves(leaves: list[GimNode]) -> list[tuple[float, float, float]]:
            pts: list[tuple[float, float, float]] = []
            for leaf in leaves:
                if not leaf.geometry:
                    continue
                if leaf.geometry not in geom_cache:
                    try:
                        raw = zf.read(leaf.geometry)
                    except KeyError:
                        geom_cache[leaf.geometry] = []
                    else:
                        geom_cache[leaf.geometry] = extract_geometry_vertices(raw, leaf.geometry.endswith(".stl"))
                local_pts = geom_cache[leaf.geometry]
                if not local_pts:
                    continue
                combined = mat4_mul(layer_mat, leaf.matrix)
                for pt in local_pts:
                    pts.append(mat4_transform_point(combined, pt))
            return pts

        f4_nodes = [n for n in all_nodes if n.kind == "F4System"]
        # Step 1: Group mergeable three-phase sibling F4System nodes by (bay, doc57_type, normalized_name)
        grouped_f4: dict[tuple[str, str, str], list[GimNode]] = defaultdict(list)
        standalone_f4: list[GimNode] = []

        for f4 in f4_nodes:
            area_name, bay_name = _bay_context(f4)
            if bay_filter and bay_filter not in bay_name and bay_filter not in area_name:
                continue
            doc_code, basis = classify_doc57_device_type(f4)
            if doc_code == "0":
                continue
            if device_types_filter and doc_code not in device_types_filter:
                continue
            if doc_code in MERGEABLE_THREE_PHASE_TYPES:
                group_key = (bay_name, doc_code, _strip_phase_suffix(f4.label))
                grouped_f4[group_key].append(f4)
            else:
                standalone_f4.append(f4)

        entities: list[SemanticEntitySpec] = []
        next_label = 1

        def add_entity(
            level: str,
            area_name: str,
            bay_name: str,
            main_device_name: str,
            component_name: str,
            doc_code: str,
            basis: str,
            status: str,
            source_nodes: list[str],
            leaf_groups: list[list[GimNode]],
            priority_override: int | None = None,
        ) -> None:
            nonlocal next_label
            if next_label >= LABEL_AMBIGUOUS:
                raise ValueError("语义实体数量超出 uint16 上限 (65534)")
            meta = DEVICE_TYPE_CATALOG.get(doc_code, {"name": "未分类设备", "padding_m": 0.10, "max_dist_m": 0.25,
                                                      "priority": PRIORITY_PRIMARY_DEVICE, "virtual_points": []})
            obbs: list[dict[str, Any]] = []
            all_pts: list[tuple[float, float, float]] = []
            for leaves in leaf_groups:
                pts = world_vertices_for_leaves(leaves)
                if not pts:
                    continue
                obbs.append(fit_obb(pts, padding_m=meta["padding_m"]))
                all_pts.extend(pts)
            if not obbs:
                return
            step = max(1, len(all_pts) // max_surface_samples_per_entity)
            sampled = all_pts[::step]
            entity_id = f"{bay_name}/{main_device_name}" + (f"/{component_name}" if component_name else "")
            override = overrides.get(entity_id) or {}
            entities.append(SemanticEntitySpec(
                label_id=next_label,
                entity_id=entity_id,
                level=level,
                area_name=override.get("area_name", area_name),
                bay_name=override.get("bay_name", bay_name),
                main_device_name=override.get("main_device_name", main_device_name),
                component_name=override.get("component_name", component_name),
                device_type=override.get("device_type", doc_code),
                device_type_name=meta["name"],
                priority=int(override.get("priority", priority_override or meta["priority"])),
                padding_m=float(override.get("padding_m", meta["padding_m"])),
                max_dist_m=float(override.get("max_dist_m", meta["max_dist_m"])),
                mapping_basis=basis,
                status=override.get("status", status),
                source_nodes=source_nodes,
                obbs=obbs,
                virtual_inspection_points=list(meta["virtual_points"]),
                sample_points=sampled,
            ))
            next_label += 1

        # Step 2: Emit merged three-phase groups (each phase becomes a sub-OBB / component)
        total_work = max(1, len(grouped_f4) + len(standalone_f4))
        done_work = 0
        for (bay_name, doc_code, norm_name), members in grouped_f4.items():
            check_cancel()
            area_name, _ = _bay_context(members[0])
            if len(members) > 1:
                status = "confirmed" if len(members) <= 3 else "needs_review"
                for idx_m, member in enumerate(members, start=1):
                    phase = _field_value(member.rows, "相序") or f"相{idx_m}"
                    leaves = _collect_geometry_leaves(member)
                    add_entity(
                        level="component",
                        area_name=area_name,
                        bay_name=bay_name,
                        main_device_name=norm_name,
                        component_name=f"{phase}本体({member.label})",
                        doc_code=doc_code,
                        basis=f"merged_3phase(n={len(members)})",
                        status=status,
                        source_nodes=[member.source],
                        leaf_groups=[leaves],
                    )
            else:
                member = members[0]
                _, basis = classify_doc57_device_type(member)
                add_entity(
                    level="main_device",
                    area_name=area_name,
                    bay_name=bay_name,
                    main_device_name=member.label,
                    component_name="",
                    doc_code=doc_code,
                    basis=basis,
                    status="confirmed",
                    source_nodes=[member.source],
                    leaf_groups=[_collect_geometry_leaves(member)],
                )
            done_work += 1
            if progress_cb and (done_work % 10 == 0 or done_work == total_work):
                progress_cb(done_work, total_work, f"正在提取设备语义与 OBB（{done_work}/{total_work}）")

        # Step 3: Emit standalone & decomposable F4System devices (transformer, GIS, capacitor, bus, cabinet...)
        for f4 in standalone_f4:
            check_cancel()
            area_name, bay_name = _bay_context(f4)
            doc_code, basis = classify_doc57_device_type(f4)
            part_children = _collect_partindex_children(f4)
            if doc_code in DECOMPOSABLE_DEVICE_TYPES and part_children:
                semantic_parts: list[GimNode] = []
                ignored_leaves: list[GimNode] = []
                for part in part_children:
                    if any(kw in part.label for kw in IGNORED_SUBPART_KEYWORDS):
                        ignored_leaves.extend(_collect_geometry_leaves(part))
                    else:
                        semantic_parts.append(part)
                body_leaves = _collect_geometry_leaves(f4, stop_at_partindex=True) + ignored_leaves
                if body_leaves:
                    add_entity(
                        level="component",
                        area_name=area_name,
                        bay_name=bay_name,
                        main_device_name=f4.label,
                        component_name="本体",
                        doc_code=doc_code,
                        basis=f"{basis}+decomposed_body",
                        status="confirmed",
                        source_nodes=[f4.source],
                        leaf_groups=[body_leaves],
                    )
                for idx_p, part in enumerate(semantic_parts, start=1):
                    p_leaves = _collect_geometry_leaves(part)
                    add_entity(
                        level="component",
                        area_name=area_name,
                        bay_name=bay_name,
                        main_device_name=f4.label,
                        component_name=f"{part.label}#{idx_p}",
                        doc_code=doc_code,
                        basis=f"{basis}+partindex",
                        status="confirmed",
                        source_nodes=[part.source],
                        leaf_groups=[p_leaves],
                        priority_override=PRIORITY_COMPONENT,
                    )
            else:
                # For multi-segment buses/conductors or general devices, keep per-leaf Multi-OBB when >1 geometry leaf
                leaves = _collect_geometry_leaves(f4)
                leaf_groups = [[leaf] for leaf in leaves] if doc_code == "12" and len(leaves) > 1 else [leaves]
                add_entity(
                    level="main_device",
                    area_name=area_name,
                    bay_name=bay_name,
                    main_device_name=f4.label,
                    component_name="",
                    doc_code=doc_code,
                    basis=basis,
                    status="confirmed" if not basis.startswith("keyword=") else "needs_review",
                    source_nodes=[f4.source],
                    leaf_groups=leaf_groups,
                )
            done_work += 1
            if progress_cb and (done_work % 10 == 0 or done_work == total_work):
                progress_cb(done_work, total_work, f"正在提取设备语义与 OBB（{done_work}/{total_work}）")

    return {
        "algorithm_version": ALGORITHM_VERSION,
        "coordinate_space": "world_meters",
        "coordinate_transform": {
            "gim_scale": gim_scale,
            "gim_azimuth_deg": gim_azimuth_deg,
            "origin_offset": list(origin_offset),
            "layer_transform": layer_transform,
            "matrix_col_major": layer_mat,
        },
        "ifc_files": ifc_files,
        "entities": entities,
    }


# ---------------------------------------------------------------------------
# Two-stage Gaussian semantic labeling (Spatial Hash Multi-OBB + Surface Dist)
# ---------------------------------------------------------------------------

def _hash_coords(pt: tuple[float, float, float], cell: float) -> tuple[int, int, int]:
    return (math.floor(pt[0] / cell), math.floor(pt[1] / cell), math.floor(pt[2] / cell))


def _sha256_path(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def label_gaussian_ply(
    ply_path: Path,
    extraction: dict[str, Any],
    labels_output: Path,
    metadata_output: Path,
    cell_size_m: float = 1.0,
    surface_cell_m: float = 0.25,
    ambiguity_margin_m: float = 0.03,
    to_common: Callable[[tuple[float, float, float]], tuple[float, float, float]] | None = None,
    progress: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Assign uint16 semantic labels to every Gaussian in a binary PLY with thresholded disambiguation."""
    entities: list[SemanticEntitySpec] = extraction["entities"]
    layout = read_layout(ply_path)
    x_field, y_field, z_field = (layout.field(axis) for axis in "xyz")

    # Stage 1 index: 3D spatial grid over all entity Multi-OBBs (no 128-rule limit)
    obb_grid: dict[tuple[int, int, int], list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    entity_by_idx = {idx: ent for idx, ent in enumerate(entities)}
    g_min = [math.inf, math.inf, math.inf]
    g_max = [-math.inf, -math.inf, -math.inf]
    for idx, ent in enumerate(entities):
        for obb in ent.obbs:
            for axis in range(3):
                g_min[axis] = min(g_min[axis], obb["aabb_min"][axis])
                g_max[axis] = max(g_max[axis], obb["aabb_max"][axis])
            cmin = _hash_coords(tuple(obb["aabb_min"]), cell_size_m)
            cmax = _hash_coords(tuple(obb["aabb_max"]), cell_size_m)
            for gx in range(cmin[0], cmax[0] + 1):
                for gy in range(cmin[1], cmax[1] + 1):
                    for gz in range(cmin[2], cmax[2] + 1):
                        obb_grid[(gx, gy, gz)].append((idx, obb))

    # Stage 2 index: per-entity surface sample spatial hash for fast nearest-surface distance
    surface_grids: dict[int, dict[tuple[int, int, int], list[tuple[float, float, float]]]] = {}
    for idx, ent in enumerate(entities):
        sgrid: dict[tuple[int, int, int], list[tuple[float, float, float]]] = defaultdict(list)
        for pt in ent.sample_points:
            sgrid[_hash_coords(pt, surface_cell_m)].append(pt)
        surface_grids[idx] = sgrid

    def nearest_surface_dist(ent_idx: int, pt: tuple[float, float, float], max_d: float) -> float:
        sgrid = surface_grids[ent_idx]
        if not sgrid:
            return math.inf
        cx, cy, cz = _hash_coords(pt, surface_cell_m)
        r_cells = max(1, math.ceil(max_d / surface_cell_m))
        best_sq = max_d * max_d
        found = False
        px, py, pz = pt
        for dx in range(-r_cells, r_cells + 1):
            for dy in range(-r_cells, r_cells + 1):
                for dz in range(-r_cells, r_cells + 1):
                    bucket = sgrid.get((cx + dx, cy + dy, cz + dz))
                    if not bucket:
                        continue
                    for sx, sy, sz in bucket:
                        d2 = (px - sx) ** 2 + (py - sy) ** 2 + (pz - sz) ** 2
                        if d2 <= best_sq:
                            best_sq = d2
                            found = True
        return math.sqrt(best_sq) if found else math.inf

    labels_output.parent.mkdir(parents=True, exist_ok=True)
    metadata_output.parent.mkdir(parents=True, exist_ok=True)

    counts: dict[int, int] = defaultdict(int)
    unknown_count = 0
    ambiguous_count = 0
    processed = 0

    with ply_path.open("rb") as reader, labels_output.open("wb") as label_writer:
        reader.seek(layout.data_start)
        while processed < layout.count:
            if cancel_event is not None and cancel_event.is_set():
                raise SemanticTaskCancelled("高斯语义赋标任务已取消")
            batch_size = min(8192, layout.count - processed)
            data = reader.read(batch_size * layout.stride)
            if len(data) != batch_size * layout.stride:
                raise ValueError("PLY 数据读取中断")
            out_labels = [LABEL_UNKNOWN] * batch_size
            for i in range(batch_size):
                record = memoryview(data)[i * layout.stride:(i + 1) * layout.stride]
                raw_pt = tuple(struct.unpack_from("<" + field[0], record, field[1])[0]
                               for field in (x_field, y_field, z_field))
                pt = to_common(raw_pt) if to_common else raw_pt
                if not (g_min[0] <= pt[0] <= g_max[0] and g_min[1] <= pt[1] <= g_max[1] and g_min[2] <= pt[2] <= g_max[2]):
                    unknown_count += 1
                    continue
                cell = _hash_coords(pt, cell_size_m)
                bucket = obb_grid.get(cell)
                if not bucket:
                    unknown_count += 1
                    continue
                hit_entities: set[int] = set()
                for ent_idx, obb in bucket:
                    if ent_idx not in hit_entities and box_contains(obb, pt):
                        hit_entities.add(ent_idx)
                if not hit_entities:
                    unknown_count += 1
                    continue

                # Stage 2: distance threshold + margin + bounded priority disambiguation
                scored: list[tuple[float, int, int]] = []  # (dist, -priority, ent_idx)
                for ent_idx in hit_entities:
                    ent = entity_by_idx[ent_idx]
                    d = nearest_surface_dist(ent_idx, pt, ent.max_dist_m)
                    if d <= ent.max_dist_m:
                        scored.append((d, -ent.priority, ent_idx))
                if not scored:
                    unknown_count += 1
                    continue
                scored.sort()
                if len(scored) == 1:
                    winner = entity_by_idx[scored[0][2]].label_id
                    out_labels[i] = winner
                    counts[winner] += 1
                else:
                    d0, neg_p0, idx0 = scored[0]
                    d1, neg_p1, idx1 = scored[1]
                    if (d1 - d0) >= ambiguity_margin_m:
                        winner = entity_by_idx[idx0].label_id
                        out_labels[i] = winner
                        counts[winner] += 1
                    elif neg_p0 != neg_p1:
                        # Within ambiguity margin: allow priority tier to break ties
                        chosen = idx0 if neg_p0 < neg_p1 else idx1
                        winner = entity_by_idx[chosen].label_id
                        out_labels[i] = winner
                        counts[winner] += 1
                    else:
                        out_labels[i] = LABEL_AMBIGUOUS
                        ambiguous_count += 1

            label_writer.write(struct.pack(f"<{batch_size}H", *out_labels))
            processed += batch_size
            if progress:
                progress(processed, layout.count)

    metadata = {
        "algorithm_version": ALGORITHM_VERSION,
        "source_ply": {
            "path": str(ply_path),
            "sha256": _sha256_path(ply_path),
            "vertex_count": layout.count,
        },
        "labels_file": {
            "path": str(labels_output),
            "dtype": "uint16",
            "unknown_label": LABEL_UNKNOWN,
            "ambiguous_label": LABEL_AMBIGUOUS,
        },
        "coordinate_transform": extraction["coordinate_transform"],
        "summary": {
            "total_gaussians": layout.count,
            "labeled_gaussians": layout.count - unknown_count - ambiguous_count,
            "unknown_gaussians": unknown_count,
            "ambiguous_gaussians": ambiguous_count,
            "entity_count": len(entities),
        },
        "ifc_files": extraction["ifc_files"],
        "entities": [
            {
                "label_id": ent.label_id,
                "entity_id": ent.entity_id,
                "level": ent.level,
                "area_name": ent.area_name,
                "bay_name": ent.bay_name,
                "main_device_name": ent.main_device_name,
                "component_name": ent.component_name,
                "device_type": ent.device_type,
                "device_type_name": ent.device_type_name,
                "priority": ent.priority,
                "padding_m": ent.padding_m,
                "max_dist_m": ent.max_dist_m,
                "mapping_basis": ent.mapping_basis,
                "status": ent.status,
                "source_nodes": ent.source_nodes,
                "obbs": ent.obbs,
                "virtual_inspection_points": ent.virtual_inspection_points,
                "gaussian_count": counts.get(ent.label_id, 0),
            }
            for ent in entities
        ],
    }
    metadata_output.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return metadata
