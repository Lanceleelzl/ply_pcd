"""Portable boundary recipes with role rebinding, CRS alignment, and residual gating.

Milestone M5: export portable merge/editor boundary recipes decoupled from array indices
and source tokens, then apply them safely onto newly captured models (e.g. re-flown
power tower models) with role rebinding, origin/CRS mapping, and checkpoint residual checks.
"""

from __future__ import annotations

import copy
import math
import time
from typing import Any

from pyproj import CRS, Transformer


def _finite_float(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} 必须为有限数值")
    try:
        out = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须为有限数值") from exc
    if not math.isfinite(out):
        raise ValueError(f"{label} 必须为有限数值")
    return out


def _projected_unit_factor(epsg: str) -> float:
    crs = CRS.from_epsg(int(epsg))
    if not crs.is_projected:
        raise ValueError(f"EPSG:{epsg} 不是投影坐标系，不支持平面偏移与米制残差校核")
    if crs.axis_info and crs.axis_info[0].unit_conversion_factor:
        return float(crs.axis_info[0].unit_conversion_factor)
    return 1.0


def _normalize_region_actions(region: dict[str, Any], model_count: int) -> dict[str, Any]:
    polygon = region.get("polygon", [])
    kind = region.get("kind")
    if kind == "per_model" and isinstance(region.get("actions"), list):
        actions = [str(region["actions"][i]) if i < len(region["actions"]) else "none" for i in range(model_count)]
        return {"kind": "per_model", "actions": actions, "polygon": polygon}
    actions = ["none"] * model_count
    if kind == "keep":
        target = int(region.get("model", 0))
        if 0 <= target < model_count:
            for idx in range(model_count):
                if idx != target:
                    actions[idx] = "remove_inside"
    elif kind == "remove":
        target = int(region.get("model", 0))
        if 0 <= target < model_count:
            actions[target] = "remove_inside"
    elif kind == "clip":
        side = region.get("side", "inside")
        act = "remove_outside" if side == "inside" else "remove_inside"
        for idx in region.get("models", []):
            if isinstance(idx, int) and 0 <= idx < model_count:
                actions[idx] = act
    elif kind == "select":
        side = region.get("side", "inside")
        selected = {idx for idx in region.get("models", []) if isinstance(idx, int) and 0 <= idx < model_count}
        act = "remove_inside" if side == "inside" else "remove_outside"
        for idx in range(model_count):
            if idx not in selected:
                actions[idx] = act
    return {"kind": "per_model", "actions": actions, "polygon": polygon}


