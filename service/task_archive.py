"""Lightweight archive helpers for preserving task boundaries, metadata, and previews.

Milestone M1: decouple lightweight historical archives (rules, model roles, coordinate
frames, compact point previews, and result manifests) from multi-GB heavy payloads
(`input/`, `results/`, `merged/`) so archived tasks stay inspectable when heavy files
are absent or released.
"""

from __future__ import annotations

from hashlib import file_digest
import json
from pathlib import Path
import struct
import time
from typing import Any, Callable
import uuid

from service.ply_coordinates import read_model_coordinates, read_ply_coordinates
from service.storage import read_status

ARCHIVE_DIR_NAME = "archive"
MERGE_ARCHIVE_FILE = "merge-archive.json"
EDITOR_ARCHIVE_FILE = "editor-archive.json"
PENDING_RELEASE_FILE = "pending-release.json"


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{time.time_ns()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _read_json_if_exists(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for child in path.rglob("*"):
        if child.is_file():
            try:
                total += child.stat().st_size
            except OSError:
                continue
    return total


def _write_points_bin(path: Path, points: list[list[float]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = bytearray(len(points) * 12)
    offset = 0
    for pt in points:
        struct.pack_into("<3f", buf, offset, float(pt[0]), float(pt[1]), float(pt[2]))
        offset += 12
    tmp = path.with_name(f".{path.name}.{time.time_ns()}.tmp")
    tmp.write_bytes(buf)
    tmp.replace(path)
    return len(points)


def _read_points_bin(path: Path) -> list[list[float]] | None:
    if not path.is_file():
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if len(raw) % 12 != 0:
        return None
    count = len(raw) // 12
    return [list(struct.unpack_from("<3f", raw, i * 12)) for i in range(count)]


# ---------------------------------------------------------------------------
# Merge task lightweight archive
# ---------------------------------------------------------------------------


def read_merge_archive(directory: Path) -> dict[str, Any] | None:
    return _read_json_if_exists(directory / ARCHIVE_DIR_NAME / MERGE_ARCHIVE_FILE)


def load_archived_merge_preview(directory: Path) -> dict[str, Any] | None:
    archive = read_merge_archive(directory)
    if not archive:
        return None
    preview_entries = archive.get("preview_models")
    if not isinstance(preview_entries, list) or not preview_entries:
        return None
    models: list[list[list[float]]] = []
    for entry in preview_entries:
        rel = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(rel, str):
            return None
        pts = _read_points_bin(directory / rel)
        if pts is None:
            return None
        models.append(pts)
    return {"models": models, "from_archive": True}


def _collect_merge_batches(directory: Path) -> list[dict[str, Any]]:
    root = directory / "merged"
    if not root.is_dir():
        return []
    batches: list[dict[str, Any]] = []
    for batch in sorted(root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        manifest_path = batch / "merge-manifest.json"
        if not batch.is_dir() or not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        batches.append({
            "batch_name": batch.name,
            "mtime_unix": batch.stat().st_mtime,
            "manifest": manifest,
        })
    return batches


def save_merge_preview_samples(
    directory: Path,
    status: dict[str, Any],
    models_points: list[list[list[float]]],
) -> dict[str, Any]:
    """Persist sampled preview points and copy merge batch manifests into `archive/`."""
    archive_dir = directory / ARCHIVE_DIR_NAME
    existing = read_merge_archive(directory) or {}
    preview_models: list[dict[str, Any]] = []
    for idx, pts in enumerate(models_points):
        rel_path = f"{ARCHIVE_DIR_NAME}/preview-model-{idx}.bin"
        count = _write_points_bin(directory / rel_path, pts)
        model_meta = status["models"][idx] if idx < len(status.get("models", [])) else {}
        preview_models.append({
            "model_index": idx,
            "role_id": model_meta.get("role_id") or f"model-{idx}",
            "name": model_meta.get("name", f"模型 {idx + 1}"),
            "point_count": count,
            "path": rel_path,
        })

    # Merge newly found batch manifests with previously archived batches (never drop archived ones)
    by_batch: dict[str, dict[str, Any]] = {
        item["batch_name"]: item
        for item in existing.get("batches", [])
        if isinstance(item, dict) and isinstance(item.get("batch_name"), str)
    }
    for item in _collect_merge_batches(directory):
        by_batch[item["batch_name"]] = item
    batches = sorted(by_batch.values(), key=lambda x: x.get("mtime_unix", 0), reverse=True)

    target_idx = status.get("target_model", 0)
    target_model = status["models"][target_idx] if 0 <= target_idx < len(status.get("models", [])) else {}
    payload: dict[str, Any] = {
        "schema_version": 1,
        "kind": "gaussian_merge",
        "task_id": status.get("task_id"),
        "archived_at_unix": time.time(),
        "target_model": target_idx,
        "scene_origin": status.get("scene_origin", target_model.get("offset")),
        "scene_epsg": status.get("scene_epsg", target_model.get("epsg")),
        "axes": status.get("axes"),
        "regions": status.get("regions", []),
        "models": [
            {
                "model_index": idx,
                "role_id": m.get("role_id") or f"model-{idx}",
                "name": m.get("name"),
                "epsg": m.get("epsg"),
                "offset": m.get("offset"),
                "axes": m.get("axes", status.get("axes")),
                "unit": m.get("unit", "m"),
                "scale": m.get("scale", 1),
                "correction": m.get("correction"),
                "rotation": m.get("rotation"),
                "registration_matrix": m.get("registration_matrix"),
                "lod_count": len(m.get("lods", [])),
            }
            for idx, m in enumerate(status.get("models", []))
        ],
        "preview_models": preview_models,
        "batches": batches,
    }
    _write_json_atomic(archive_dir / MERGE_ARCHIVE_FILE, payload)
    return payload


def normalize_uuid_str(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        return str(uuid.UUID(text))
    except ValueError:
        return text.lower()


def ensure_merge_archive(
    directory: Path,
    status: dict[str, Any],
    sample_fn: Callable[[Path, dict[str, Any], int | None], dict[str, Any]],
) -> dict[str, Any]:
    """Build or refresh lightweight archive for a merge task; never overwrite a valid archive with empty samples."""
    existing = read_merge_archive(directory)
    expected_models = len(status.get("models", []))
    models_points: list[list[list[float]]] | None = None
    sample_error: Exception | None = None
    try:
        sampled = sample_fn(directory, status, None)
        if isinstance(sampled.get("models"), list) and len(sampled["models"]) == expected_models:
            models_points = sampled["models"]
        else:
            sample_error = ValueError("采样预览模型数量与任务模型数量不匹配")
    except Exception as error:
        sample_error = error

    if models_points is None:
        cached = load_archived_merge_preview(directory) if existing else None
        if cached and len(cached.get("models", [])) == expected_models:
            models_points = cached["models"]
        else:
            raise ValueError(f"无法固化合并轻预览：{sample_error or '源模型不可读且无已有有效轻预览'}")

    return save_merge_preview_samples(directory, status, models_points)


def refresh_merge_archive_manifests(directory: Path, status: dict[str, Any]) -> dict[str, Any] | None:
    """Incrementally copy any new batch manifests into `archive/merge-archive.json` without resampling previews."""
    existing = read_merge_archive(directory)
    if not existing:
        return None
    by_batch: dict[str, dict[str, Any]] = {
        item["batch_name"]: item
        for item in existing.get("batches", [])
        if isinstance(item, dict) and isinstance(item.get("batch_name"), str)
    }
    for item in _collect_merge_batches(directory):
        by_batch[item["batch_name"]] = item
    existing["batches"] = sorted(by_batch.values(), key=lambda x: x.get("mtime_unix", 0), reverse=True)
    existing["archived_at_unix"] = time.time()
    _write_json_atomic(directory / ARCHIVE_DIR_NAME / MERGE_ARCHIVE_FILE, existing)
    return existing


def _storage_summary(directory: Path, kind: str, status: dict[str, Any]) -> tuple[int, str]:
    targets = _scope_targets(directory, kind, status=status)
    total = 0
    for info in targets.values():
        for file_path in info["files"]:
            try:
                if not file_path.is_symlink():
                    total += file_path.stat().st_size
            except OSError:
                continue
    if total == 0:
        return 0, "released"
    if status.get("last_release_at_unix"):
        return total, "partial"
    return total, "active"


def compute_merge_capabilities(
    directory: Path,
    status: dict[str, Any],
    completed_levels: list[dict[str, Any]],
    resolve_lod: Callable[[Path, dict[str, Any]], Path | None] | None = None,
) -> dict[str, Any]:
    def _lod_exists(lod: dict[str, Any]) -> bool:
        if resolve_lod is not None:
            try:
                p = resolve_lod(directory, lod)
                return bool(p and p.is_file())
            except Exception:
                return False
        return bool(isinstance(lod.get("path"), str) and (directory / lod["path"]).is_file())

    models = status.get("models", [])
    level_count = int(status.get("level_count") or (len(models[0].get("lods", [])) if models else 0))
    runnable_levels = [
        level
        for level in range(level_count)
        if models and all(
            level < len(m.get("lods", [])) and _lod_exists(m["lods"][level])
            for m in models
        )
    ]
    all_inputs_present = bool(models) and level_count > 0 and len(runnable_levels) == level_count
    any_gaussian_present = any(
        (m.get("stream_path") and (directory / m["stream_path"]).is_file())
        or any(_lod_exists(lod) for lod in m.get("lods", []))
        for m in models
    )
    archive = read_merge_archive(directory)
    archive_preview_ok = bool(
        archive
        and isinstance(archive.get("preview_models"), list)
        and len(archive["preview_models"]) == len(models)
        and all(
            isinstance(item, dict)
            and isinstance(item.get("path"), str)
            and (directory / item["path"]).is_file()
            for item in archive["preview_models"]
        )
    )
    coarsest_inputs_present = bool(models) and all(
        (m.get("stream_path") and (directory / m["stream_path"]).is_file())
        or (bool(m.get("lods")) and _lod_exists(m["lods"][-1]))
        for m in models
    )
    reclaimable_bytes, storage_state = _storage_summary(directory, "gaussian_merge", status)
    return {
        "can_view_bounds": bool(archive_preview_ok or coarsest_inputs_present),
        "can_view_gaussian": bool(any_gaussian_present),
        "can_download_result": bool(completed_levels),
        "can_rerun": bool(all_inputs_present),
        "runnable_levels": runnable_levels,
        "can_reattach_source": True,
        "archive_ready": bool(archive_preview_ok),
        "reclaimable_bytes": reclaimable_bytes,
        "storage_state": storage_state,
    }


# ---------------------------------------------------------------------------
# Editor task lightweight archive
# ---------------------------------------------------------------------------


def read_editor_archive(directory: Path) -> dict[str, Any] | None:
    return _read_json_if_exists(directory / ARCHIVE_DIR_NAME / EDITOR_ARCHIVE_FILE)


def _coordinate_note(coordinate_mode: str, format_name: str) -> str:
    note = {
        "source": "PLY 沿用处理输入的坐标注释；若头文件中没有地理信息，本成果也不提供地理定位。高程基准未自动转换。",
        "embedded": "PLY 头文件已写入编辑后的 EPSG 与投影原点；高程基准未自动转换。",
        "manifest": "坐标框架无法无损写入 PLY 简单注释，PLY 已移除旧地理注释；请随成果保留本说明。",
        "legacy": "旧版成果的坐标写出方式未核验，请核对 PLY 头文件和本说明。",
    }.get(coordinate_mode, "旧版成果的坐标写出方式未核验，请核对 PLY 头文件和本说明。")
    if format_name != "ply":
        note += " 转换格式可能不保留坐标注释，请以本说明中的坐标框架为准。"
    return note


def ensure_editor_archive(
    directory: Path,
    status: dict[str, Any],
    available_levels: list[int],
    level_counts: list[int] | None = None,
    coordinate_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Snapshot editor levels, coordinate metadata, and version result manifests."""
    existing = read_editor_archive(directory) or {}
    manifests: dict[str, dict[str, Any]] = dict(existing.get("version_manifests", {}))

    task_id = status.get("task_id")
    for group in status.get("versions", []):
        version = group.get("version")
        snapshot = group.get("state")
        if snapshot is None:
            cursor = group.get("history_cursor", -1)
            history = status.get("history", [])
            if isinstance(cursor, int) and 0 <= cursor < len(history):
                snapshot = history[cursor].get("state")
        for result in group.get("levels", []):
            level = result.get("level")
            coordinate_mode = result.get("coordinate_mode", "legacy")
            source_lod = (
                next((item for item in status.get("lods", []) if item.get("level") == level), None)
                if status.get("input_kind") == "lod_group"
                else None
            )
            source_name = source_lod["name"] if source_lod else status.get("filename")
            source_format = source_lod["format"] if source_lod else status.get("format")
            source_hints = coordinate_metadata
            if source_lod:
                lod_path = directory / source_lod["path"]
                if lod_path.is_file():
                    try:
                        source_hints = read_model_coordinates(lod_path)
                    except Exception:
                        pass

            ply_path = directory / result["path"]
            ply_hints = None
            if ply_path.is_file():
                try:
                    ply_hints = read_ply_coordinates(ply_path)
                except Exception:
                    ply_hints = None

            base_key = f"{version}:{level}:ply"
            prev_ply = manifests.get(base_key, {})
            manifests[base_key] = {
                "task_id": task_id,
                "version": version,
                "source_name": source_name,
                "source_format": source_format,
                "source_coordinate_hints": source_hints or prev_ply.get("source_coordinate_hints"),
                "level": level,
                "source_gaussians": result.get("source_count"),
                "result_gaussians": result.get("count"),
                "result_format": "ply",
                "edit_state": snapshot,
                "coordinate_mode": coordinate_mode,
                "result_ply_coordinate_hints": ply_hints or prev_ply.get("result_ply_coordinate_hints"),
                "coordinate_note": _coordinate_note(coordinate_mode, "ply"),
            }

            for exp in status.get("exports", []):
                if exp.get("version") != version or exp.get("level") != level:
                    continue
                fmt = exp.get("format")
                if fmt not in {"compressed_ply", "sog"}:
                    continue
                exp_key = f"{version}:{level}:{fmt}"
                prev_exp = manifests.get(exp_key, {})
                exp_path = directory / exp["path"]
                sha256 = prev_exp.get("result_file_sha256")
                size_bytes = prev_exp.get("result_file_bytes")
                if exp_path.is_file():
                    try:
                        with exp_path.open("rb") as stream:
                            sha256 = file_digest(stream, "sha256").hexdigest()
                        size_bytes = exp_path.stat().st_size
                    except OSError:
                        pass
                manifests[exp_key] = {
                    **manifests[base_key],
                    "result_format": fmt,
                    "coordinate_note": _coordinate_note(coordinate_mode, fmt),
                    "result_file_sha256": sha256,
                    "result_file_bytes": size_bytes,
                }

    payload: dict[str, Any] = {
        "schema_version": 1,
        "kind": "gaussian_editor",
        "task_id": task_id,
        "archived_at_unix": time.time(),
        "available_levels": available_levels or existing.get("available_levels", []),
        "level_counts": level_counts if level_counts is not None else existing.get("level_counts"),
        "coordinate_metadata": coordinate_metadata or existing.get("coordinate_metadata") or status.get("coordinate_metadata"),
        "version_manifests": manifests,
    }
    _write_json_atomic(directory / ARCHIVE_DIR_NAME / EDITOR_ARCHIVE_FILE, payload)
    return payload


def compute_editor_capabilities(
    directory: Path,
    status: dict[str, Any],
) -> dict[str, Any]:
    preview_ok = status.get("status") == "ready" and (directory / "preview" / "model-points.bin").is_file()
    if status.get("input_kind") == "lod_group":
        lods = status.get("lods", [])
        source_ok = bool(lods) and all((directory / item["path"]).is_file() for item in lods)
        any_gaussian = any((directory / item["path"]).is_file() for item in lods)
    else:
        entry = status.get("dataset_entrypoint")
        source_ok = bool(entry and (directory / entry).is_file())
        gpath = status.get("gaussian_path")
        any_gaussian = bool((gpath and (directory / gpath).is_file()) or source_ok)

    any_result = any(
        (directory / item["path"]).is_file()
        for group in status.get("versions", [])
        for item in group.get("levels", [])
        if isinstance(item.get("path"), str)
    ) or any(
        (directory / item["path"]).is_file()
        for item in status.get("exports", [])
        if isinstance(item.get("path"), str)
    )
    archive = read_editor_archive(directory)
    reclaimable_bytes, storage_state = _storage_summary(directory, "gaussian_editor", status)
    return {
        "can_view_bounds": bool(preview_ok),
        "can_view_gaussian": bool(any_gaussian),
        "can_download_result": bool(any_result),
        "can_rerun": bool(source_ok),
        "can_reattach_source": True,
        "archive_ready": bool(archive and preview_ok),
        "reclaimable_bytes": reclaimable_bytes,
        "storage_state": storage_state,
    }


# ---------------------------------------------------------------------------
# Read-only runtime inventory (includes orphan directories without status.json)
# ---------------------------------------------------------------------------


def inventory_runtime_tasks(
    runtime_root: Path,
    *,
    resolve_merge_lod: Callable[[Path, dict[str, Any]], Path | None] | None = None,
    principal_key_id: str | None = None,
    is_admin: bool = True,
) -> dict[str, Any]:
    """Read-only inventory of editor and merge task directories and orphan folders."""
    editor_items: list[dict[str, Any]] = []
    merge_items: list[dict[str, Any]] = []
    orphans: list[dict[str, Any]] = []

    def _allowed(status: dict[str, Any]) -> bool:
        if is_admin:
            return True
        owner = status.get("owner_id")
        return bool(principal_key_id and owner == principal_key_id)

    editor_root = runtime_root / "gaussian-editor-tasks"
    if editor_root.is_dir():
        for entry in sorted(editor_root.iterdir()):
            if not entry.is_dir():
                continue
            status_path = entry / "status.json"
            if not status_path.is_file():
                if is_admin:
                    orphans.append({
                        "kind": "gaussian_editor",
                        "directory_name": entry.name,
                        "total_bytes": _dir_size_bytes(entry),
                        "reason": "缺少 status.json，需人工核查",
                    })
                continue
            try:
                status = read_status(entry)
            except Exception as error:
                if is_admin:
                    orphans.append({
                        "kind": "gaussian_editor",
                        "directory_name": entry.name,
                        "total_bytes": _dir_size_bytes(entry),
                        "reason": f"status.json 读取失败：{error}",
                    })
                continue
            if not _allowed(status):
                continue
            editor_items.append({
                "task_id": status.get("task_id", entry.name),
                "filename": status.get("filename"),
                "workspace_id": status.get("workspace_id"),
                "status": status.get("status"),
                "input_bytes": _dir_size_bytes(entry / "input"),
                "dataset_bytes": _dir_size_bytes(entry / "datasets"),
                "computed_bytes": _dir_size_bytes(entry / "computed"),
                "result_bytes": _dir_size_bytes(entry / "results"),
                "preview_bytes": _dir_size_bytes(entry / "preview"),
                "archive_bytes": _dir_size_bytes(entry / ARCHIVE_DIR_NAME),
                "capabilities": compute_editor_capabilities(entry, status),
            })

    merge_root = runtime_root / "gaussian-merge-tasks"
    if merge_root.is_dir():
        for entry in sorted(merge_root.iterdir()):
            if not entry.is_dir():
                continue
            status_path = entry / "status.json"
            if not status_path.is_file():
                if is_admin:
                    orphans.append({
                        "kind": "gaussian_merge",
                        "directory_name": entry.name,
                        "total_bytes": _dir_size_bytes(entry),
                        "reason": "缺少 status.json，需人工核查",
                    })
                continue
            try:
                status = read_status(entry)
            except Exception as error:
                if is_admin:
                    orphans.append({
                        "kind": "gaussian_merge",
                        "directory_name": entry.name,
                        "total_bytes": _dir_size_bytes(entry),
                        "reason": f"status.json 读取失败：{error}",
                    })
                continue
            if not _allowed(status):
                continue
            completed = [
                item
                for item in status.get("merged_lods", [])
                if isinstance(item.get("path"), str) and (entry / item["path"]).is_file()
            ]
            merge_items.append({
                "task_id": status.get("task_id", entry.name),
                "workspace_id": status.get("workspace_id"),
                "merge_status": status.get("merge_status"),
                "model_count": len(status.get("models", [])),
                "input_bytes": _dir_size_bytes(entry / "input"),
                "projected_bytes": _dir_size_bytes(entry / "projected"),
                "merged_bytes": _dir_size_bytes(entry / "merged"),
                "preview_bytes": _dir_size_bytes(entry / "preview"),
                "archive_bytes": _dir_size_bytes(entry / ARCHIVE_DIR_NAME),
                "capabilities": compute_merge_capabilities(entry, status, completed, resolve_lod=resolve_merge_lod),
            })

    return {
        "editor_tasks": editor_items,
        "merge_tasks": merge_items,
        "orphan_directories": orphans,
    }


# ---------------------------------------------------------------------------
# Milestone M2: Verified per-scope heavy payload release (no silent rmtree)
# ---------------------------------------------------------------------------

VALID_RELEASE_SCOPES = ("input", "derived", "results")


def _safe_collect_files(task_dir: Path, roots: list[Path], exclude_rel: set[str] | None = None) -> list[Path]:
    """Collect concrete files strictly inside `task_dir` without following symlinks."""
    resolved_task = task_dir.resolve()
    excluded = exclude_rel or set()
    collected: list[Path] = []
    seen: set[str] = set()

    def walk(path: Path) -> None:
        if not path.exists() and not path.is_symlink():
            return
        if path.is_symlink():
            rel = path.relative_to(task_dir).as_posix()
            if rel not in excluded and rel not in seen:
                seen.add(rel)
                collected.append(path)
            return
        try:
            resolved = path.resolve()
        except OSError:
            return
        if not resolved.is_relative_to(resolved_task):
            return
        if path.is_file():
            rel = path.relative_to(task_dir).as_posix()
            if rel in excluded or rel in seen:
                return
            seen.add(rel)
            collected.append(path)
            return
        if path.is_dir():
            try:
                children = sorted(path.iterdir(), key=lambda p: p.name)
            except OSError:
                return
            for child in children:
                walk(child)

    for root in roots:
        walk(root)
    return collected


def _scope_targets(task_dir: Path, kind: str, status: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    if kind == "gaussian_merge":
        # Never release active projected/*.projected.ply still referenced by status["models"][*]["lods"]
        active_projected: set[str] = set()
        if status:
            for model in status.get("models", []):
                for lod in model.get("lods", []):
                    p = lod.get("path")
                    if isinstance(p, str) and p.startswith("projected/"):
                        active_projected.add(p.replace("\\", "/"))
        return {
            "input": {
                "label": "任务内上传的模型副本",
                "files": _safe_collect_files(task_dir, [task_dir / "input"]),
                "keeps": ["裁剪边界", "模型参数与轻预览"],
                "loses": ["任务内的上传副本（重跑时重新选择即可）"],
                "warning": "不会删除您本地的原始文件，仅清理上传到任务目录的副本。",
            },
            "derived": {
                "label": "临时解码与投影缓存",
                "files": _safe_collect_files(
                    task_dir,
                    [task_dir / "preview", task_dir / "projected"],
                    exclude_rel=active_projected,
                ),
                "keeps": ["轻预览", "当前使用的投影与合并成果"],
                "loses": ["临时缓存（需要时会自动重新生成）"],
                "warning": None,
            },
            "results": {
                "label": "合并成果文件",
                "files": _safe_collect_files(task_dir, [task_dir / "merged"]),
                "keeps": ["裁剪边界", "参数与轻预览"],
                "loses": ["已生成的合并 PLY（需要时可重新运行生成）"],
                "warning": "删除后无法直接下载，如需使用可重新运行生成。",
            },
        }
    if kind == "gaussian_editor":
        return {
            "input": {
                "label": "任务内上传的模型副本",
                "files": _safe_collect_files(task_dir, [task_dir / "input", task_dir / "datasets"]),
                "keeps": ["裁剪边界", "编辑历史与轻预览"],
                "loses": ["任务内的上传副本（重跑时重新选择即可）"],
                "warning": "不会删除您本地的原始文件，仅清理上传到任务目录的副本。",
            },
            "derived": {
                "label": "中间派生与解码缓存",
                "files": _safe_collect_files(task_dir, [task_dir / "computed", task_dir / "derived"]),
                "keeps": ["轻预览", "裁剪边界与编辑成果"],
                "loses": ["中间缓存（需要时可重新生成）"],
                "warning": None,
            },
            "results": {
                "label": "编辑成果与导出文件",
                "files": _safe_collect_files(task_dir, [task_dir / "results", task_dir / "exports"]),
                "keeps": ["裁剪边界", "编辑记录与轻预览"],
                "loses": ["已生成的编辑成果文件（需要时可重新运行生成）"],
                "warning": "删除后无法直接下载，如需使用可重新运行生成。",
            },
        }
    raise ValueError(f"Unsupported task kind: {kind}")


def _read_pending_release(task_dir: Path) -> list[dict[str, Any]]:
    data = _read_json_if_exists(task_dir / ARCHIVE_DIR_NAME / PENDING_RELEASE_FILE)
    items = data.get("files") if isinstance(data, dict) else None
    return [item for item in items if isinstance(item, dict) and isinstance(item.get("path"), str)] if isinstance(items, list) else []


def _write_pending_release(task_dir: Path, pending: list[dict[str, Any]]) -> None:
    target = task_dir / ARCHIVE_DIR_NAME / PENDING_RELEASE_FILE
    if not pending:
        try:
            if target.is_file():
                target.unlink()
        except OSError:
            pass
        return
    _write_json_atomic(target, {"updated_at_unix": time.time(), "files": pending})


def build_release_plan(
    task_dir: Path,
    kind: str,
    capabilities: dict[str, Any],
    busy: bool,
    busy_reason: str | None = None,
    status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a read-only dry-run plan showing exact files, bytes, and capability impact per scope."""
    targets = _scope_targets(task_dir, kind, status=status)
    scopes: list[dict[str, Any]] = []
    total_reclaimable = 0
    for key in VALID_RELEASE_SCOPES:
        info = targets[key]
        files: list[Path] = info["files"]
        size_bytes = 0
        sample: list[dict[str, Any]] = []
        for idx, file_path in enumerate(files):
            try:
                sz = 0 if file_path.is_symlink() else file_path.stat().st_size
            except OSError:
                sz = 0
            size_bytes += sz
            if idx < 20:
                sample.append({
                    "path": file_path.relative_to(task_dir).as_posix(),
                    "bytes": sz,
                })
        total_reclaimable += size_bytes
        scopes.append({
            "key": key,
            "label": info["label"],
            "file_count": len(files),
            "bytes": size_bytes,
            "files_sample": sample,
            "keeps": info["keeps"],
            "loses": info["loses"],
            "warning": info["warning"],
            "requires_result_confirmation": key == "results" and len(files) > 0,
        })
    return {
        "kind": kind,
        "busy": busy,
        "busy_reason": busy_reason,
        "archive_ready": bool(capabilities.get("archive_ready")),
        "capabilities": capabilities,
        "total_reclaimable_bytes": total_reclaimable,
        "scopes": scopes,
        "pending_cleanup": _read_pending_release(task_dir),
    }


def verify_external_copies(
    task_dir: Path,
    result_files: list[Path],
    verifications: list[dict[str, str]],
    exclude_paths: set[Path] | None = None,
) -> list[str]:
    """Verify every result file matches an external copy strictly OUTSIDE `task_dir` by size and SHA-256."""
    resolved_task = task_dir.resolve()
    excluded = exclude_paths or set()
    mapping = {
        item.get("relative_path", "").replace("\\", "/"): item.get("external_path", "")
        for item in verifications
        if isinstance(item, dict)
    }
    errors: list[str] = []
    for src in result_files:
        if src.is_symlink():
            continue
        rel = src.relative_to(task_dir).as_posix()
        ext_raw = mapping.get(rel)
        if not ext_raw:
            errors.append(f"缺少外部副本核验路径：{rel}")
            continue
        ext_path = Path(ext_raw)
        if not ext_path.is_file():
            errors.append(f"外部副本不存在：{ext_raw}")
            continue
        try:
            ext_resolved = ext_path.resolve()
        except OSError as error:
            errors.append(f"无法解析外部副本路径（{rel}）：{error}")
            continue
        if ext_resolved.is_relative_to(resolved_task):
            errors.append(f"外部副本必须位于任务目录之外：{ext_raw}")
            continue
        if ext_resolved in excluded:
            errors.append(f"外部副本不能指向本次待删除文件：{ext_raw}")
            continue
        try:
            if ext_resolved.stat().st_size != src.stat().st_size:
                errors.append(f"外部副本字节数不匹配：{rel}")
                continue
            with src.open("rb") as s_stream, ext_resolved.open("rb") as e_stream:
                if file_digest(s_stream, "sha256").hexdigest() != file_digest(e_stream, "sha256").hexdigest():
                    errors.append(f"外部副本 SHA-256 不匹配：{rel}")
        except OSError as error:
            errors.append(f"读取外部副本失败（{rel}）：{error}")
    return errors


def _is_result_path(kind: str, rel: str) -> bool:
    if kind == "gaussian_merge":
        return rel.startswith("merged/")
    return rel.startswith("results/") or rel.startswith("exports/")


def collect_effective_release_targets(
    task_dir: Path,
    kind: str,
    scopes: list[str],
    status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute the full set of files to delete (including matching pending retries) before guards run."""
    targets = _scope_targets(task_dir, kind, status=status)
    selected_scopes = list(dict.fromkeys(scopes))
    to_delete: list[tuple[str, Path]] = []
    seen_rel: set[str] = set()

    for item in _read_pending_release(task_dir):
        rel = item["path"]
        p = task_dir / rel
        if not (p.exists() or p.is_symlink()) or rel in seen_rel:
            continue
        # Identity check: only retry if file size & mtime_ns still match the failed record
        if not p.is_symlink():
            try:
                st = p.stat()
            except OSError:
                continue
            if item.get("bytes") is not None and st.st_size != item["bytes"]:
                continue
            if item.get("mtime_ns") is not None and st.st_mtime_ns != item["mtime_ns"]:
                continue
        seen_rel.add(rel)
        effective_scope = "results" if _is_result_path(kind, rel) else item.get("scope", "pending")
        to_delete.append((effective_scope, p))

    for scope in selected_scopes:
        for f in targets[scope]["files"]:
            rel = f.relative_to(task_dir).as_posix()
            if rel not in seen_rel:
                seen_rel.add(rel)
                to_delete.append((scope, f))

    result_files = [p for scope, p in to_delete if scope == "results" or _is_result_path(kind, p.relative_to(task_dir).as_posix())]
    return {
        "selected_scopes": selected_scopes,
        "to_delete": to_delete,
        "result_files": result_files,
        "touches_results": len(result_files) > 0,
    }


def _prune_empty_dirs(task_dir: Path, roots: list[Path]) -> None:
    resolved_task = task_dir.resolve()
    for root in roots:
        if not root.exists() or root.is_symlink() or not root.is_dir():
            continue
        if not root.resolve().is_relative_to(resolved_task):
            continue
        dirs = [p for p in root.rglob("*") if p.is_dir() and not p.is_symlink()]
        dirs.sort(key=lambda p: len(p.parts), reverse=True)
        dirs.append(root)
        for d in dirs:
            try:
                if not any(d.iterdir()):
                    d.rmdir()
            except OSError:
                continue


def execute_task_release(
    task_dir: Path,
    kind: str,
    scopes: list[str],
    *,
    confirm_discard_results: bool = False,
    external_verifications: list[dict[str, str]] | None = None,
    status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Delete concrete files in requested scopes with real byte accounting and lock tracking."""
    invalid = [s for s in scopes if s not in VALID_RELEASE_SCOPES]
    if invalid:
        raise ValueError(f"无效的释放范围：{', '.join(invalid)}")

    effective = collect_effective_release_targets(task_dir, kind, scopes, status=status)
    selected_scopes: list[str] = effective["selected_scopes"]
    to_delete: list[tuple[str, Path]] = effective["to_delete"]
    result_files: list[Path] = effective["result_files"]

    if result_files and not confirm_discard_results:
        if not external_verifications:
            raise ValueError("释放正式成果前，请提供外部副本核验路径或显式勾选确认放弃成果")
        all_pending_resolved = {p.resolve() for _, p in to_delete if not p.is_symlink()}
        verify_errors = verify_external_copies(
            task_dir, result_files, external_verifications, exclude_paths=all_pending_resolved,
        )
        if verify_errors:
            raise ValueError("外部副本核验未通过：" + "；".join(verify_errors[:3]))

    prune_roots: list[Path] = []
    for scope in selected_scopes:
        if kind == "gaussian_merge":
            if scope == "results":
                prune_roots.append(task_dir / "merged")
            elif scope == "derived":
                prune_roots.extend([task_dir / "preview", task_dir / "projected"])
            else:
                prune_roots.append(task_dir / "input")
        else:
            if scope == "input":
                prune_roots.extend([task_dir / "input", task_dir / "datasets"])
            elif scope == "derived":
                prune_roots.extend([task_dir / "computed", task_dir / "derived"])
            elif scope == "results":
                prune_roots.extend([task_dir / "results", task_dir / "exports"])

    resolved_task = task_dir.resolve()
    freed_bytes = 0
    deleted_count = 0
    failed_files: list[dict[str, Any]] = []

    for scope, file_path in to_delete:
        rel = file_path.relative_to(task_dir).as_posix()
        if rel == "status.json" or rel.startswith(f"{ARCHIVE_DIR_NAME}/") or (kind == "gaussian_editor" and rel == "preview/model-points.bin"):
            continue
        if not file_path.is_symlink():
            try:
                if not file_path.resolve().is_relative_to(resolved_task):
                    continue
            except OSError:
                continue
        sz = 0
        mtime_ns = None
        if not file_path.is_symlink():
            try:
                st = file_path.stat()
                sz = st.st_size
                mtime_ns = st.st_mtime_ns
            except OSError:
                sz = 0
        try:
            file_path.unlink()
            freed_bytes += sz
            deleted_count += 1
        except OSError as error:
            failed_files.append({
                "scope": scope,
                "path": rel,
                "bytes": sz,
                "mtime_ns": mtime_ns,
                "error": str(error),
            })

    _write_pending_release(task_dir, failed_files)
    _prune_empty_dirs(task_dir, prune_roots)

    return {
        "scopes": selected_scopes,
        "deleted_files": deleted_count,
        "freed_bytes": freed_bytes,
        "pending_files": failed_files,
        "completed": len(failed_files) == 0,
    }


def find_downstream_merge_references(runtime_root: Path, editor_task_id: str) -> list[dict[str, Any]]:
    """Find merge tasks that hold active read-only `editor_ref` links to `editor_task_id`."""
    target_norm = normalize_uuid_str(editor_task_id)
    merge_root = runtime_root / "gaussian-merge-tasks"
    if not merge_root.is_dir():
        return []
    refs: list[dict[str, Any]] = []
    for entry in sorted(merge_root.iterdir()):
        if not entry.is_dir() or not (entry / "status.json").is_file():
            continue
        try:
            status = read_status(entry)
        except Exception:
            continue
        versions: set[str] = set()
        for model in status.get("models", []):
            for lod in model.get("lods", []):
                ed_ref = lod.get("editor_ref")
                if isinstance(ed_ref, dict) and normalize_uuid_str(ed_ref.get("editor_task_id")) == target_norm:
                    versions.add(str(ed_ref.get("version") or ""))
        if versions:
            refs.append({
                "merge_task_id": status.get("task_id", entry.name),
                "versions": sorted(versions),
            })
    return refs