def _evaluate_checkpoints(
    check_points: list[dict[str, Any]] | None,
    old_epsg: str,
    old_origin: list[float] | None,
    new_epsg: str,
    new_origin: list[float] | None,
    max_residual_m: float,
) -> dict[str, Any]:
    max_res = _finite_float(max_residual_m, "max_residual_m")
    if max_res < 0:
        raise ValueError("max_residual_m 不能为负数")
    if not check_points:
        return {
            "checked": False,
            "count": 0,
            "max_horizontal_m": None,
            "max_vertical_m": None,
            "passed": None,
            "checkpoints_verified": False,
        }
    if old_origin is None or new_origin is None or not old_epsg or not new_epsg:
        return {
            "checked": True,
            "count": len(check_points),
            "max_horizontal_m": None,
            "max_vertical_m": None,
            "passed": False,
            "checkpoints_verified": False,
            "reason": "缺少有效的 EPSG 或投影原点，无法校核检查点残差",
        }
    _projected_unit_factor(old_epsg)
    new_unit_factor = _projected_unit_factor(new_epsg)
    transformer = (
        Transformer.from_crs(CRS.from_epsg(int(old_epsg)), CRS.from_epsg(int(new_epsg)), always_xy=True)
        if old_epsg != new_epsg
        else None
    )
    max_h = 0.0
    max_v = 0.0
    for pt in check_points:
        if not isinstance(pt, dict):
            raise ValueError("检查点必须为对象")
        old_xyz = pt.get("old_xyz")
        new_xyz = pt.get("new_xyz")
        if not (isinstance(old_xyz, list) and len(old_xyz) == 3 and isinstance(new_xyz, list) and len(new_xyz) == 3):
            raise ValueError("检查点必须包含 old_xyz 与 new_xyz 三维坐标")
        ox, oy, oz = (_finite_float(old_xyz[i], f"old_xyz[{i}]") for i in range(3))
        nx, ny, nz = (_finite_float(new_xyz[i], f"new_xyz[{i}]") for i in range(3))
        abs_x = _finite_float(old_origin[0], "old_origin[0]") + ox
        abs_y = _finite_float(old_origin[1], "old_origin[1]") + oy
        abs_z = _finite_float(old_origin[2], "old_origin[2]") + oz
        if transformer is not None:
            tx, ty = transformer.transform(abs_x, abs_y, errcheck=True)
        else:
            tx, ty = abs_x, abs_y
        expected_new = [
            tx - _finite_float(new_origin[0], "new_origin[0]"),
            ty - _finite_float(new_origin[1], "new_origin[1]"),
            abs_z - _finite_float(new_origin[2], "new_origin[2]"),
        ]
        dh = math.hypot(expected_new[0] - nx, expected_new[1] - ny) * new_unit_factor
        dv = abs(expected_new[2] - nz)
        if not (math.isfinite(dh) and math.isfinite(dv)):
            raise ValueError("检查点残差计算结果无效")
        if dh > max_h:
            max_h = dh
        if dv > max_v:
            max_v = dv
    passed = max(max_h, max_v) <= max_res
    return {
        "checked": True,
        "count": len(check_points),
        "max_horizontal_m": round(max_h, 6),
        "max_vertical_m": round(max_v, 6),
        "max_residual_m": max_res,
        "passed": passed,
        "checkpoints_verified": passed,
        "reason": None if passed else f"检查点残差超限（水平 {max_h:.3f} m / 垂直 {max_v:.3f} m > 阈值 {max_res:.3f} m）",
    }


def _map_xy_point(
    xy: list[float],
    old_epsg: str,
    old_origin: list[float],
    new_epsg: str,
    new_origin: list[float],
    transformer: Transformer | None,
) -> list[float]:
    abs_x = old_origin[0] + float(xy[0])
    abs_y = old_origin[1] + float(xy[1])
    if transformer is not None:
        tx, ty = transformer.transform(abs_x, abs_y, errcheck=True)
    else:
        tx, ty = abs_x, abs_y
    return [tx - new_origin[0], ty - new_origin[1]]


def export_merge_recipe(status: dict[str, Any]) -> dict[str, Any]:
    """Export a portable role-bound merge boundary recipe without resource tokens or file paths."""
    models = status.get("models", [])
    roles = []
    role_ids: list[str] = []
    for idx, model in enumerate(models):
        rid = str(model.get("role_id") or f"model-{idx}")
        role_ids.append(rid)
        roles.append({
            "role_id": rid,
            "name": model.get("name") or f"模型 {idx + 1}",
            "epsg": model.get("epsg") or "",
            "offset": model.get("offset"),
            "axes": model.get("axes", status.get("axes", [1, 2, 3])),
            "unit": model.get("unit", "m"),
            "scale": model.get("scale", 1.0),
        })

    target_idx = int(status.get("target_model", 0))
    target_model = models[target_idx] if 0 <= target_idx < len(models) else {}
    target_role_id = role_ids[target_idx] if 0 <= target_idx < len(role_ids) else (role_ids[0] if role_ids else "model-0")
    scene_origin = status.get("scene_origin", target_model.get("offset"))
    scene_epsg = str(status.get("scene_epsg", target_model.get("epsg") or ""))

    portable_regions = []
    for raw_region in status.get("regions", []):
        norm = _normalize_region_actions(raw_region, len(models))
        actions = norm.get("actions", [])
        role_actions = {
            role_ids[idx]: actions[idx] if idx < len(actions) else "none"
            for idx in range(len(role_ids))
        }
        portable_regions.append({
            "kind": "per_role",
            "role_actions": role_actions,
            "polygon": [[float(pt[0]), float(pt[1])] for pt in norm.get("polygon", [])],
        })

    return {
        "schema_version": 1,
        "kind": "gaussian_merge_recipe",
        "exported_at_unix": time.time(),
        "source_task_id": status.get("task_id"),
        "coordinate_frame": {
            "epsg": scene_epsg,
            "origin": list(scene_origin) if isinstance(scene_origin, list) else None,
            "axes": list(status.get("axes", [1, 2, 3])),
            "target_role_id": target_role_id,
        },
        "roles": roles,
        "regions": portable_regions,
    }


def apply_merge_recipe_to_status(
    recipe: dict[str, Any],
    target_status: dict[str, Any],
    role_binding: dict[str, int],
    *,
    check_points: list[dict[str, Any]] | None = None,
    max_residual_m: float = 0.5,
    allow_unverified: bool = False,
) -> dict[str, Any]:
    """Map a portable merge recipe onto a new merge task using explicit role rebinding and CRS alignment."""
    if recipe.get("schema_version") != 1 or recipe.get("kind") != "gaussian_merge_recipe":
        raise ValueError("不支持的合并配方格式或版本")
    roles = recipe.get("roles")
    if not isinstance(roles, list) or not roles:
        raise ValueError("配方缺少模型角色定义")
    new_models = target_status.get("models", [])
    if not new_models:
        raise ValueError("目标合并任务不包含模型")

    # Validate explicit role rebinding (every recipe role must map to a unique valid model index)
    bound_indices: dict[str, int] = {}
    used_indices: set[int] = set()
    for role in roles:
        rid = str(role.get("role_id") or "")
        if rid not in role_binding:
            raise ValueError(f"缺少角色绑定：{rid}（{role.get('name', rid)}）")
        idx = role_binding[rid]
        if type(idx) is not int or not 0 <= idx < len(new_models):
            raise ValueError(f"角色 {rid} 绑定的模型索引无效：{idx}")
        if idx in used_indices:
            raise ValueError(f"多个角色不能重复绑定到同一个新模型（索引 {idx}）")
        used_indices.add(idx)
        bound_indices[rid] = idx

    frame = recipe.get("coordinate_frame") or {}
    old_epsg = str(frame.get("epsg") or "")
    old_origin = frame.get("origin")
    target_role_id = str(frame.get("target_role_id") or roles[0]["role_id"])
    new_target_idx = bound_indices[target_role_id]
    new_target_model = new_models[new_target_idx]
    new_origin = target_status.get("scene_origin", new_target_model.get("offset"))
    new_epsg = str(target_status.get("scene_epsg", new_target_model.get("epsg") or ""))

    has_crs = (
        bool(old_epsg)
        and bool(new_epsg)
        and isinstance(old_origin, list)
        and len(old_origin) == 3
        and isinstance(new_origin, list)
        and len(new_origin) == 3
    )

    transformer = None
    alignment_mode = "unverified_local"
    if has_crs:
        _projected_unit_factor(old_epsg)
        _projected_unit_factor(new_epsg)
        if old_epsg == new_epsg:
            alignment_mode = "same_epsg_translation"
        else:
            transformer = Transformer.from_crs(CRS.from_epsg(int(old_epsg)), CRS.from_epsg(int(new_epsg)), always_xy=True)
            alignment_mode = f"reproject_{old_epsg}_to_{new_epsg}"
    elif not allow_unverified:
        raise ValueError("新旧模型缺少可验证的 EPSG/投影原点，无法确认对齐；如需仅叠加预览，请显式开启 allow_unverified")

    residual_report = _evaluate_checkpoints(
        check_points, old_epsg, old_origin if has_crs else None, new_epsg, new_origin if has_crs else None, max_residual_m,
    )
    if residual_report["checked"] and not residual_report["passed"]:
        raise ValueError(residual_report["reason"] or "检查点残差超限")

    mapped_regions = []
    for region in recipe.get("regions", []):
        role_actions = region.get("role_actions") or {}
        actions = ["none"] * len(new_models)
        for rid, new_idx in bound_indices.items():
            act = role_actions.get(rid, "none")
            if act not in {"none", "remove_inside", "remove_outside"}:
                raise ValueError(f"无效的区域动作：{act}")
            actions[new_idx] = act
        raw_poly = region.get("polygon") or []
        if has_crs:
            poly = [_map_xy_point(pt, old_epsg, old_origin, new_epsg, new_origin, transformer) for pt in raw_poly]
        else:
            poly = [[_finite_float(pt[0], "polygon.x"), _finite_float(pt[1], "polygon.y")] for pt in raw_poly]
        mapped_regions.append({
            "kind": "per_model",
            "actions": actions,
            "polygon": poly,
        })

    checkpoints_verified = bool(residual_report["checked"] and residual_report["passed"])
    return {
        "target_model": new_target_idx,
        "regions": mapped_regions,
        "alignment": {
            "mode": alignment_mode,
            "crs_mapped": has_crs,
            "checkpoints_verified": checkpoints_verified,
            "verified": has_crs and (residual_report["passed"] is not False),
            "old_epsg": old_epsg,
            "new_epsg": new_epsg,
            "delta_xy": (
                [round(old_origin[0] - new_origin[0], 6), round(old_origin[1] - new_origin[1], 6)]
                if has_crs and old_epsg == new_epsg
                else None
            ),
            "checkpoints": residual_report,
        },
    }


def export_editor_recipe(status: dict[str, Any], version: str | None = None) -> dict[str, Any]:
    """Export portable editor boundary rules without old LOD selections or decimation versions."""
    snapshot: dict[str, Any] | None = None
    if version:
        group = next((g for g in status.get("versions", []) if g.get("version") == version), None)
        if not group:
            raise ValueError(f"编辑版本不存在：{version}")
        snapshot = group.get("state")
        if snapshot is None and isinstance(group.get("history_cursor"), int):
            hist = status.get("history", [])
            if 0 <= group["history_cursor"] < len(hist):
                snapshot = hist[group["history_cursor"]].get("state")
    else:
        hist = status.get("history", [])
        cursor = status.get("history_cursor", len(hist) - 1)
        if isinstance(cursor, int) and 0 <= cursor < len(hist):
            snapshot = hist[cursor].get("state")

    snapshot = snapshot or {}
    geo = snapshot.get("geography") if isinstance(snapshot.get("geography"), dict) else None
    coord_meta = status.get("coordinate_metadata") if isinstance(status.get("coordinate_metadata"), dict) else None
    epsg = str((geo.get("source_epsg") if geo else None) or (coord_meta.get("epsg") if coord_meta else "") or "")
    origin = geo.get("projected_origin") if geo and isinstance(geo.get("projected_origin"), list) else None
    if origin is None and coord_meta and isinstance(coord_meta.get("offset"), list) and all(v is not None for v in coord_meta["offset"]):
        origin = [float(v) for v in coord_meta["offset"]]

    return {
        "schema_version": 1,
        "kind": "gaussian_editor_recipe",
        "exported_at_unix": time.time(),
        "source_task_id": status.get("task_id"),
        "source_version": version,
        "coordinate_frame": {
            "epsg": epsg,
            "origin": origin,
            "axes": list(geo.get("axes", [1, 2, 3])) if geo else [1, 2, 3],
        },
        "rules": copy.deepcopy(snapshot.get("rules", [])),
        "transform": copy.deepcopy(snapshot.get("transform")),
    }


def apply_editor_recipe_to_status(
    recipe: dict[str, Any],
    target_status: dict[str, Any],
    *,
    check_points: list[dict[str, Any]] | None = None,
    max_residual_m: float = 0.5,
    allow_unverified: bool = False,
) -> dict[str, Any]:
    """Map portable editor rules onto a new editor task while stripping non-portable LOD/decimation state."""
    if recipe.get("schema_version") != 1 or recipe.get("kind") != "gaussian_editor_recipe":
        raise ValueError("不支持的编辑配方格式或版本")

    frame = recipe.get("coordinate_frame") or {}
    old_epsg = str(frame.get("epsg") or "")
    old_origin = frame.get("origin")

    hist = target_status.get("history", [])
    cursor = target_status.get("history_cursor", len(hist) - 1)
    current_state = copy.deepcopy(hist[cursor]["state"]) if (isinstance(cursor, int) and 0 <= cursor < len(hist)) else {}
    target_geo = current_state.get("geography") if isinstance(current_state.get("geography"), dict) else None
    target_meta = target_status.get("coordinate_metadata") if isinstance(target_status.get("coordinate_metadata"), dict) else None
    new_epsg = str((target_geo.get("source_epsg") if target_geo else None) or (target_meta.get("epsg") if target_meta else "") or "")
    new_origin = target_geo.get("projected_origin") if target_geo and isinstance(target_geo.get("projected_origin"), list) else None
    if new_origin is None and target_meta and isinstance(target_meta.get("offset"), list) and all(v is not None for v in target_meta["offset"]):
        new_origin = [float(v) for v in target_meta["offset"]]

    has_crs = (
        bool(old_epsg)
        and bool(new_epsg)
        and isinstance(old_origin, list)
        and len(old_origin) == 3
        and isinstance(new_origin, list)
        and len(new_origin) == 3
    )
    transformer = None
    alignment_mode = "unverified_local"
    if has_crs:
        _projected_unit_factor(old_epsg)
        _projected_unit_factor(new_epsg)
        if old_epsg == new_epsg:
            alignment_mode = "same_epsg_translation"
        else:
            transformer = Transformer.from_crs(CRS.from_epsg(int(old_epsg)), CRS.from_epsg(int(new_epsg)), always_xy=True)
            alignment_mode = f"reproject_{old_epsg}_to_{new_epsg}"
    elif not allow_unverified:
        raise ValueError("新旧编辑任务缺少可验证的 EPSG/投影原点；如需仅叠加预览，请显式开启 allow_unverified")

    residual_report = _evaluate_checkpoints(
        check_points, old_epsg, old_origin if has_crs else None, new_epsg, new_origin if has_crs else None, max_residual_m,
    )
    if residual_report["checked"] and not residual_report["passed"]:
        raise ValueError(residual_report["reason"] or "检查点残差超限")

    dz = (old_origin[2] - new_origin[2]) if has_crs else 0.0
    mapped_rules: list[dict[str, Any]] = []
    for rule in recipe.get("rules", []):
        copied = copy.deepcopy(rule)
        rtype = copied.get("type")
        if has_crs:
            if old_epsg != new_epsg and rtype in {"sphere", "box"}:
                raise ValueError(
                    "跨坐标系重投影暂不支持自动映射 sphere/box 三维体裁剪规则（尺度与旋转会失真），请先转为多边形边界或在同一坐标系下复核"
                )
            if rtype == "polygon":
                copied["points"] = [
                    _map_xy_point(pt, old_epsg, old_origin, new_epsg, new_origin, transformer)
                    for pt in copied.get("points", [])
                ]
            elif rtype in {"sphere", "box"} and isinstance(copied.get("center"), list) and len(copied["center"]) == 3:
                cx, cy = _map_xy_point(copied["center"][:2], old_epsg, old_origin, new_epsg, new_origin, transformer)
                copied["center"] = [cx, cy, _finite_float(copied["center"][2], "center[2]") + dz]
        mapped_rules.append(copied)

    # Preserve target task's own selected_lods & geography; never import stale decimation version
    next_state = {
        **current_state,
        "rules": mapped_rules,
    }
    next_state.pop("decimation", None)

    checkpoints_verified = bool(residual_report["checked"] and residual_report["passed"])
    return {
        "state": next_state,
        "alignment": {
            "mode": alignment_mode,
            "crs_mapped": has_crs,
            "checkpoints_verified": checkpoints_verified,
            "verified": has_crs and (residual_report["passed"] is not False),
            "old_epsg": old_epsg,
            "new_epsg": new_epsg,
            "checkpoints": residual_report,
        },
    }
