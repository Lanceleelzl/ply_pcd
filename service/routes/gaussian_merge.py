# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent Gaussian merge tasks; source PLYs remain available after encoding."""
from __future__ import annotations

from collections import OrderedDict
import asyncio
import hashlib
import threading
import hmac
import json
import math
import secrets
import shutil
import struct
import subprocess
import time
import uuid
from threading import Event
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pyproj import CRS, Transformer
from pyproj.exceptions import CRSError, ProjError

from service.auth import authorize_resource, current_principal
from service.dataset_formats import DatasetFormatError, probe_dataset, validate_streamed_sog_directory
from service.gaussian_lod import generate_lods_cpp
from service.gaussian_sog import encode_streamed_sog, parse_generate_options
from service.dataset_preparation import _safe_extract
from service.gaussian_merge import merge_level, read_layout, rotate_point, validate_regions, model_transform, scene_vector, file_vector, registration_components, apply_registration, sh_degree_from_fields
from service.merge_reprojection import projection, reproject_lod
from service.ply_coordinates import read_ply_coordinates
from service.boundary_recipe import apply_merge_recipe_to_status, export_merge_recipe
from service.merge_output_store import (
    OutputDirectoryGrants,
    check_directory_writable,
    collect_streamed_sog_manifest_files,
    create_exclusive_batch_dir,
    create_local_subdirectory,
    external_batch_info,
    is_external_logical_path,
    is_local_desktop_request,
    list_local_directories,
    record_batch_files,
    register_output_batch,
    registered_batch_files,
    resolve_output_path,
    split_external_logical_path,
)
from service.source_registry import SourceAccessError, SourceRegistry
from service.storage import read_status, workspace_id, write_status
from service.task_archive import (
    build_release_plan,
    collect_effective_release_targets,
    compute_merge_capabilities,
    ensure_merge_archive,
    execute_task_release,
    load_archived_merge_preview,
    read_merge_archive,
    refresh_merge_archive_manifests,
    save_merge_preview_samples,
)
from service.streaming_zip import directory_zip_metadata, stream_directory_zip
from service.uploads import save_upload_directory_with_sha256, save_upload_with_sha256


class _ProtectedMergeResponse(StreamingResponse):
    def __init__(self, *args, tasks: "MergeTasks", task_id: str, **kwargs):
        self.tasks = tasks
        self.task_id = task_id
        super().__init__(*args, **kwargs)

    async def __call__(self, scope, receive, send):
        with self.tasks.reading(self.task_id):
            await super().__call__(scope, receive, send)


class _ProtectedMergeFileResponse(FileResponse):
    def __init__(self, *args, tasks: "MergeTasks", task_id: str, **kwargs):
        self.tasks = tasks
        self.task_id = task_id
        super().__init__(*args, **kwargs)

    async def __call__(self, scope, receive, send):
        with self.tasks.reading(self.task_id):
            await super().__call__(scope, receive, send)


def validate_merged_levels(directory: Path, status: dict) -> list[dict]:
    levels = status.get("merged_lods", [])
    if not levels or [item["level"] for item in levels] != list(range(levels[0]["level"], levels[-1]["level"] + 1)):
        raise ValueError("流式生成要求已合并层级连续，且按精细到粗略排列")
    first = None
    previous_count = None
    for item in levels:
        try:
            path = resolve_output_path(directory, item["path"])
        except (OSError, ValueError) as error:
            raise ValueError(f"LOD {item['level']} 合并 PLY 路径无效：{error}") from error
        if not path.is_file():
            raise ValueError(f"LOD {item['level']} 合并 PLY 文件缺失")
        layout = read_layout(path)
        if layout.count != item["count"] or layout.count <= 0:
            raise ValueError(f"LOD {item['level']} 合并 PLY 点数不符")
        if first and (layout.fields != first.fields or layout.epsg != first.epsg or layout.offset != first.offset):
            raise ValueError("合并 PLY 层级间属性或地理原点不一致")
        if previous_count is not None and layout.count > previous_count:
            raise ValueError("合并 PLY 点数不符合精细到粗略顺序")
        first = first or layout
        previous_count = layout.count
    return levels


def matching_completed_levels(directory: Path, status: dict) -> list[dict]:
    """Find complete LOD files produced with the current merge inputs and rules."""
    root = directory / "merged"
    if not root.is_dir():
        return []
    target = status.get("target_model", 0)
    origin = status.get("scene_origin", status["models"][target]["offset"])
    epsg = status.get("scene_epsg", status["models"][target]["epsg"])
    levels: dict[int, dict] = {}
    for batch in sorted(root.iterdir(), key=lambda path: path.stat().st_mtime, reverse=True):
        manifest_path = batch / "merge-manifest.json"
        if not batch.is_dir() or not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (manifest.get("models") != status["models"] or
                    manifest.get("regions") != status["regions"] or
                    manifest.get("axes") != status["axes"] or
                    manifest.get("target_model") != target or
                    manifest.get("scene_origin") != origin or
                    manifest.get("source_epsg") != (epsg or None) or
                    manifest.get("output_sh_degree") != status.get("output_sh_degree")):
                continue
            for item in manifest["merged_lods"]:
                level = item["level"]
                if type(level) is not int or not 0 <= level < status["level_count"] or level in levels:
                    continue
                source = (directory / item["path"]).resolve()
                if not source.is_relative_to(root.resolve()) or not source.is_file():
                    continue
                layout = read_layout(source)
                if layout.count == item["count"] and layout.count > 0 and \
                        source.stat().st_size == layout.data_start + layout.count * layout.stride:
                    levels[level] = item
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            continue
    for item in status.get("merged_lods", []):
        try:
            level = item["level"]
            if type(level) is not int or not 0 <= level < status["level_count"]:
                continue
            source = resolve_output_path(directory, item["path"])
            if not source.is_file():
                continue
            layout = read_layout(source)
            if layout.count == item["count"] and layout.count > 0 and \
                    source.stat().st_size == layout.data_start + layout.count * layout.stride:
                levels[level] = item
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            continue
    return [levels[level] for level in sorted(levels)]


def restore_completed_merge(directory: Path, status: dict) -> bool:
    """Relink a complete, still matching result after a replacement run was cancelled."""
    root = directory / "merged"
    if not root.is_dir():
        return False
    target = status.get("target_model", 0)
    origin = status.get("scene_origin", status["models"][target]["offset"])
    epsg = status.get("scene_epsg", status["models"][target]["epsg"])
    batches = sorted(root.iterdir(), key=lambda path: path.stat().st_mtime, reverse=True)
    for batch in batches:
        manifest_path = batch / "merge-manifest.json"
        if not batch.is_dir() or not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (manifest.get("run_complete") is False or
                    manifest.get("models") != status["models"] or
                    manifest.get("regions") != status["regions"] or
                    manifest.get("axes") != status["axes"] or
                    manifest.get("target_model") != target or
                    manifest.get("scene_origin") != origin or
                    manifest.get("source_epsg") != (epsg or None) or
                    manifest.get("output_sh_degree") != status.get("output_sh_degree")):
                continue
            levels = manifest["merged_lods"]
            if not levels or any(item["level"] < 0 or item["level"] >= status["level_count"] or
                    not (directory / item["path"]).resolve().is_relative_to(root.resolve()) for item in levels):
                continue
            for item in levels:
                source = directory / item["path"]
                layout = read_layout(source)
                if layout.count != item["count"] or layout.count <= 0 or \
                        source.stat().st_size != layout.data_start + layout.count * layout.stride:
                    raise ValueError("旧合并成果文件不完整")
        except (OSError, ValueError, KeyError, TypeError):
            continue
        selected = [item["level"] for item in levels]
        status.update(merge_status="ready", merge_error=None,
                      merge_path=batch.relative_to(directory).as_posix(),
                      merged_lods=levels, selected_levels=selected,
                      level_progress=[{"level": level, "status": "ready" if level in selected else "not_selected",
                                       "processed": 0, "total": 0} for level in range(status["level_count"])])
        return True
    return False


class MergeCancelled(Exception):
    pass


class MergeTasks:
    def __init__(
        self,
        runtime_root: Path,
        converter: list[str],
        source_registry: SourceRegistry | None = None,
    ) -> None:
        self.root = runtime_root / "gaussian-merge-tasks"
        self.converter = converter
        self.source_registry = source_registry or SourceRegistry()
        self.running: dict[str, asyncio.Task[None]] = {}
        self.cancellations: dict[str, Event] = {}
        self.readers: dict[str, int] = {}
        self._task_locks: dict[str, asyncio.Lock] = {}
        self.semaphore = asyncio.Semaphore(1)

    def task_lock(self, task_id: str) -> asyncio.Lock:
        lock = self._task_locks.get(task_id)
        if lock is None:
            lock = asyncio.Lock()
            self._task_locks[task_id] = lock
        return lock

    def resolve_lod_path(self, directory: Path, lod_entry: dict, *, verify_unchanged: bool = False) -> Path:
        rel = lod_entry.get("path")
        if isinstance(rel, str) and rel:
            return directory / rel
        ref = lod_entry.get("source_ref")
        if isinstance(ref, dict):
            return self.source_registry.resolve_source_ref(ref, verify_unchanged=verify_unchanged)
        ed_ref = lod_entry.get("editor_ref")
        if isinstance(ed_ref, dict):
            editor_task_id = str(ed_ref.get("editor_task_id") or "")
            rel_path = str(ed_ref.get("relative_path") or "").replace("\\", "/")
            try:
                ed_dir = self.root.parent / "gaussian-editor-tasks" / str(uuid.UUID(editor_task_id))
            except ValueError as error:
                raise FileNotFoundError("引用的编辑任务 ID 无效") from error
            target = (ed_dir / rel_path).resolve()
            if not target.is_relative_to(ed_dir.resolve()) or not target.is_file():
                raise FileNotFoundError(f"引用的编辑成果文件不存在或已释放：{editor_task_id}/{rel_path}")
            if verify_unchanged and ed_ref.get("expected_bytes") is not None:
                if target.stat().st_size != ed_ref["expected_bytes"]:
                    raise SourceAccessError("引用的编辑成果文件大小已变化")
            return target
        raise FileNotFoundError("LOD 路径缺失")

    @contextmanager
    def reading(self, task_id: str):
        self.readers[task_id] = self.readers.get(task_id, 0) + 1
        try:
            yield
        finally:
            remaining = self.readers[task_id] - 1
            if remaining:
                self.readers[task_id] = remaining
            else:
                self.readers.pop(task_id)

    def directory(self, task_id: str) -> Path:
        try:
            return self.root / str(uuid.UUID(task_id))
        except ValueError as error:
            raise HTTPException(status_code=404, detail="合并任务不存在") from error

    def read(self, task_id: str) -> tuple[Path, dict]:
        directory = self.directory(task_id)
        status = read_status(directory)
        authorize_resource(status)
        return directory, status

    def start(self, task_id: str, operation: str) -> None:
        current = self.running.get(task_id)
        if current and not current.done():
            return
        if operation == "merge":
            self.cancellations[task_id] = Event()
        task = asyncio.create_task(self._run(task_id, operation))
        self.running[task_id] = task
        def finished(completed: asyncio.Task[None]) -> None:
            if self.running.get(task_id) is completed:
                self.running.pop(task_id, None)
                self.cancellations.pop(task_id, None)
        task.add_done_callback(finished)

    def cancel(self, task_id: str) -> None:
        cancellation = self.cancellations.get(task_id)
        if cancellation is not None:
            cancellation.set()

    def recover(self) -> None:
        if not self.root.is_dir():
            return
        for directory in self.root.iterdir():
            if not directory.is_dir():
                continue
            try:
                status = read_status(directory)
                task_id = status["task_id"]
                if status.get("merge_status") in {"queued", "running"}:
                    self.start(task_id, "merge")
                elif status.get("cache_status") in {"queued", "running"}:
                    pending = status.get("pending_cache_path")
                    if isinstance(pending, str) and pending:
                        try:
                            target_entry = resolve_output_path(directory, pending)
                            validate_streamed_sog_directory(target_entry)
                            if is_external_logical_path(pending):
                                ext_batch_id = split_external_logical_path(pending)[0]
                                record_batch_files(directory, ext_batch_id, collect_streamed_sog_manifest_files(target_entry))
                        except (OSError, ValueError, DatasetFormatError):
                            pass
                        else:
                            status.update(cache_status="ready", cache_path=pending, cache_error=None,
                                          pending_cache_path=None, pending_cache_options=None)
                            write_status(directory, status)
                            continue
                    self.start(task_id, "generate")
            except (OSError, ValueError, KeyError, HTTPException):
                continue

    async def _run(self, task_id: str, operation: str) -> None:
        directory = self.directory(task_id)
        async with self.semaphore:
            status = read_status(directory)
            key = "merge_status" if operation == "merge" else "cache_status"
            try:
                if operation == "merge" and self.cancellations[task_id].is_set():
                    raise MergeCancelled()
                status[key] = "running"
                write_status(directory, status)
                if operation == "merge":
                    result = await asyncio.to_thread(self._merge, directory, status)
                    if self.cancellations[task_id].is_set():
                        raise MergeCancelled()
                    status = read_status(directory)
                    status.update(merge_status="ready", merged_lods=result, merge_error=None)
                else:
                    encode_info: dict = {}
                    relative = await asyncio.to_thread(self._encode, directory, status, encode_info)
                    status = read_status(directory)
                    status.update(
                        cache_status="ready",
                        cache_path=relative,
                        cache_error=None,
                        cache_backend=encode_info.get("backend"),
                        cache_quality=encode_info.get("quality"),
                        cache_lod_levels=encode_info.get("lod_levels"),
                        pending_cache_path=None,
                        pending_cache_options=None,
                    )
                write_status(directory, status)
            except MergeCancelled:
                status = read_status(directory)
                status.update(merge_status="cancelled", merge_error="合并已终止")
                for item in status.get("level_progress", []):
                    if item["status"] in {"queued", "running"}:
                        item["status"] = "cancelled"
                restore_completed_merge(directory, status)
                write_status(directory, status)
            except Exception as error:
                status = read_status(directory)
                status[key] = "failed"
                status["merge_error" if operation == "merge" else "cache_error"] = str(error)
                if operation == "merge":
                    for item in status.get("level_progress", []):
                        if item["status"] == "running":
                            item.update(status="failed", error=str(error))
                write_status(directory, status)

    def _merge(self, directory: Path, status: dict) -> list[dict]:
        cancellation = self.cancellations.get(status["task_id"])
        selected = status.get("selected_levels", list(range(status["level_count"])))
        status.setdefault("level_progress", [{"level": level, "status": "queued", "processed": 0, "total": 0}
                                             for level in range(status["level_count"])])
        merge_path_logical = status.get("merge_path", "merged")
        is_external = is_external_logical_path(merge_path_logical)
        ext_batch_id = split_external_logical_path(merge_path_logical)[0] if is_external else None
        root = resolve_output_path(directory, merge_path_logical)
        root.mkdir(parents=True, exist_ok=True)
        required = sum(model["lods"][level]["bytes"] for model in status["models"] for level in selected
                       if is_external or status["level_progress"][level]["status"] != "ready")
        if shutil.disk_usage(root).free < required:
            raise ValueError("目标磁盘可用空间不足以写入合并 PLY 文件组")
        result = [] if is_external else list(status.get("merged_lods", []))
        target_model = status.get("target_model", 0)
        geography = {"epsg": status.get("scene_epsg", status["models"][target_model]["epsg"]),
                     "offset": status.get("scene_origin", status["models"][target_model]["offset"])}

        def write_manifest(run_complete: bool) -> None:
            manifest = {"schema_version": 1, "run_complete": run_complete,
                        "coordinate_mode": "projected" if geography["offset"] is not None else "relative_local",
                        "source_epsg": geography["epsg"] or None, "scene_origin": geography["offset"],
                        "target_model": target_model, "axes": status["axes"],
                        "output_sh_degree": status.get("output_sh_degree"),
                        "models": status["models"], "regions": status["regions"], "merged_lods": result}
            temporary = root / f"merge-manifest.{uuid.uuid4().hex}.tmp"
            temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(root / "merge-manifest.json")
            if ext_batch_id is not None:
                record_batch_files(directory, ext_batch_id, ["merge-manifest.json"])

        for level in selected:
            if cancellation is not None and cancellation.is_set():
                raise MergeCancelled()
            inputs = [self.resolve_lod_path(directory, model["lods"][level], verify_unchanged=True) for model in status["models"]]
            completed = next((item for item in status.get("merged_lods", []) if item["level"] == level), None)
            output = root / f"lod-{level}.ply"
            logical_output = f"external/{ext_batch_id}/lod-{level}.ply" if ext_batch_id else output.relative_to(directory).as_posix()
            existing = resolve_output_path(directory, completed["path"]) if completed else output
            if not is_external and status["level_progress"][level]["status"] == "ready" and existing.is_file():
                layout = read_layout(existing)
                if layout.count > 0 and existing.stat().st_size == layout.data_start + layout.count * layout.stride and \
                        (completed is None or layout.count == completed["count"]):
                    if completed is None:
                        completed = {"level": level, "path": existing.relative_to(directory).as_posix(),
                                     "count": layout.count, "by_model": [], "bounds": None,
                                     "epsg": layout.epsg, "offset": layout.offset}
                        status.setdefault("merged_lods", []).append(completed)
                        status["merged_lods"].sort(key=lambda item: item["level"])
                        result.append(completed)
                        write_status(directory, status)
                    continue
            status["level_progress"][level].update(status="running", processed=0)
            write_status(directory, status)
            def update_progress(processed: int, total: int) -> None:
                if cancellation is not None and cancellation.is_set():
                    raise MergeCancelled()
                status["level_progress"][level].update(processed=processed, total=total)
                write_status(directory, status)
            summary = merge_level(inputs, output, status["regions"],
                                  [tuple(model["correction"]) for model in status["models"]],
                                  tuple(status["axes"]), target_model, status["models"], geography,
                                  update_progress,
                                  [tuple(model.get("rotation", [1, 0, 0, 0])) for model in status["models"]],
                                  [model.get("registration_matrix") for model in status["models"]],
                                  max_sh_degree=status.get("output_sh_degree"))
            completed = {"level": level, "path": logical_output, **summary}
            if ext_batch_id is not None:
                record_batch_files(directory, ext_batch_id, [f"lod-{level}.ply"])
            result = [item for item in result if item["level"] != level] + [completed]
            result.sort(key=lambda item: item["level"])
            status["merged_lods"] = [item for item in status.get("merged_lods", []) if item["level"] != level] + [completed]
            status["merged_lods"].sort(key=lambda item: item["level"])
            status["level_progress"][level].update(status="ready", processed=status["level_progress"][level]["total"])
            write_manifest(False)
            write_status(directory, status)
        write_manifest(True)
        return result

    def _encode(self, directory: Path, status: dict, encode_info: dict | None = None) -> str:
        pending = status.get("pending_cache_path")
        pending_opts = status.get("pending_cache_options") or {}
        if is_external_logical_path(pending):
            assert isinstance(pending, str)
            ext_batch_id = split_external_logical_path(pending)[0]
            destination = resolve_output_path(directory, pending)
            logical_dest = pending
        elif isinstance(pending, str) and pending:
            ext_batch_id = None
            destination = resolve_output_path(directory, pending)
            logical_dest = pending
        else:
            ext_batch_id = None
            destination = directory / "streamed" / uuid.uuid4().hex / "lod-meta.json"
            logical_dest = destination.relative_to(directory).as_posix()
        levels = validate_merged_levels(directory, status)
        destination.parent.mkdir(parents=True, exist_ok=True)
        level_paths = [resolve_output_path(directory, level["path"]) for level in levels]
        expected_counts = [int(item["count"]) for item in levels]

        requested_lod_levels = pending_opts.get("lod_levels")
        derived_dir: Path | None = None
        try:
            # Only derive additional LODs when the sole completed merge result is LOD 0.
            if (len(levels) == 1 and int(levels[0]["level"]) == 0
                    and isinstance(requested_lod_levels, int) and requested_lod_levels >= 2):
                derived_dir = directory / f".lod-derive-{uuid.uuid4().hex}"
                cpp_paths, cpp_error = generate_lods_cpp(
                    level_paths[0], derived_dir, levels=requested_lod_levels
                )
                if cpp_paths is None or cpp_error is not None:
                    raise DatasetFormatError(f"C++ 自动生成多级 LOD 失败：{cpp_error or '未知错误'}")
                level_paths = cpp_paths
                expected_counts = [read_layout(p).count for p in cpp_paths]

            try:
                used_backend = encode_streamed_sog(
                    level_paths,
                    destination,
                    fallback_converter=self.converter,
                    backend=pending_opts.get("backend"),
                    quality=pending_opts.get("quality"),
                    timeout=7200,
                )
            except ValueError as error:
                raise DatasetFormatError(str(error)) from error
        finally:
            if derived_dir is not None:
                shutil.rmtree(derived_dir, ignore_errors=True)

        validate_streamed_sog_directory(destination)
        meta = json.loads(destination.read_text(encoding="utf-8"))
        meta_counts = meta.get("counts")
        if isinstance(meta_counts, list) and [int(c) for c in meta_counts] != expected_counts:
            raise DatasetFormatError("流式成果各层高斯数量与合并 PLY 成果不一致")
        if encode_info is not None:
            encode_info["backend"] = used_backend
            encode_info["quality"] = pending_opts.get("quality") or "balanced"
            encode_info["lod_levels"] = len(level_paths)
        if ext_batch_id is not None:
            rel_files = collect_streamed_sog_manifest_files(destination)
            record_batch_files(directory, ext_batch_id, rel_files)
        return logical_dest


def create_merge_router(tasks: MergeTasks) -> APIRouter:
    router = APIRouter(prefix="/api/v2/gaussian-merges")
    output_grants = OutputDirectoryGrants()

    @router.get("/local-dirs")
    def browse_local_dirs(request: Request, path: str = "") -> dict:
        if not is_local_desktop_request(request):
            return {"supported": False, "path": "", "parent": None, "free_gb": None, "drives": [], "entries": []}
        try:
            listing = list_local_directories(path)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return {"supported": True, **listing}

    @router.post("/local-dirs/mkdir")
    def mkdir_local_dir(request: Request, payload: dict) -> dict:
        if not is_local_desktop_request(request):
            raise HTTPException(status_code=403, detail="仅本机模式支持创建本地目录")
        parent = str((payload or {}).get("parent") or "")
        name = str((payload or {}).get("name") or "")
        try:
            created = create_local_subdirectory(parent, name)
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return {"path": str(created), "name": created.name}

    @router.get("/coordinate-preview")
    def coordinate_preview(epsg: int, x: float, y: float, z: float, target_epsg: int | None = None) -> dict:
        try:
            crs = CRS.from_epsg(epsg)
            if not crs.is_projected or not all(math.isfinite(value) for value in (x, y, z)):
                raise ValueError("模型原点坐标无效")
            if target_epsg is not None:
                east, north = (x, y) if target_epsg == epsg else projection(str(epsg), str(target_epsg)).transform(x, y, errcheck=True)
                return {"projected": [east, north, z]}
            lon, lat = Transformer.from_crs(crs, 4326, always_xy=True).transform(x, y)
            if not all(math.isfinite(value) for value in (lon, lat)) or not -180 <= lon <= 180 or not -90 <= lat <= 90:
                raise ValueError("投影坐标无法转换为有效经纬度")
            return {"wgs84": [lon, lat, z]}
        except (ValueError, ProjError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.post("/coordinates/convert")
    def convert_coordinates(payload: dict) -> dict:
        try:
            crs = CRS.from_epsg(int(payload["epsg"]))
            mode = payload["mode"]
            points = payload["points"]
            if not crs.is_projected or mode not in {"projected", "wgs84"} or not isinstance(points, list) or len(points) > 1000:
                raise ValueError("坐标转换参数无效")
            if any(not isinstance(point, list) or len(point) != 2 or
                   any(type(value) not in (int, float) or not math.isfinite(value) for value in point)
                   for point in points):
                raise ValueError("坐标转换参数无效")
            if mode == "wgs84" and any(not -180 <= point[0] <= 180 or not -90 <= point[1] <= 90 for point in points):
                raise ValueError("经纬度超出有效范围")
            source, destination = (crs, 4326) if mode == "projected" else (4326, crs)
            transformer = Transformer.from_crs(source, destination, always_xy=True)
            converted = [list(transformer.transform(*point)) for point in points]
            if any(not all(math.isfinite(value) for value in point) for point in converted):
                raise ValueError("坐标转换结果无效")
            return {"points": converted}
        except (KeyError, ValueError, TypeError, CRSError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.post("", status_code=202)
    async def create_merge(workspace: Annotated[str, Form()], model_levels: Annotated[str, Form()],
                           files: Annotated[list[UploadFile], File()],
                           target_model: Annotated[int, Form()] = 0,
                           model_coordinates: Annotated[str, Form()] = "[]",
                           stream_counts: Annotated[str, Form()] = "[]",
                           stream_files: Annotated[list[UploadFile] | None, File()] = None) -> dict:
        workspace = workspace_id(workspace)
        try:
            levels = json.loads(model_levels)
            if not isinstance(levels, list) or len(levels) < 2 or len(levels) > 32 or \
                    any(not isinstance(count, int) or count < 1 or count > 32 for count in levels) or \
                    sum(levels) != len(files) or len(set(levels)) != 1:
                raise ValueError("每个模型需提供相同数量、已确认对应的 LOD PLY")
            if not 0 <= target_model < len(levels):
                raise ValueError("目标模型无效")
        except (ValueError, TypeError) as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        try:
            coordinate_inputs = json.loads(model_coordinates)
            if coordinate_inputs != [] and (not isinstance(coordinate_inputs, list) or
                                            len(coordinate_inputs) != len(levels)):
                raise ValueError("模型坐标输入数量不匹配")
        except (ValueError, TypeError) as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        try:
            stream_sizes = json.loads(stream_counts)
            if stream_sizes == []:
                stream_sizes = [0] * len(levels)
            if not isinstance(stream_sizes, list) or len(stream_sizes) != len(levels) or \
                    any(not isinstance(value, int) or value < 0 for value in stream_sizes) or \
                    sum(stream_sizes) != len(stream_files or []):
                raise ValueError("流式数据文件分组不匹配")
        except (ValueError, TypeError) as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        task_id = str(uuid.uuid4())
        directory = tasks.directory(task_id)
        directory.mkdir(parents=True)
        status = {"task_id": task_id, "workspace_id": workspace,
                  "owner_id": current_principal().key_id, "resource_token": secrets.token_urlsafe(32),
                  "created_at_unix": time.time(), "level_count": levels[0], "models": [],
                  "regions": [], "axes": [1, 2, 3], "units_confirmed": False, "target_model": target_model,
                  "merge_status": "editing", "cache_status": "not_requested"}
        index = 0
        try:
            for model_number, count in enumerate(levels):
                lods = []
                for level in range(count):
                    upload = files[index]
                    index += 1
                    if Path(upload.filename or "").suffix.lower() != ".ply":
                        raise ValueError("仅接收 Gaussian PLY 层级文件")
                    path = directory / "input" / f"model-{model_number}" / f"lod-{level}.ply"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    size, digest = await save_upload_with_sha256(upload, path)
                    layout = read_layout(path)
                    if size == 0 or layout.count == 0:
                        raise ValueError("LOD PLY 为空")
                    lods.append({"level": level, "name": Path(upload.filename or "").name,
                                 "path": path.relative_to(directory).as_posix(), "bytes": size,
                                 "sha256": digest, "count": layout.count})
                header_geo = read_ply_coordinates(directory / lods[0]["path"])
                supplied = coordinate_inputs[model_number] if coordinate_inputs else None
                if supplied is not None and not isinstance(supplied, dict):
                    raise ValueError("模型坐标输入无效")
                confirmed = supplied.get("confirmed") if supplied is not None else bool(
                    header_geo["epsg"] and all(value is not None for value in header_geo["offset"]))
                epsg = supplied.get("epsg") if supplied is not None else header_geo["epsg"]
                offset = supplied.get("offset") if supplied is not None else header_geo["offset"]
                if not isinstance(confirmed, bool) or not isinstance(epsg, str) or \
                        not isinstance(offset, list) or len(offset) != 3:
                    raise ValueError("模型坐标输入无效")
                if confirmed:
                    try:
                        resolved_offset = [float(value) if value is not None and str(value).strip() else math.nan
                                           for value in offset]
                    except (TypeError, ValueError) as error:
                        raise ValueError("已确认模型的 offset 无效") from error
                    if not epsg.isdecimal() or not 0 < int(epsg) < 1000000 or any(
                            not math.isfinite(value) for value in resolved_offset):
                        raise ValueError("已确认模型必须填写有效 EPSG 和完整 offset")
                else:
                    resolved_offset = None
                    epsg = ""
                status["models"].append({"lods": lods, "epsg": epsg,
                                         "offset": resolved_offset, "source": header_geo["source"],
                                         "correction": [0, 0, 0], "rotation": [1, 0, 0, 0],
                                         "axes": [1, 2, 3], "unit": "m", "scale": 1.0,
                                         "confirmed": False})
            stream_index = 0
            for model_number, count in enumerate(stream_sizes):
                if not count:
                    continue
                uploads = (stream_files or [])[stream_index:stream_index + count]
                stream_index += count
                path = directory / "input" / f"stream-{model_number}.zip"
                if count == 1 and Path(uploads[0].filename or "").suffix.lower() == ".zip":
                    await save_upload_with_sha256(uploads[0], path)
                else:
                    await save_upload_directory_with_sha256(uploads, path)
                probe = probe_dataset(path)
                if probe.format != "streamed_sog":
                    raise ValueError("可选预览数据必须是完整 Streamed SOG 目录或 ZIP")
                status["models"][model_number]["stream_path"] = path.relative_to(directory).as_posix()
                status["models"][model_number]["stream_entrypoint"] = probe.entrypoint
            for level in range(levels[0]):
                for model in status["models"]:
                    read_layout(tasks.resolve_lod_path(directory, model["lods"][level]))
            known = {model["epsg"] for model in status["models"] if model["offset"] is not None}
            if any(not CRS.from_epsg(code).is_projected for code in known):
                raise ValueError("已确认 EPSG 必须是投影坐标系")
            target = status["models"][target_model]
            if len(known) > 1 and not target["epsg"]:
                raise ValueError("请先指定目标模型的投影 EPSG 和原点")
            conversions = []
            for index, model in enumerate(status["models"]):
                if not target["epsg"] or not model["epsg"] or model["epsg"] == target["epsg"]:
                    continue
                supplied = coordinate_inputs[index] if coordinate_inputs else {}
                if supplied.get("convert_to") != target["epsg"]:
                    raise ValueError("模型 EPSG 不一致，请确认自动转换到目标 EPSG")
                settings = supplied.get("source_settings", {})
                if not isinstance(settings, dict):
                    raise ValueError("源模型轴向和单位无效")
                model_transform(settings)
                transform = projection(model["epsg"], target["epsg"])
                projected = [*transform.transform(*model["offset"][:2], errcheck=True), model["offset"][2]]
                conversions.append((index, model, settings, transform, projected))
            for index, model, settings, transform, projected in conversions:
                model["source_geography"] = {"epsg": model["epsg"], "offset": model["offset"], "settings": settings}
                for level_idx, level in enumerate(model["lods"]):
                    source = tasks.resolve_lod_path(directory, level)
                    output = directory / "projected" / f"model-{index}" / f"lod-{level_idx}.projected.ply"
                    output.parent.mkdir(parents=True, exist_ok=True)
                    size, digest = await asyncio.to_thread(reproject_lod, source, output, transform,
                                                           model["offset"], projected, target["epsg"], settings)
                    level.update(source_path=level.get("path"), source_bytes=level.get("bytes"),
                                 source_sha256=level.get("sha256"),
                                 path=output.relative_to(directory).as_posix(),
                                 bytes=size, sha256=digest)
                model.update(epsg=target["epsg"], offset=projected)
                model.pop("stream_path", None)
                model.pop("stream_entrypoint", None)
            write_status(directory, status)
            return status
        except (OSError, ValueError, ProjError, OverflowError, struct.error, DatasetFormatError) as error:
            shutil.rmtree(directory)
            raise HTTPException(status_code=400, detail=str(error)) from error

    @router.post("/{task_id}/models", status_code=200)
    async def add_merge_model(task_id: str, files: Annotated[list[UploadFile], File()],
                              coordinate: Annotated[str, Form()] = "{}") -> dict:
        directory, status = tasks.read(task_id)
        if status["merge_status"] in {"queued", "running"} or status["cache_status"] in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="处理期间不能添加模型")
        if task_id in tasks.readers:
            raise HTTPException(status_code=409, detail="成果下载期间不能添加模型")
        level_count = status["level_count"]
        if len(status["models"]) >= 32:
            raise HTTPException(status_code=422, detail="单个合并任务最多支持 32 个模型")
        if len(files) != level_count:
            raise HTTPException(status_code=422, detail=f"新增模型需提供 {level_count} 个对应的 LOD PLY 文件")
        try:
            supplied = json.loads(coordinate) if coordinate else {}
            if not isinstance(supplied, dict):
                raise ValueError("模型坐标输入无效")
        except (ValueError, TypeError) as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        model_number = len(status["models"])
        model_dir = directory / "input" / f"model-{model_number}"
        while model_dir.exists():
            model_number += 1
            model_dir = directory / "input" / f"model-{model_number}"
        try:
            lods = []
            for level, upload in enumerate(files):
                if Path(upload.filename or "").suffix.lower() != ".ply":
                    raise ValueError("仅接收 Gaussian PLY 层级文件")
                path = model_dir / f"lod-{level}.ply"
                path.parent.mkdir(parents=True, exist_ok=True)
                size, digest = await save_upload_with_sha256(upload, path)
                layout = read_layout(path)
                if size == 0 or layout.count == 0:
                    raise ValueError("LOD PLY 为空")
                lods.append({"level": level, "name": Path(upload.filename or "").name,
                             "path": path.relative_to(directory).as_posix(), "bytes": size,
                             "sha256": digest, "count": layout.count,
                             "sh_degree": sh_degree_from_fields(layout.fields)})
            header_geo = read_ply_coordinates(directory / lods[0]["path"])
            confirmed = supplied.get("confirmed") if "confirmed" in supplied else bool(
                header_geo["epsg"] and all(value is not None for value in header_geo["offset"]))
            epsg = supplied.get("epsg") if "epsg" in supplied else header_geo["epsg"]
            offset = supplied.get("offset") if "offset" in supplied else header_geo["offset"]
            if not isinstance(confirmed, bool) or not isinstance(epsg, str) or \
                    not isinstance(offset, list) or len(offset) != 3:
                raise ValueError("模型坐标输入无效")
            if confirmed:
                try:
                    resolved_offset = [float(value) if value is not None and str(value).strip() else math.nan
                                       for value in offset]
                except (TypeError, ValueError) as error:
                    raise ValueError("已确认模型的 offset 无效") from error
                if not epsg.isdecimal() or not 0 < int(epsg) < 1000000 or any(
                        not math.isfinite(value) for value in resolved_offset):
                    raise ValueError("已确认模型必须填写有效 EPSG 和完整 offset")
                if not CRS.from_epsg(epsg).is_projected:
                    raise ValueError("已确认 EPSG 必须是投影坐标系")
            else:
                resolved_offset = None
                epsg = ""
            model: dict = {"lods": lods, "epsg": epsg, "offset": resolved_offset,
                           "source": header_geo["source"], "correction": [0, 0, 0],
                           "rotation": [1, 0, 0, 0], "axes": [1, 2, 3], "unit": "m",
                           "scale": 1.0, "confirmed": False}
            target_model_index = status.get("target_model", 0)
            target = status["models"][target_model_index]
            target_epsg = str(status.get("scene_epsg") or target.get("epsg") or "")
            if model["epsg"] and target_epsg and model["epsg"] != target_epsg:
                if supplied.get("convert_to") != target_epsg:
                    raise ValueError("模型 EPSG 不一致，请确认自动转换到目标 EPSG")
                settings = supplied.get("source_settings", {})
                if not isinstance(settings, dict):
                    raise ValueError("源模型轴向和单位无效")
                model_transform(settings)
                transform = projection(model["epsg"], target_epsg)
                projected = [*transform.transform(*model["offset"][:2], errcheck=True), model["offset"][2]]
                model["source_geography"] = {"epsg": model["epsg"], "offset": model["offset"], "settings": settings}
                for level_idx, level_item in enumerate(model["lods"]):
                    source = tasks.resolve_lod_path(directory, level_item)
                    output = directory / "projected" / f"model-{model_number}" / f"lod-{level_idx}.projected.ply"
                    output.parent.mkdir(parents=True, exist_ok=True)
                    size, digest = await asyncio.to_thread(reproject_lod, source, output, transform,
                                                           model["offset"], projected, target_epsg, settings)
                    level_item.update(source_path=level_item.get("path"), source_bytes=level_item.get("bytes"),
                                      source_sha256=level_item.get("sha256"),
                                      path=output.relative_to(directory).as_posix(),
                                      bytes=size, sha256=digest)
                model.update(epsg=target_epsg, offset=projected)
            elif model["epsg"] and not target_epsg and any(
                    item.get("epsg") and item["epsg"] != model["epsg"] for item in status["models"]):
                raise ValueError("请先指定目标模型的投影 EPSG 和原点")
            status["models"].append(model)
            for region in status.get("regions", []):
                if isinstance(region.get("actions"), list):
                    region["actions"].append("none")
            status.update(merge_status="editing", merged_lods=[], level_progress=[],
                          cache_status="not_requested", cache_path=None)
            write_status(directory, status)
            return _present_merge(directory, status, [])
        except (OSError, ValueError, ProjError, OverflowError, struct.error, DatasetFormatError) as error:
            shutil.rmtree(model_dir, ignore_errors=True)
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.post("/{task_id}/models/from-sources", status_code=200)
    async def add_merge_model_from_sources(task_id: str, payload: dict) -> dict:
        directory, status = tasks.read(task_id)
        if status["merge_status"] in {"queued", "running", "cancelling"} or status["cache_status"] in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="处理期间不能添加模型")
        if task_id in tasks.readers:
            raise HTTPException(status_code=409, detail="成果下载期间不能添加模型")
        if not tasks.source_registry.enabled:
            raise HTTPException(status_code=403, detail="服务端未配置受控只读数据根目录")
        level_count = status["level_count"]
        if len(status["models"]) >= 32:
            raise HTTPException(status_code=422, detail="单个合并任务最多支持 32 个模型")
        raw_lods = payload.get("lods")
        if not isinstance(raw_lods, list) or len(raw_lods) != level_count:
            raise HTTPException(status_code=422, detail=f"新增模型需提供 {level_count} 个对应的 LOD PLY 文件")
        supplied = payload.get("coordinate") or {}
        if not isinstance(supplied, dict):
            raise HTTPException(status_code=400, detail="模型坐标输入无效")

        model_number = len(status["models"])
        projected_dir = directory / "projected" / f"model-{model_number}"
        while (directory / "input" / f"model-{model_number}").exists() or projected_dir.exists():
            model_number += 1
            projected_dir = directory / "projected" / f"model-{model_number}"

        try:
            lods = []
            for level, lod_spec in enumerate(raw_lods):
                if not isinstance(lod_spec, dict):
                    raise ValueError("LOD 引用格式无效")
                root_id = str(lod_spec.get("root_id") or "")
                rel_path = str(lod_spec.get("relative_path") or "")
                source_ref, real_path = tasks.source_registry.build_source_ref(root_id, rel_path)
                if real_path.suffix.lower() != ".ply":
                    raise ValueError("仅接收 Gaussian PLY 层级文件")
                layout = read_layout(real_path)
                size = real_path.stat().st_size
                if size == 0 or layout.count == 0:
                    raise ValueError("LOD PLY 为空")
                lods.append({
                    "level": level,
                    "name": real_path.name,
                    "path": "",
                    "source_ref": source_ref,
                    "bytes": size,
                    "count": layout.count,
                    "sh_degree": sh_degree_from_fields(layout.fields),
                })
            header_geo = read_ply_coordinates(tasks.resolve_lod_path(directory, lods[0]))
            confirmed = supplied.get("confirmed") if "confirmed" in supplied else bool(
                header_geo["epsg"] and all(value is not None for value in header_geo["offset"]))
            epsg = supplied.get("epsg") if "epsg" in supplied else header_geo["epsg"]
            offset = supplied.get("offset") if "offset" in supplied else header_geo["offset"]
            if not isinstance(confirmed, bool) or not isinstance(epsg, str) or \
                    not isinstance(offset, list) or len(offset) != 3:
                raise ValueError("模型坐标输入无效")
            if confirmed:
                try:
                    resolved_offset = [float(value) if value is not None and str(value).strip() else math.nan
                                       for value in offset]
                except (TypeError, ValueError) as error:
                    raise ValueError("已确认模型的 offset 无效") from error
                if not epsg.isdecimal() or not 0 < int(epsg) < 1000000 or any(
                        not math.isfinite(value) for value in resolved_offset):
                    raise ValueError("已确认模型必须填写有效 EPSG 和完整 offset")
                if not CRS.from_epsg(epsg).is_projected:
                    raise ValueError("已确认 EPSG 必须是投影坐标系")
            else:
                resolved_offset = None
                epsg = ""
            model: dict = {
                "name": str(payload.get("name") or lods[0]["name"]),
                "lods": lods,
                "epsg": epsg,
                "offset": resolved_offset,
                "source": header_geo["source"],
                "correction": [0, 0, 0],
                "rotation": [1, 0, 0, 0],
                "axes": [1, 2, 3],
                "unit": "m",
                "scale": 1.0,
                "confirmed": False,
            }
            target_model_index = status.get("target_model", 0)
            target = status["models"][target_model_index]
            target_epsg = str(status.get("scene_epsg") or target.get("epsg") or "")
            if model["epsg"] and target_epsg and model["epsg"] != target_epsg:
                if supplied.get("convert_to") != target_epsg:
                    raise ValueError("模型 EPSG 不一致，请确认自动转换到目标 EPSG")
                settings = supplied.get("source_settings", {})
                if not isinstance(settings, dict):
                    raise ValueError("源模型轴向和单位无效")
                model_transform(settings)
                transform = projection(model["epsg"], target_epsg)
                projected = [*transform.transform(*model["offset"][:2], errcheck=True), model["offset"][2]]
                model["source_geography"] = {"epsg": model["epsg"], "offset": model["offset"], "settings": settings}
                for level_idx, level_item in enumerate(model["lods"]):
                    source = tasks.resolve_lod_path(directory, level_item)
                    output = projected_dir / f"lod-{level_idx}.projected.ply"
                    output.parent.mkdir(parents=True, exist_ok=True)
                    size, digest = await asyncio.to_thread(
                        reproject_lod, source, output, transform,
                        model["offset"], projected, target_epsg, settings,
                    )
                    level_item.update(
                        source_bytes=level_item.get("bytes"),
                        source_sha256=level_item.get("sha256"),
                        path=output.relative_to(directory).as_posix(),
                        bytes=size,
                        sha256=digest,
                    )
                model.update(epsg=target_epsg, offset=projected)
            elif model["epsg"] and not target_epsg and any(
                    item.get("epsg") and item["epsg"] != model["epsg"] for item in status["models"]):
                raise ValueError("请先指定目标模型的投影 EPSG 和原点")
            status["models"].append(model)
            for region in status.get("regions", []):
                if isinstance(region.get("actions"), list):
                    region["actions"].append("none")
            status.update(merge_status="editing", merged_lods=[], level_progress=[],
                          cache_status="not_requested", cache_path=None)
            write_status(directory, status)
            return _present_merge(directory, status, [])
        except SourceAccessError as error:
            shutil.rmtree(projected_dir, ignore_errors=True)
            raise HTTPException(status_code=403, detail=str(error)) from error
        except (OSError, ValueError, ProjError, OverflowError, struct.error, DatasetFormatError) as error:
            shutil.rmtree(projected_dir, ignore_errors=True)
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.delete("/{task_id}/models/{model_index}", status_code=200)
    async def delete_merge_model(task_id: str, model_index: int) -> dict:
        directory, status = tasks.read(task_id)
        if status["merge_status"] in {"queued", "running", "cancelling"} or status["cache_status"] in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="处理期间不能删除模型")
        if task_id in tasks.readers:
            raise HTTPException(status_code=409, detail="成果下载期间不能删除模型")
        models = status.get("models", [])
        if not 0 <= model_index < len(models):
            raise HTTPException(status_code=404, detail="模型索引超出范围")
        if len(models) <= 2:
            raise HTTPException(status_code=422, detail="合并任务至少需要保留 2 个模型")

        previous_target = status.get("target_model", 0)
        axes = list(status.get("axes") or [1, 2, 3])
        regions = status.get("regions", [])
        if model_index == previous_target:
            candidate_target = next(
                (idx for idx, item in enumerate(models) if idx != model_index and not item.get("registration_matrix")),
                None,
            )
            if candidate_target is None:
                raise HTTPException(status_code=422, detail="剩余模型均绑定了配准矩阵，请先清除某个模型的配准矩阵或切换合并目标后再删除")
            status.pop("scene_origin", None)
            status.pop("scene_epsg", None)

            def projected_shift(idx: int, ref_idx: int) -> list[float]:
                model_offset = models[idx].get("offset")
                ref_offset = models[ref_idx].get("offset")
                if model_offset is None or ref_offset is None:
                    return [0.0, 0.0, 0.0]
                return [model_offset[axis] - ref_offset[axis] for axis in range(3)]

            old_positions = []
            for idx, item in enumerate(models):
                model_axes, factor = model_transform(item, tuple(axes))
                shift = scene_vector(item["correction"], model_axes, factor)
                old_positions.append([shift[axis] + projected_shift(idx, previous_target)[axis] for axis in range(3)])
            base = old_positions[candidate_target]
            for idx, item in enumerate(models):
                corrected = [
                    old_positions[idx][axis] - base[axis] - projected_shift(idx, candidate_target)[axis]
                    for axis in range(3)
                ]
                model_axes, factor = model_transform(item, tuple(axes))
                item["correction"] = file_vector(corrected, model_axes, factor)
            east, north = base[:2]
            regions = [
                dict(region, polygon=[[point[0] - east, point[1] - north] for point in region["polygon"]])
                for region in regions
            ]
            new_target = candidate_target - 1 if candidate_target > model_index else candidate_target
        else:
            new_target = previous_target - 1 if model_index < previous_target else previous_target

        removed = models.pop(model_index)
        task_root = directory.resolve()
        removed_dirs: set[Path] = set()
        for lod in removed.get("lods", []):
            for key in ("path", "source_path"):
                rel = lod.get(key)
                if isinstance(rel, str) and rel.strip():
                    target_path = (directory / rel).resolve()
                    if target_path.is_relative_to(task_root) and target_path.is_file():
                        target_path.unlink(missing_ok=True)
                        removed_dirs.add(target_path.parent)
        for parent in removed_dirs:
            if parent.is_relative_to(task_root) and parent != task_root:
                try:
                    if parent.is_dir() and not any(parent.iterdir()):
                        parent.rmdir()
                except OSError:
                    pass

        updated_regions = []
        for region in regions:
            if isinstance(region.get("actions"), list):
                actions = list(region["actions"])
                if model_index < len(actions):
                    actions.pop(model_index)
                updated_regions.append({**region, "actions": actions})
            else:
                updated_regions.append(region)
        status["regions"] = updated_regions
        status["target_model"] = new_target
        status["axes"] = list(model_transform(models[new_target])[0])
        status.update(
            merge_status="editing",
            merged_lods=[],
            level_progress=[],
            cache_status="not_requested",
            cache_path=None,
        )
        write_status(directory, status)
        return _present_merge(directory, status, [])

    def _cleanup_model_local_files(directory: Path, model_entry: dict) -> None:
        task_root = directory.resolve()
        removed_dirs: set[Path] = set()
        for lod in model_entry.get("lods", []):
            for key in ("path", "source_path"):
                rel = lod.get(key)
                if isinstance(rel, str) and rel.strip():
                    target_path = (directory / rel).resolve()
                    if target_path.is_relative_to(task_root) and target_path.is_file():
                        target_path.unlink(missing_ok=True)
                        removed_dirs.add(target_path.parent)
        for parent in removed_dirs:
            if parent.is_relative_to(task_root) and parent != task_root:
                try:
                    if parent.is_dir() and not any(parent.iterdir()):
                        parent.rmdir()
                except OSError:
                    pass

    async def _apply_model_replacement(
        directory: Path,
        status: dict,
        model_index: int,
        lods: list[dict],
        supplied: dict,
        projected_dir: Path,
        name: str | None = None,
    ) -> dict:
        previous = status["models"][model_index]
        header_geo = read_ply_coordinates(tasks.resolve_lod_path(directory, lods[0]))
        confirmed = supplied.get("confirmed") if "confirmed" in supplied else bool(
            header_geo["epsg"] and all(value is not None for value in header_geo["offset"]))
        epsg = supplied.get("epsg") if "epsg" in supplied else header_geo["epsg"]
        offset = supplied.get("offset") if "offset" in supplied else header_geo["offset"]
        if not isinstance(confirmed, bool) or not isinstance(epsg, str) or \
                not isinstance(offset, list) or len(offset) != 3:
            raise ValueError("模型坐标输入无效")
        if confirmed:
            try:
                resolved_offset = [float(value) if value is not None and str(value).strip() else math.nan
                                   for value in offset]
            except (TypeError, ValueError) as error:
                raise ValueError("已确认模型的 offset 无效") from error
            if not epsg.isdecimal() or not 0 < int(epsg) < 1000000 or any(
                    not math.isfinite(value) for value in resolved_offset):
                raise ValueError("已确认模型必须填写有效 EPSG 和完整 offset")
            if not CRS.from_epsg(epsg).is_projected:
                raise ValueError("已确认 EPSG 必须是投影坐标系")
        else:
            resolved_offset = None
            epsg = ""

        replaced: dict = {
            "name": str(name or lods[0]["name"]),
            "lods": lods,
            "epsg": epsg,
            "offset": resolved_offset,
            "source": header_geo["source"],
            "correction": list(previous.get("correction") or [0, 0, 0]),
            "rotation": list(previous.get("rotation") or [1, 0, 0, 0]),
            "axes": list(previous.get("axes") or status.get("axes") or [1, 2, 3]),
            "unit": previous.get("unit", "m"),
            "scale": previous.get("scale", 1.0),
            "confirmed": bool(previous.get("confirmed", False)),
        }
        if resolved_offset is None and previous.get("registration_matrix") is not None:
            replaced["registration_matrix"] = previous["registration_matrix"]

        target_model_index = status.get("target_model", 0)
        if model_index == target_model_index:
            other_epsgs = {
                str(item.get("epsg") or "")
                for idx, item in enumerate(status["models"])
                if idx != model_index and item.get("epsg")
            }
            if replaced["epsg"] and any(code != replaced["epsg"] for code in other_epsgs):
                raise ValueError("新目标模型的 EPSG 与其他模型不一致，请先确认坐标投影一致")
            status.pop("scene_origin", None)
            status.pop("scene_epsg", None)
        else:
            target = status["models"][target_model_index]
            target_epsg = str(status.get("scene_epsg") or target.get("epsg") or "")
            if replaced["epsg"] and target_epsg and replaced["epsg"] != target_epsg:
                if supplied.get("convert_to") != target_epsg:
                    raise ValueError("模型 EPSG 不一致，请确认自动转换到目标 EPSG")
                settings = supplied.get("source_settings", {})
                if not isinstance(settings, dict):
                    raise ValueError("源模型轴向和单位无效")
                model_transform(settings)
                transform = projection(replaced["epsg"], target_epsg)
                projected = [*transform.transform(*replaced["offset"][:2], errcheck=True), replaced["offset"][2]]
                replaced["source_geography"] = {"epsg": replaced["epsg"], "offset": replaced["offset"], "settings": settings}
                for level_idx, level_item in enumerate(replaced["lods"]):
                    source = tasks.resolve_lod_path(directory, level_item)
                    output = projected_dir / f"lod-{level_idx}.projected.ply"
                    output.parent.mkdir(parents=True, exist_ok=True)
                    size, digest = await asyncio.to_thread(
                        reproject_lod, source, output, transform,
                        replaced["offset"], projected, target_epsg, settings,
                    )
                    level_item.update(
                        source_path=level_item.get("path"),
                        source_bytes=level_item.get("bytes"),
                        source_sha256=level_item.get("sha256"),
                        path=output.relative_to(directory).as_posix(),
                        bytes=size,
                        sha256=digest,
                    )
                replaced.update(epsg=target_epsg, offset=projected)
            elif replaced["epsg"] and not target_epsg and any(
                    item.get("epsg") and item["epsg"] != replaced["epsg"]
                    for idx, item in enumerate(status["models"]) if idx != model_index):
                raise ValueError("请先指定目标模型的投影 EPSG 和原点")

        status["models"][model_index] = replaced
        status.update(
            merge_status="editing",
            merged_lods=[],
            level_progress=[],
            cache_status="not_requested",
            cache_path=None,
        )
        write_status(directory, status)
        _cleanup_model_local_files(directory, previous)
        return _present_merge(directory, status, [])

    @router.put("/{task_id}/models/{model_index}", status_code=200)
    async def replace_merge_model(
        task_id: str,
        model_index: int,
        files: Annotated[list[UploadFile], File()],
        coordinate: Annotated[str, Form()] = "{}",
    ) -> dict:
        directory, status = tasks.read(task_id)
        if status["merge_status"] in {"queued", "running", "cancelling"} or status["cache_status"] in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="处理期间不能替换模型")
        if task_id in tasks.readers:
            raise HTTPException(status_code=409, detail="成果下载期间不能替换模型")
        if not 0 <= model_index < len(status.get("models", [])):
            raise HTTPException(status_code=404, detail="模型索引超出范围")
        level_count = status["level_count"]
        if len(files) != level_count:
            raise HTTPException(status_code=422, detail=f"替换模型需提供 {level_count} 个对应的 LOD PLY 文件")
        try:
            supplied = json.loads(coordinate) if coordinate else {}
            if not isinstance(supplied, dict):
                raise ValueError("模型坐标输入无效")
        except (ValueError, TypeError) as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

        slot_number = len(status["models"])
        model_dir = directory / "input" / f"model-{slot_number}"
        projected_dir = directory / "projected" / f"model-{slot_number}"
        while model_dir.exists() or projected_dir.exists():
            slot_number += 1
            model_dir = directory / "input" / f"model-{slot_number}"
            projected_dir = directory / "projected" / f"model-{slot_number}"

        try:
            lods = []
            for level, upload in enumerate(files):
                if Path(upload.filename or "").suffix.lower() != ".ply":
                    raise ValueError("仅接收 Gaussian PLY 层级文件")
                path = model_dir / f"lod-{level}.ply"
                path.parent.mkdir(parents=True, exist_ok=True)
                size, digest = await save_upload_with_sha256(upload, path)
                layout = read_layout(path)
                if size == 0 or layout.count == 0:
                    raise ValueError("LOD PLY 为空")
                lods.append({
                    "level": level,
                    "name": Path(upload.filename or "").name,
                    "path": path.relative_to(directory).as_posix(),
                    "bytes": size,
                    "sha256": digest,
                    "count": layout.count,
                    "sh_degree": sh_degree_from_fields(layout.fields),
                })
            return await _apply_model_replacement(directory, status, model_index, lods, supplied, projected_dir)
        except (OSError, ValueError, ProjError, OverflowError, struct.error, DatasetFormatError) as error:
            shutil.rmtree(model_dir, ignore_errors=True)
            shutil.rmtree(projected_dir, ignore_errors=True)
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.put("/{task_id}/models/{model_index}/from-sources", status_code=200)
    async def replace_merge_model_from_sources(task_id: str, model_index: int, payload: dict) -> dict:
        directory, status = tasks.read(task_id)
        if status["merge_status"] in {"queued", "running", "cancelling"} or status["cache_status"] in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="处理期间不能替换模型")
        if task_id in tasks.readers:
            raise HTTPException(status_code=409, detail="成果下载期间不能替换模型")
        if not tasks.source_registry.enabled:
            raise HTTPException(status_code=403, detail="服务端未配置受控只读数据根目录")
        if not 0 <= model_index < len(status.get("models", [])):
            raise HTTPException(status_code=404, detail="模型索引超出范围")
        level_count = status["level_count"]
        raw_lods = payload.get("lods")
        if not isinstance(raw_lods, list) or len(raw_lods) != level_count:
            raise HTTPException(status_code=422, detail=f"替换模型需提供 {level_count} 个对应的 LOD PLY 文件")
        supplied = payload.get("coordinate") or {}
        if not isinstance(supplied, dict):
            raise HTTPException(status_code=400, detail="模型坐标输入无效")

        slot_number = len(status["models"])
        projected_dir = directory / "projected" / f"model-{slot_number}"
        while (directory / "input" / f"model-{slot_number}").exists() or projected_dir.exists():
            slot_number += 1
            projected_dir = directory / "projected" / f"model-{slot_number}"

        try:
            lods = []
            for level, lod_spec in enumerate(raw_lods):
                if not isinstance(lod_spec, dict):
                    raise ValueError("LOD 引用格式无效")
                root_id = str(lod_spec.get("root_id") or "")
                rel_path = str(lod_spec.get("relative_path") or "")
                source_ref, real_path = tasks.source_registry.build_source_ref(root_id, rel_path)
                if real_path.suffix.lower() != ".ply":
                    raise ValueError("仅接收 Gaussian PLY 层级文件")
                layout = read_layout(real_path)
                size = real_path.stat().st_size
                if size == 0 or layout.count == 0:
                    raise ValueError("LOD PLY 为空")
                lods.append({
                    "level": level,
                    "name": real_path.name,
                    "path": "",
                    "source_ref": source_ref,
                    "bytes": size,
                    "count": layout.count,
                    "sh_degree": sh_degree_from_fields(layout.fields),
                })
            return await _apply_model_replacement(
                directory,
                status,
                model_index,
                lods,
                supplied,
                projected_dir,
                name=payload.get("name"),
            )
        except SourceAccessError as error:
            shutil.rmtree(projected_dir, ignore_errors=True)
            raise HTTPException(status_code=403, detail=str(error)) from error
        except (OSError, ValueError, ProjError, OverflowError, struct.error, DatasetFormatError) as error:
            shutil.rmtree(projected_dir, ignore_errors=True)
            raise HTTPException(status_code=422, detail=str(error)) from error

    def _reconcile_merge_result_state(
        directory: Path,
        status: dict,
        completed_items: list[dict],
        *,
        mutate: bool = False,
    ) -> dict:
        """Reset stale ready/cache flags when merged result files have been released or removed."""
        target = status if mutate else dict(status)
        merge_active = target.get("merge_status") in {"queued", "running", "cancelling"}
        cache_active = target.get("cache_status") in {"queued", "running"}
        completed_levels = {item["level"] for item in completed_items}

        merge_external = is_external_logical_path(target.get("merge_path"))
        if not merge_active and not completed_items and target.get("merge_status") == "ready" and not merge_external:
            target.update(
                merge_status="editing",
                merge_path=None,
                merged_lods=[],
                level_progress=[],
                merge_error=None,
                cache_status="not_requested",
                cache_path=None,
                cache_error=None,
            )
            return target

        if not merge_active and target.get("level_progress") and not merge_external:
            reconciled_progress = []
            for item in target["level_progress"]:
                entry = dict(item)
                if entry.get("status") == "ready" and entry.get("level") not in completed_levels:
                    entry["status"] = "not_selected"
                reconciled_progress.append(entry)
            target["level_progress"] = reconciled_progress

        if not merge_active and not completed_items and not merge_external:
            target["merged_lods"] = []
            if target.get("merge_path") and not (directory / target["merge_path"]).is_dir():
                target["merge_path"] = None

        cache_path = target.get("cache_path")
        cache_external = is_external_logical_path(cache_path)
        try:
            cache_present = isinstance(cache_path, str) and bool(cache_path) and resolve_output_path(directory, cache_path).is_file()
        except (OSError, ValueError):
            cache_present = False
        if not cache_active and target.get("cache_status") == "ready" and not cache_external and (not cache_present or not completed_items):
            target.update(cache_status="not_requested", cache_path=None, cache_error=None)
        return target

    _SH_DEGREE_CACHE: dict[tuple[str, int, int], int] = {}

    def _cached_sh_degree(resolved: Path) -> int | None:
        try:
            st = resolved.stat()
            key = (str(resolved.resolve()), st.st_size, st.st_mtime_ns)
        except OSError:
            return None
        cached = _SH_DEGREE_CACHE.get(key)
        if cached is not None:
            return cached
        try:
            degree = sh_degree_from_fields(read_layout(resolved).fields)
        except Exception:
            return None
        if len(_SH_DEGREE_CACHE) > 2048:
            _SH_DEGREE_CACHE.clear()
        _SH_DEGREE_CACHE[key] = degree
        return degree

    def _present_merge(directory: Path, status: dict, completed_list: list[dict] | None = None) -> dict:
        completed_items = matching_completed_levels(directory, status) if completed_list is None else completed_list
        presented = _reconcile_merge_result_state(directory, status, completed_items, mutate=False)
        enriched_models = []
        for model in presented.get("models", []):
            enriched_lods = []
            for lod in model.get("lods", []):
                try:
                    resolved = tasks.resolve_lod_path(directory, lod)
                    available = bool(resolved and resolved.is_file())
                except Exception:
                    available = False
                if not available:
                    source_kind = "missing"
                elif lod.get("source_ref"):
                    source_kind = "host"
                elif lod.get("editor_ref"):
                    source_kind = "editor"
                else:
                    source_kind = "local"
                sh_degree = lod.get("sh_degree")
                if sh_degree is None and available and resolved is not None:
                    sh_degree = _cached_sh_degree(resolved)
                enriched_lods.append({
                    **lod,
                    "file_available": available,
                    "source_kind": source_kind,
                    **({"sh_degree": sh_degree} if sh_degree is not None else {}),
                })
            enriched_models.append({**model, "lods": enriched_lods})
        presented = {**presented, "models": enriched_models}
        archive = read_merge_archive(directory)
        ext_merge = external_batch_info(directory, presented.get("merge_path"))
        ext_cache = external_batch_info(directory, presented.get("cache_path"))
        return {
            **presented,
            "external_merge_dir": ext_merge["root"] if ext_merge else None,
            "external_merge_available": ext_merge["available"] if ext_merge else None,
            "external_cache_dir": ext_cache["root"] if ext_cache else None,
            "external_cache_available": ext_cache["available"] if ext_cache else None,
            "capabilities": compute_merge_capabilities(
                directory,
                presented,
                completed_items,
                resolve_lod=lambda d, entry: tasks.resolve_lod_path(d, entry),
            ),
            "archived_batches": archive.get("batches", []) if archive else [],
        }

    @router.post("/from-sources")
    async def create_merge_from_sources(payload: dict) -> dict:
        try:
            owner_workspace = workspace_id(str(payload.get("workspace") or ""))
            raw_models = payload.get("models")
            if not isinstance(raw_models, list) or len(raw_models) < 2 or len(raw_models) > 32:
                raise ValueError("需要提供 2 到 32 个模型")
            target_model = int(payload.get("target_model", 0))
            if not 0 <= target_model < len(raw_models):
                raise ValueError("目标模型索引超出范围")
        except (ValueError, TypeError) as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

        needs_host_registry = any(isinstance(m, dict) and not m.get("editor_source") for m in raw_models)
        if needs_host_registry and not tasks.source_registry.enabled:
            raise HTTPException(status_code=403, detail="服务端未配置受控只读数据根目录")

        task_id = str(uuid.uuid4())
        directory = tasks.directory(task_id)
        directory.mkdir(parents=True, exist_ok=True)
        now = time.time()
        try:
            level_count = 0
            status: dict = {
                "task_id": task_id,
                "workspace_id": owner_workspace,
                "owner_id": current_principal().key_id,
                "resource_token": secrets.token_urlsafe(32),
                "created_at_unix": now,
                "updated_at_unix": now,
                "source_mode": "linked_readonly",
                "level_count": 0,
                "target_model": target_model,
                "axes": [1, 2, 3],
                "units_confirmed": False,
                "models": [],
                "regions": [],
                "merge_status": "editing",
                "merged_lods": [],
                "level_progress": [],
                "cache_status": "not_requested",
            }
            coordinate_inputs: list[dict | None] = []
            for model_number, model_spec in enumerate(raw_models):
                if not isinstance(model_spec, dict):
                    raise ValueError(f"模型 {model_number + 1} 参数无效")
                editor_source = model_spec.get("editor_source")
                lods = []
                manifest_geo: dict | None = None
                default_name = f"模型 {model_number + 1}"

                if isinstance(editor_source, dict):
                    raw_ed_task_id = str(editor_source.get("task_id") or "")
                    ed_version = str(editor_source.get("version") or "")
                    try:
                        ed_task_id = str(uuid.UUID(raw_ed_task_id))
                        ed_dir = tasks.root.parent / "gaussian-editor-tasks" / ed_task_id
                    except ValueError as error:
                        raise ValueError("引用的编辑任务 ID 无效") from error
                    if not (ed_dir / "status.json").is_file():
                        raise ValueError(f"编辑任务不存在：{ed_task_id}")
                    ed_status = read_status(ed_dir)
                    authorize_resource(ed_status)
                    if ed_status.get("workspace_id") != owner_workspace:
                        raise SourceAccessError("不能跨工作区直接引用编辑成果")
                    group = next((g for g in ed_status.get("versions", []) if g.get("version") == ed_version), None)
                    if not group:
                        raise ValueError(f"编辑任务缺少版本：{ed_version}")
                    requested_levels = editor_source.get("levels")
                    group_levels = sorted(group.get("levels", []), key=lambda item: item.get("level", 0))
                    if isinstance(requested_levels, list) and requested_levels:
                        by_lvl = {item["level"]: item for item in group_levels}
                        chosen_levels = []
                        for lvl in requested_levels:
                            if lvl not in by_lvl:
                                raise ValueError(f"编辑版本 {ed_version} 缺少 LOD {lvl}")
                            chosen_levels.append(by_lvl[lvl])
                    else:
                        chosen_levels = group_levels
                    if not chosen_levels:
                        raise ValueError(f"编辑版本 {ed_version} 没有可用 LOD 成果")
                    if level_count == 0:
                        level_count = len(chosen_levels)
                    elif len(chosen_levels) != level_count:
                        raise ValueError("每个模型必须提供相同数量的 LOD PLY 文件")

                    # Validate editor version transform/geography frame & extract manifest-mode geography
                    snap = group.get("state")
                    if snap is None and isinstance(group.get("history_cursor"), int):
                        hist = ed_status.get("history", [])
                        if 0 <= group["history_cursor"] < len(hist):
                            snap = hist[group["history_cursor"]].get("state")
                    if isinstance(snap, dict):
                        ed_transform = snap.get("transform")
                        if isinstance(ed_transform, dict):
                            tr_t = ed_transform.get("translation") or [0, 0, 0]
                            tr_r = ed_transform.get("rotation_degrees") or [0, 0, 0]
                            tr_s = ed_transform.get("scale") or [1, 1, 1]
                            if (
                                any(abs(float(v)) > 1e-9 for v in tr_t)
                                or any(abs(float(v)) > 1e-9 for v in tr_r)
                                or any(abs(float(v) - 1.0) > 1e-9 for v in tr_s)
                            ):
                                raise ValueError("该编辑版本包含非恒等变换，暂不支持直连合并，请先导出标准 PLY")
                        if isinstance(snap.get("geography"), dict):
                            geo = snap["geography"]
                            geo_axes = geo.get("axes", [1, 2, 3])
                            geo_mpu = float(geo.get("metres_per_unit", 1.0))
                            geo_scale = float(geo.get("scale", 1.0))
                            geo_shift = geo.get("shift") or [0.0, 0.0, 0.0]
                            if (
                                list(geo_axes) != [1, 2, 3]
                                or not math.isclose(geo_mpu, 1.0, rel_tol=1e-9, abs_tol=1e-9)
                                or not math.isclose(geo_scale, 1.0, rel_tol=1e-9, abs_tol=1e-9)
                                or any(abs(float(v)) > 1e-9 for v in geo_shift)
                            ):
                                raise ValueError("该编辑版本包含非默认轴向/单位/缩放设置，暂不支持直连合并，请先导出标准坐标 PLY")
                            if geo.get("source_epsg") and isinstance(geo.get("projected_origin"), list) and len(geo["projected_origin"]) == 3:
                                ref = geo.get("reference")
                                ref_vec = [float(v) for v in ref] if isinstance(ref, list) and len(ref) == 3 else [0.0, 0.0, 0.0]
                                manifest_geo = {
                                    "epsg": str(geo["source_epsg"]),
                                    "offset": [float(geo["projected_origin"][i]) - ref_vec[i] for i in range(3)],
                                    "source": f"editor:{ed_task_id}:{ed_version}",
                                }

                    default_name = f"{ed_status.get('filename', '编辑成果')} ({ed_version})"
                    for idx_lvl, item in enumerate(chosen_levels):
                        rel_res = str(item.get("path") or "").replace("\\", "/")
                        real_path = (ed_dir / rel_res).resolve()
                        if not real_path.is_relative_to(ed_dir.resolve()) or not real_path.is_file():
                            raise ValueError(f"编辑成果文件缺失或已释放：{ed_version} LOD {item.get('level')}")
                        layout = read_layout(real_path)
                        size = real_path.stat().st_size
                        if size == 0 or layout.count == 0:
                            raise ValueError("编辑成果 PLY 为空")
                        lods.append({
                            "level": idx_lvl,
                            "name": f"{ed_status.get('filename', 'edited')}-{ed_version}-lod{item['level']}.ply",
                            "path": "",
                            "editor_ref": {
                                "editor_task_id": ed_task_id,
                                "version": ed_version,
                                "level": item["level"],
                                "relative_path": rel_res,
                                "coordinate_mode": item.get("coordinate_mode", "legacy"),
                                "expected_bytes": size,
                            },
                            "bytes": size,
                            "count": layout.count,
                        })
                else:
                    if not isinstance(model_spec.get("lods"), list) or not model_spec["lods"]:
                        raise ValueError(f"模型 {model_number + 1} 缺少 LOD 文件列表")
                    raw_lods = model_spec["lods"]
                    if level_count == 0:
                        level_count = len(raw_lods)
                    elif len(raw_lods) != level_count:
                        raise ValueError("每个模型必须提供相同数量的 LOD PLY 文件")
                    for level, lod_spec in enumerate(raw_lods):
                        if not isinstance(lod_spec, dict):
                            raise ValueError("LOD 引用格式无效")
                        root_id = str(lod_spec.get("root_id") or "")
                        rel_path = str(lod_spec.get("relative_path") or "")
                        source_ref, real_path = tasks.source_registry.build_source_ref(root_id, rel_path)
                        if real_path.suffix.lower() != ".ply":
                            raise ValueError("仅接收 Gaussian PLY 层级文件")
                        layout = read_layout(real_path)
                        size = real_path.stat().st_size
                        if size == 0 or layout.count == 0:
                            raise ValueError("LOD PLY 为空")
                        lods.append({
                            "level": level,
                            "name": real_path.name,
                            "path": "",
                            "source_ref": source_ref,
                            "bytes": size,
                            "count": layout.count,
                        })
                    default_name = lods[0]["name"]

                header_geo = read_ply_coordinates(tasks.resolve_lod_path(directory, lods[0]))
                if (not header_geo["epsg"] or any(v is None for v in header_geo["offset"])) and manifest_geo:
                    header_geo = manifest_geo
                supplied = model_spec.get("coordinates")
                coordinate_inputs.append(supplied if isinstance(supplied, dict) else None)
                confirmed = supplied.get("confirmed") if isinstance(supplied, dict) and "confirmed" in supplied else bool(
                    header_geo["epsg"] and all(value is not None for value in header_geo["offset"]))
                epsg = supplied.get("epsg") if isinstance(supplied, dict) and "epsg" in supplied else header_geo["epsg"]
                offset = supplied.get("offset") if isinstance(supplied, dict) and "offset" in supplied else header_geo["offset"]
                if not isinstance(confirmed, bool) or not isinstance(epsg, str) or not isinstance(offset, list) or len(offset) != 3:
                    raise ValueError("模型坐标输入无效")
                if confirmed:
                    try:
                        resolved_offset = [float(value) if value is not None and str(value).strip() else math.nan for value in offset]
                    except (TypeError, ValueError) as error:
                        raise ValueError("已确认模型的 offset 无效") from error
                    if not epsg.isdecimal() or not 0 < int(epsg) < 1000000 or any(not math.isfinite(value) for value in resolved_offset):
                        raise ValueError("已确认模型必须填写有效 EPSG 和完整 offset")
                else:
                    resolved_offset = None
                    epsg = ""
                status["models"].append({
                    "name": str(model_spec.get("name") or default_name),
                    "lods": lods,
                    "epsg": epsg,
                    "offset": resolved_offset,
                    "source": header_geo["source"],
                    "correction": [0, 0, 0],
                    "rotation": [1, 0, 0, 0],
                    "axes": [1, 2, 3],
                    "unit": "m",
                    "scale": 1.0,
                    "confirmed": False,
                })
            status["level_count"] = level_count
            for level in range(level_count):
                for model in status["models"]:
                    read_layout(tasks.resolve_lod_path(directory, model["lods"][level]))
            known = {model["epsg"] for model in status["models"] if model["offset"] is not None}
            if any(not CRS.from_epsg(code).is_projected for code in known):
                raise ValueError("已确认 EPSG 必须是投影坐标系")
            target = status["models"][target_model]
            if len(known) > 1 and not target["epsg"]:
                raise ValueError("请先指定目标模型的投影 EPSG 和原点")
            conversions = []
            for idx, model in enumerate(status["models"]):
                if not target["epsg"] or not model["epsg"] or model["epsg"] == target["epsg"]:
                    continue
                supplied = coordinate_inputs[idx] or {}
                if supplied.get("convert_to") != target["epsg"]:
                    raise ValueError("模型 EPSG 不一致，请确认自动转换到目标 EPSG")
                settings = supplied.get("source_settings", {})
                if not isinstance(settings, dict):
                    raise ValueError("源模型轴向和单位无效")
                model_transform(settings)
                transform = projection(model["epsg"], target["epsg"])
                projected = [*transform.transform(*model["offset"][:2], errcheck=True), model["offset"][2]]
                conversions.append((idx, model, settings, transform, projected))
            for idx, model, settings, transform, projected in conversions:
                model["source_geography"] = {"epsg": model["epsg"], "offset": model["offset"], "settings": settings}
                for level_idx, level_item in enumerate(model["lods"]):
                    source = tasks.resolve_lod_path(directory, level_item)
                    output = directory / "projected" / f"model-{idx}" / f"lod-{level_idx}.projected.ply"
                    output.parent.mkdir(parents=True, exist_ok=True)
                    size, digest = await asyncio.to_thread(
                        reproject_lod, source, output, transform, model["offset"], projected, target["epsg"], settings,
                    )
                    level_item.update(source_bytes=level_item.get("bytes"),
                                      source_sha256=level_item.get("sha256"),
                                      path=output.relative_to(directory).as_posix(), bytes=size, sha256=digest)
                model.update(epsg=target["epsg"], offset=projected)
            write_status(directory, status)
            return _present_merge(directory, status, [])
        except SourceAccessError as error:
            shutil.rmtree(directory, ignore_errors=True)
            raise HTTPException(status_code=403, detail=str(error)) from error
        except (OSError, ValueError, ProjError, OverflowError, struct.error, DatasetFormatError) as error:
            shutil.rmtree(directory, ignore_errors=True)
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.get("")
    def list_merges(workspace: str) -> list[dict]:
        target = workspace_id(workspace)
        result = []
        if tasks.root.is_dir():
            for directory in tasks.root.iterdir():
                try:
                    status = read_status(directory)
                    authorize_resource(status)
                    if status["workspace_id"] == target:
                        result.append(_present_merge(directory, status))
                except (OSError, ValueError, HTTPException):
                    continue
        return sorted(result, key=lambda item: item["created_at_unix"], reverse=True)

    @router.get("/{task_id}")
    def get_merge(task_id: str) -> dict:
        directory, status = tasks.read(task_id)
        completed_list = matching_completed_levels(directory, status)
        presented = _present_merge(directory, status, completed_list)
        completed = {item["level"]: item for item in completed_list}
        progress = {item["level"]: dict(item) for item in presented.get("level_progress", [])}
        merge_active = presented.get("merge_status") in {"queued", "running", "cancelling"}
        for level in range(status["level_count"]):
            item = progress.setdefault(level, {"level": level, "status": "not_selected", "processed": 0, "total": 0})
            if level in completed and item["status"] == "not_selected":
                item["status"] = "ready"
            elif not merge_active and level not in completed and item["status"] == "ready":
                item["status"] = "not_selected"
        cache_ready_file = False
        if presented.get("cache_status") == "ready" and presented.get("cache_path"):
            try:
                cache_ready_file = resolve_output_path(directory, presented["cache_path"]).is_file()
            except (OSError, ValueError):
                cache_ready_file = False
        cache_url = (f"/merge-resources/{task_id}/{status['resource_token']}/{presented['cache_path']}"
                     if cache_ready_file else None)
        sorted_completed = [completed[level] for level in sorted(completed)]
        can_derive_lods = len(sorted_completed) == 1 and int(sorted_completed[0]["level"]) == 0
        return {**presented,
                "merged_lods": sorted_completed,
                "level_progress": [progress[level] for level in range(status["level_count"])],
                "partial_lod_downloads": True,
                "cache_url": cache_url,
                "existing_lod_count": len(sorted_completed),
                "can_derive_lods": can_derive_lods}

    @router.get("/{task_id}/origin")
    def get_origin(task_id: str) -> dict:
        _, status = tasks.read(task_id)
        target = status["models"][status.get("target_model", 0)]
        epsg = status.get("scene_epsg", target["epsg"])
        projected = status.get("scene_origin", target["offset"])
        geographic = None
        if epsg and projected is not None:
            lon, lat = Transformer.from_crs(CRS.from_epsg(int(epsg)), 4326, always_xy=True).transform(
                projected[0], projected[1])
            geographic = [lon, lat, projected[2]]
        return {"epsg": epsg, "projected": projected, "wgs84": geographic}

    @router.put("/{task_id}/origin")
    def save_origin(task_id: str, payload: dict) -> dict:
        directory, status = tasks.read(task_id)
        if status["merge_status"] in {"queued", "running"} or status["cache_status"] in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="处理期间不能修改目标地理锚点")
        if task_id in tasks.readers:
            raise HTTPException(status_code=409, detail="成果下载期间不能修改目标地理锚点")
        if payload.get("mode") == "reset":
            if set(payload) != {"mode"}:
                raise HTTPException(status_code=422, detail="目标坐标输入无效")
            if "scene_epsg" not in status and "scene_origin" not in status:
                return get_origin(task_id)
            status.pop("scene_epsg", None)
            status.pop("scene_origin", None)
            status.update(merge_status="editing", merged_lods=[], level_progress=[],
                          cache_status="not_requested", cache_path=None)
            write_status(directory, status)
            return get_origin(task_id)
        epsg = payload.get("epsg")
        values = payload.get("values")
        mode = payload.get("mode")
        if not isinstance(epsg, str) or not epsg.isdecimal() or not isinstance(values, list) or len(values) != 3 or \
                any(type(value) not in (int, float) or not math.isfinite(value) for value in values) or \
                mode not in {"projected", "wgs84"}:
            raise HTTPException(status_code=422, detail="目标坐标输入无效")
        try:
            crs = CRS.from_epsg(int(epsg))
            if not crs.is_projected:
                raise ValueError("EPSG 必须是投影坐标系")
            if any(model["epsg"] and model["offset"] is not None and model["epsg"] != epsg
                   for model in status["models"]):
                raise ValueError("目标 EPSG 必须与已确认的模型投影编码一致")
            if mode == "wgs84":
                lon, lat, height = values
                if not -180 <= lon <= 180 or not -90 <= lat <= 90:
                    raise ValueError("经纬度超出有效范围")
                east, north = Transformer.from_crs(4326, crs, always_xy=True).transform(lon, lat)
                projected = [east, north, height]
            else:
                projected = values
            if not all(math.isfinite(value) for value in projected):
                raise ValueError("坐标转换结果无效")
        except (ValueError, TypeError, CRSError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        target = status["models"][status.get("target_model", 0)]
        current_epsg = status.get("scene_epsg", target["epsg"])
        current_origin = status.get("scene_origin", target["offset"])
        if current_epsg == epsg and current_origin is not None and all(
                abs(a - b) <= 0.00005 for a, b in zip(current_origin, projected)):
            return get_origin(task_id)
        status["scene_epsg"] = epsg
        status["scene_origin"] = projected
        status.update(merge_status="editing", merged_lods=[], level_progress=[],
                      cache_status="not_requested", cache_path=None)
        write_status(directory, status)
        return get_origin(task_id)

    @router.put("/{task_id}/regions")
    def save_regions(task_id: str, payload: dict) -> dict:
        directory, status = tasks.read(task_id)
        if status["merge_status"] == "running":
            raise HTTPException(status_code=409, detail="合并正在执行")
        if task_id in tasks.readers:
            raise HTTPException(status_code=409, detail="合并成果正在下载")
        if status["cache_status"] in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="流式生成期间不能修改范围")
        before = json.dumps({"regions": status["regions"], "axes": status["axes"],
                            "target_model": status.get("target_model", 0),
                            "units_confirmed": status.get("units_confirmed", False), "corrections":
                            [model["correction"] for model in status["models"]], "rotations":
                            [model.get("rotation", [1, 0, 0, 0]) for model in status["models"]],
                            "registration_matrices": [model.get("registration_matrix") for model in status["models"]],
                            "model_settings": [{key: model.get(key) for key in ("axes", "unit", "scale", "confirmed")}
                                               for model in status["models"]]}, sort_keys=True)
        regions = payload.get("regions")
        corrections = payload.get("corrections")
        rotations = payload.get("rotations", [model.get("rotation", [1, 0, 0, 0]) for model in status["models"]])
        registration_matrices = payload.get("registration_matrices", [model.get("registration_matrix") for model in status["models"]])
        axes = payload.get("axes")
        units_confirmed = payload.get("units_confirmed")
        model_settings = payload.get("model_settings")
        target_model = payload.get("target_model", status.get("target_model", 0))
        try:
            if not isinstance(regions, list) or len(regions) > 200:
                raise ValueError("裁剪范围无效")
            validate_regions(regions, len(status["models"]))
            if not isinstance(axes, list) or sorted(abs(value) for value in axes if isinstance(value, int)) != [1, 2, 3]:
                raise ValueError("东北上轴向无效")
            if not isinstance(units_confirmed, bool):
                raise ValueError("请确认文件 XYZ 与投影坐标单位及高度基准")
            if model_settings is not None:
                if not isinstance(model_settings, list) or len(model_settings) != len(status["models"]):
                    raise ValueError("模型单位与轴向设置数量不匹配")
                for model, setting in zip(status["models"], model_settings):
                    if not isinstance(setting, dict) or not isinstance(setting.get("confirmed"), bool):
                        raise ValueError("请分别确认每个模型的单位、比例与上方向")
                    checked = {"axes": setting.get("axes"), "unit": setting.get("unit"),
                               "scale": setting.get("scale"), "confirmed": setting["confirmed"]}
                    model_transform(checked)
                    model.update(checked)
                units_confirmed = all(model["confirmed"] for model in status["models"])
                axes = list(model_transform(status["models"][target_model])[0])
            else:
                for model in status["models"]:
                    model.update(axes=list(axes), unit="m", scale=1.0, confirmed=units_confirmed)
            if type(target_model) is not int or not 0 <= target_model < len(status["models"]):
                raise ValueError("目标模型无效")
            if not isinstance(corrections, list) or len(corrections) != len(status["models"]):
                raise ValueError("模型校正数量不匹配")
            for model, correction in zip(status["models"], corrections):
                if not isinstance(correction, list) or len(correction) != 3 or not all(
                        isinstance(value, (int, float)) and abs(value) < 1e9 for value in correction):
                    raise ValueError("模型校正平移无效")
                model["correction"] = correction
            if not isinstance(rotations, list) or len(rotations) != len(status["models"]):
                raise ValueError("模型校正旋转数量不匹配")
            for model, rotation in zip(status["models"], rotations):
                if not isinstance(rotation, list) or len(rotation) != 4 or not all(
                        isinstance(value, (int, float)) and math.isfinite(value) for value in rotation) or \
                        abs(sum(value * value for value in rotation) - 1) > 1e-4:
                    raise ValueError("模型校正旋转无效")
                model["rotation"] = rotation
            if not isinstance(registration_matrices, list) or len(registration_matrices) != len(status["models"]):
                raise ValueError("配准矩阵数量不匹配")
            if registration_matrices[target_model] is not None:
                raise ValueError("配准矩阵只能作用于待合入模型；切换目标前请先清除矩阵")
            for index, (model, matrix) in enumerate(zip(status["models"], registration_matrices)):
                registration_components(matrix)
                if matrix is not None and model.get("offset") is not None:
                    raise ValueError("已有坐标的模型无需输入配准矩阵")
                if matrix is None:
                    model.pop("registration_matrix", None)
                else:
                    model["registration_matrix"] = matrix
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        previous_target = status.get("target_model", 0)
        if target_model != previous_target:
            status.pop("scene_origin", None)
            status.pop("scene_epsg", None)
            def projected_shift(model_index: int, reference_index: int) -> list[float]:
                model_offset = status["models"][model_index]["offset"]
                reference_offset = status["models"][reference_index]["offset"]
                if model_offset is None or reference_offset is None:
                    return [0.0, 0.0, 0.0]
                return [model_offset[axis] - reference_offset[axis] for axis in range(3)]

            old_positions = []
            for index, model in enumerate(status["models"]):
                model_axes, factor = model_transform(model, tuple(axes))
                shift = scene_vector(model["correction"], model_axes, factor)
                old_positions.append([shift[axis] + projected_shift(index, previous_target)[axis]
                                      for axis in range(3)])
            base = old_positions[target_model]
            for index, model in enumerate(status["models"]):
                corrected = [old_positions[index][axis] - base[axis] -
                             projected_shift(index, target_model)[axis] for axis in range(3)]
                model_axes, factor = model_transform(model, tuple(axes))
                model["correction"] = file_vector(corrected, model_axes, factor)
            east, north = base[:2]
            regions = [dict(region, polygon=[
                [point[0] - east, point[1] - north]
                for point in region["polygon"]]) for region in regions]
        status["regions"] = regions
        status["axes"] = axes
        status["units_confirmed"] = units_confirmed
        status["target_model"] = target_model
        after = json.dumps({"regions": status["regions"], "axes": status["axes"],
                           "target_model": status["target_model"],
                           "units_confirmed": status["units_confirmed"], "corrections":
                           [model["correction"] for model in status["models"]], "rotations":
                           [model.get("rotation", [1, 0, 0, 0]) for model in status["models"]],
                           "registration_matrices": [model.get("registration_matrix") for model in status["models"]],
                           "model_settings": [{key: model.get(key) for key in ("axes", "unit", "scale", "confirmed")}
                                              for model in status["models"]]}, sort_keys=True)
        if before != after:
            status.update(merge_status="editing", cache_status="not_requested", merged_lods=[], level_progress=[])
        if status["merge_status"] == "editing" and status.get("merge_path"):
            previous_merge_path = status["merge_path"]
            if restore_completed_merge(directory, status) and status["merge_path"] == previous_merge_path:
                cache_path = status.get("cache_path")
                if cache_path:
                    try:
                        validate_streamed_sog_directory(directory / cache_path)
                    except (OSError, DatasetFormatError):
                        pass
                    else:
                        status["cache_status"] = "ready"
        write_status(directory, status)
        return status

    _RAW_SAMPLE_CACHE: OrderedDict[tuple[str, int, int], list[tuple[float, float, float]]] = OrderedDict()
    _RAW_SAMPLE_CACHE_LOCK = threading.Lock()
    _RAW_SAMPLE_CACHE_LIMIT = 128

    def _sample_cache_file(cache_key: tuple[str, int, int]) -> Path:
        digest = hashlib.sha256(f"{cache_key[0]}|{cache_key[1]}|{cache_key[2]}".encode("utf-8")).hexdigest()
        return tasks.root / ".preview-sample-cache" / f"{digest}.f32"

    def _read_raw_preview_samples(source_path: Path) -> list[tuple[float, float, float]]:
        stat = source_path.stat()
        cache_key = (str(source_path.resolve()), stat.st_size, stat.st_mtime_ns)
        with _RAW_SAMPLE_CACHE_LOCK:
            cached = _RAW_SAMPLE_CACHE.get(cache_key)
            if cached is not None:
                _RAW_SAMPLE_CACHE.move_to_end(cache_key)
                return cached
        disk_cache = _sample_cache_file(cache_key)
        if disk_cache.is_file():
            try:
                blob = disk_cache.read_bytes()
                if len(blob) % 12 == 0:
                    raw_points = list(struct.iter_unpack("<3f", blob))
                    with _RAW_SAMPLE_CACHE_LOCK:
                        _RAW_SAMPLE_CACHE[cache_key] = raw_points
                        if len(_RAW_SAMPLE_CACHE) > _RAW_SAMPLE_CACHE_LIMIT:
                            _RAW_SAMPLE_CACHE.popitem(last=False)
                    return raw_points
            except OSError:
                pass
        layout = read_layout(source_path, require_geo=False)
        xyz = [layout.field(axis) for axis in "xyz"]
        count = min(layout.count, 30000)
        raw_points: list[tuple[float, float, float]] = []
        with layout.path.open("rb") as source:
            for index in range(count):
                row = index * layout.count // count
                source.seek(layout.data_start + row * layout.stride)
                raw = source.read(layout.stride)
                x = struct.unpack_from("<" + xyz[0][0], raw, xyz[0][1])[0]
                y = struct.unpack_from("<" + xyz[1][0], raw, xyz[1][1])[0]
                z = struct.unpack_from("<" + xyz[2][0], raw, xyz[2][1])[0]
                if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
                    raw_points.append((x, y, z))
        try:
            disk_cache.parent.mkdir(parents=True, exist_ok=True)
            tmp_cache = disk_cache.with_suffix(f".{uuid.uuid4().hex}.tmp")
            buf = bytearray(len(raw_points) * 12)
            for idx, (x, y, z) in enumerate(raw_points):
                struct.pack_into("<3f", buf, idx * 12, x, y, z)
            tmp_cache.write_bytes(buf)
            tmp_cache.replace(disk_cache)
        except OSError:
            pass
        with _RAW_SAMPLE_CACHE_LOCK:
            _RAW_SAMPLE_CACHE[cache_key] = raw_points
            if len(_RAW_SAMPLE_CACHE) > _RAW_SAMPLE_CACHE_LIMIT:
                _RAW_SAMPLE_CACHE.popitem(last=False)
        return raw_points

    _MAX_TOTAL_PREVIEW_POINTS = 240_000
    _MIN_MODEL_PREVIEW_POINTS = 3_000

    def _sample_preview_from_sources(directory: Path, status: dict, level: int | None = None) -> dict:
        origin = status["models"][status.get("target_model", 0)]["offset"]
        axes = status["axes"]
        model_count = max(1, len(status["models"]))
        per_model_limit = max(_MIN_MODEL_PREVIEW_POINTS, min(30000, _MAX_TOTAL_PREVIEW_POINTS // model_count))
        models = []
        for model_number, model in enumerate(status["models"]):
            model_axes, factor = model_transform(model, tuple(axes))
            registration_matrix = model.get("registration_matrix")
            source_path = tasks.resolve_lod_path(directory, model["lods"][level if level is not None else -1])
            if level is None and model.get("stream_path"):
                preview_path = directory / "preview" / f"stream-{model_number}.ply"
                if not preview_path.is_file():
                    extracted = directory / "preview" / f"stream-{model_number}"
                    _safe_extract(directory / model["stream_path"], extracted)
                    entrypoint = extracted / model["stream_entrypoint"]
                    validate_streamed_sog_directory(entrypoint)
                    metadata = json.loads(entrypoint.read_text(encoding="utf-8-sig"))
                    level_count = metadata["lodLevels"]
                    preview_path.parent.mkdir(parents=True, exist_ok=True)
                    result = subprocess.run([*tasks.converter, "--select-lod", str(level_count - 1),
                                             str(entrypoint), str(preview_path)], capture_output=True,
                                            text=True, encoding="utf-8", errors="replace", timeout=3600,
                                            check=False)
                    if result.returncode:
                        raise ValueError(result.stderr.strip() or "流式预览解码失败")
                source_path = preview_path
            raw_points = _read_raw_preview_samples(source_path)
            if len(raw_points) > per_model_limit:
                total_raw = len(raw_points)
                raw_points = [raw_points[i * total_raw // per_model_limit] for i in range(per_model_limit)]
            shift = scene_vector(model["correction"], model_axes, factor)
            if registration_matrix is None and model["offset"] is not None and origin is not None:
                shift = [value + model["offset"][axis] - origin[axis]
                         for axis, value in enumerate(shift)]
            rotation = model.get("rotation", [1, 0, 0, 0])
            identity_rot = tuple(rotation) == (1, 0, 0, 0) or tuple(rotation) == (1.0, 0.0, 0.0, 0.0)
            sx, sy, sz = shift
            if registration_matrix is None and identity_rot and model_axes == (1, 2, 3) and factor == 1.0:
                points = [[round(px + sx, 3), round(py + sy, 3), round(pz + sz, 3)] for px, py, pz in raw_points]
            else:
                points = []
                for source_point in raw_points:
                    scene_point = rotate_point(rotation,
                                               apply_registration(registration_matrix,
                                                                  scene_vector(source_point, model_axes, factor)))
                    points.append([
                        round(scene_point[0] + sx, 3),
                        round(scene_point[1] + sy, 3),
                        round(scene_point[2] + sz, 3),
                    ])
            models.append(points)
        return {"models": models}

    def sample_preview(directory: Path, status: dict, level: int | None = None) -> dict:
        try:
            result = _sample_preview_from_sources(directory, status, level)
        except (OSError, ValueError, KeyError, IndexError):
            if level is None:
                archived = load_archived_merge_preview(directory)
                if archived is not None:
                    return archived
            raise
        if level is None:
            try:
                save_merge_preview_samples(directory, status, result["models"])
            except OSError:
                pass
        return result

    def _merge_busy_reason(task_id: str, status: dict) -> str | None:
        if status.get("merge_status") in {"queued", "running"}:
            return "合并计算正在进行中，暂时无法释放文件"
        if status.get("cache_status") in {"queued", "running"}:
            return "流式缓存正在生成中，暂时无法释放文件"
        if task_id in tasks.readers:
            return "成果正在下载中，暂时无法释放文件"
        return None

    @router.get("/{task_id}/recipe")
    def get_merge_recipe(task_id: str) -> dict:
        _, status = tasks.read(task_id)
        return export_merge_recipe(status)

    @router.post("/{task_id}/apply-recipe")
    def apply_merge_recipe(task_id: str, payload: dict) -> dict:
        directory, status = tasks.read(task_id)
        if status.get("merge_status") in {"queued", "running"} or status.get("cache_status") in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="处理期间不能套用边界配方")
        recipe = payload.get("recipe")
        role_binding = payload.get("role_binding")
        if not isinstance(recipe, dict) or not isinstance(role_binding, dict):
            raise HTTPException(status_code=422, detail="请提供有效的 recipe 与 role_binding")
        allow_unverified = payload.get("allow_unverified", False)
        committed = payload.get("commit", True)
        if type(allow_unverified) is not bool or type(committed) is not bool:
            raise HTTPException(status_code=422, detail="allow_unverified 与 commit 必须为布尔值")
        try:
            mapped = apply_merge_recipe_to_status(
                recipe,
                status,
                role_binding,
                check_points=payload.get("check_points"),
                max_residual_m=payload.get("max_residual_m", 0.5),
                allow_unverified=allow_unverified,
            )
            if committed and not mapped["alignment"]["crs_mapped"]:
                raise ValueError("未核验坐标系对齐的配方仅允许预览（commit=false），禁止直接写入任务")
            if committed:
                validate_regions(mapped["regions"], len(status["models"]))
        except (ValueError, ProjError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        if committed:
            status["target_model"] = mapped["target_model"]
            status["regions"] = mapped["regions"]
            status.update(merge_status="editing", merged_lods=[], level_progress=[], cache_status="not_requested", cache_path=None)
            write_status(directory, status)
        return {
            "task_id": task_id,
            "committed": committed,
            **mapped,
        }

    @router.post("/{task_id}/archive")
    async def archive_merge(task_id: str) -> dict:
        directory, status = tasks.read(task_id)
        try:
            archive = await asyncio.to_thread(ensure_merge_archive, directory, status, _sample_preview_from_sources)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        completed_list = matching_completed_levels(directory, status)
        return {
            "task_id": task_id,
            "archive": archive,
            "capabilities": compute_merge_capabilities(
                directory, status, completed_list, resolve_lod=lambda d, entry: tasks.resolve_lod_path(d, entry),
            ),
        }

    @router.get("/{task_id}/release-plan")
    def merge_release_plan(task_id: str) -> dict:
        directory, status = tasks.read(task_id)
        completed_list = matching_completed_levels(directory, status)
        caps = compute_merge_capabilities(
            directory, status, completed_list, resolve_lod=lambda d, entry: tasks.resolve_lod_path(d, entry),
        )
        busy_reason = _merge_busy_reason(task_id, status)
        return build_release_plan(
            directory, "gaussian_merge", caps, busy=bool(busy_reason), busy_reason=busy_reason, status=status,
        )

    @router.post("/{task_id}/release")
    async def release_merge(task_id: str, payload: dict) -> dict:
        scopes = payload.get("scopes")
        if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes):
            raise HTTPException(status_code=422, detail="请指定要释放的 scopes 列表")
        confirm_discard = payload.get("confirm_discard_results", False)
        if type(confirm_discard) is not bool:
            raise HTTPException(status_code=422, detail="confirm_discard_results 必须为布尔值")
        async with tasks.task_lock(task_id):
            directory, status = tasks.read(task_id)
            busy_reason = _merge_busy_reason(task_id, status)
            if busy_reason:
                raise HTTPException(status_code=409, detail=busy_reason)
            completed_list = matching_completed_levels(directory, status)
            caps = compute_merge_capabilities(
                directory, status, completed_list, resolve_lod=lambda d, entry: tasks.resolve_lod_path(d, entry),
            )
            try:
                effective = collect_effective_release_targets(directory, "gaussian_merge", scopes, status=status)
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            if not caps["archive_ready"]:
                try:
                    await asyncio.to_thread(ensure_merge_archive, directory, status, _sample_preview_from_sources)
                except ValueError as error:
                    raise HTTPException(status_code=422, detail=str(error)) from error
            elif effective["touches_results"]:
                await asyncio.to_thread(refresh_merge_archive_manifests, directory, status)
            caps = compute_merge_capabilities(
                directory, status, completed_list, resolve_lod=lambda d, entry: tasks.resolve_lod_path(d, entry),
            )
            if not caps["archive_ready"]:
                raise HTTPException(status_code=422, detail="归档索引尚未就绪，已阻止释放操作")
            try:
                report = await asyncio.to_thread(
                    execute_task_release,
                    directory,
                    "gaussian_merge",
                    scopes,
                    confirm_discard_results=confirm_discard,
                    external_verifications=payload.get("external_verifications"),
                    status=status,
                )
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            _, status = tasks.read(task_id)
            next_completed = matching_completed_levels(directory, status)
            if effective["touches_results"] or not next_completed:
                _reconcile_merge_result_state(directory, status, next_completed, mutate=True)
            status["last_release_at_unix"] = time.time()
            write_status(directory, status)
            return {
                "task_id": task_id,
                **report,
                "capabilities": compute_merge_capabilities(
                    directory, status, next_completed, resolve_lod=lambda d, entry: tasks.resolve_lod_path(d, entry),
                ),
            }

    @router.get("/{task_id}/preview")
    async def preview(task_id: str, level: int | None = None) -> dict:
        directory, status = tasks.read(task_id)
        if level is not None and (level < 0 or level >= len(status["models"][0]["lods"])):
            raise HTTPException(status_code=404, detail="LOD 层级不存在")
        try:
            return await asyncio.to_thread(sample_preview, directory, status, level)
        except FileNotFoundError as error:
            raise HTTPException(status_code=404, detail="预览所需的源模型文件不存在或已释放") from error

    @router.get("/{task_id}/lod/{level}/{model}")
    def source_lod(task_id: str, level: int, model: int) -> FileResponse:
        directory, status = tasks.read(task_id)
        if model < 0 or model >= len(status["models"]) or level < 0 or \
                level >= len(status["models"][model]["lods"]):
            raise HTTPException(status_code=404, detail="模型或 LOD 层级不存在")
        try:
            source = tasks.resolve_lod_path(directory, status["models"][model]["lods"][level])
        except (FileNotFoundError, SourceAccessError) as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        if not source.is_file():
            raise HTTPException(status_code=404, detail="源模型文件不存在或已释放")
        return _ProtectedMergeFileResponse(source, tasks=tasks, task_id=task_id,
                                           media_type="application/octet-stream")

    @router.get("/{task_id}/preview-merged/{level}")
    async def preview_merged(task_id: str, level: int) -> dict:
        directory, status = tasks.read(task_id)
        entry = next((item for item in matching_completed_levels(directory, status) if item["level"] == level), None)
        if status["merge_status"] != "ready" or entry is None:
            raise HTTPException(status_code=404, detail="合并 LOD 尚未就绪")
        layout = read_layout(resolve_output_path(directory, entry["path"]))
        xyz = [layout.field(axis) for axis in "xyz"]
        axes, factor = model_transform(status["models"][status.get("target_model", 0)],
                                       tuple(status["axes"]))

        def collect() -> dict:
            count = min(layout.count, 30000)
            points = []
            with layout.path.open("rb") as source:
                for index in range(count):
                    source.seek(layout.data_start + (index * layout.count // count) * layout.stride)
                    raw = source.read(layout.stride)
                    point = [struct.unpack_from("<" + code, raw, position)[0] for code, position in xyz]
                    if all(math.isfinite(value) for value in point):
                        points.append(scene_vector(point, axes, factor))
            return {"models": [points]}

        return await asyncio.to_thread(collect)

    def _file_sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()

    def _verify_reattach_candidate(
        candidate_path: Path,
        model: dict,
        lod_entry: dict,
        level: int,
        staging_dir: Path,
        *,
        precomputed_size: int | None = None,
        precomputed_sha256: str | None = None,
    ) -> dict:
        """Strictly verify a user-selected PLY matches the original model LOD; reproject into staging if needed."""
        if candidate_path.suffix.lower() != ".ply" or not candidate_path.is_file():
            raise ValueError(f"LOD {level} 必须选择有效的 .ply 文件")
        actual_size = precomputed_size if precomputed_size is not None else candidate_path.stat().st_size
        layout = read_layout(candidate_path)
        if actual_size <= 0 or layout.count <= 0 or actual_size != layout.data_start + layout.count * layout.stride:
            raise ValueError(f"LOD {level} PLY 文件不完整或格式无效")
        expected_count = lod_entry.get("count")
        if isinstance(expected_count, int) and expected_count > 0 and layout.count != expected_count:
            raise ValueError(
                f"LOD {level} 高斯数量不一致（期望 {expected_count:,}，所选文件为 {layout.count:,}），请确认是否选错了模型或层级"
            )
        expected_sha = lod_entry.get("sha256")
        expected_bytes = lod_entry.get("bytes")
        source_geo = model.get("source_geography")

        # Fast-reject when no reprojection applies and file size already differs
        if not source_geo and isinstance(expected_bytes, int) and expected_bytes > 0 and actual_size != expected_bytes:
            raise ValueError(
                f"LOD {level} 文件大小不一致（期望 {expected_bytes:,} 字节，所选文件为 {actual_size:,} 字节），请确认是否选错了模型或层级"
            )

        actual_sha = precomputed_sha256 if precomputed_sha256 is not None else _file_sha256(candidate_path)

        # Case 1: Candidate directly matches the effective input fingerprint (non-reprojected original, or already-projected PLY)
        if expected_sha:
            if hmac.compare_digest(actual_sha, str(expected_sha)):
                if isinstance(expected_bytes, int) and expected_bytes > 0 and actual_size != expected_bytes:
                    raise ValueError(f"LOD {level} 文件大小与原始记录不一致")
                return {"mode": "direct", "bytes": actual_size, "sha256": actual_sha, "count": layout.count}

            # Case 2: Model was originally reprojected from source_geography; verify original & rebuild effective projected PLY
            if isinstance(source_geo, dict) and source_geo.get("epsg") and source_geo.get("offset") is not None:
                expected_source_sha = lod_entry.get("source_sha256")
                if expected_source_sha and not hmac.compare_digest(actual_sha, str(expected_source_sha)):
                    raise ValueError(
                        f"LOD {level} 所选文件与原模型指纹（SHA-256）不一致，请确认是否选错了模型或层级"
                    )
                settings = source_geo.get("settings") or {}
                target_epsg = str(model.get("epsg") or "")
                projected_offset = model.get("offset")
                if not target_epsg or projected_offset is None:
                    raise ValueError(f"LOD {level} 缺少目标投影参数，无法核验重投影一致性")
                transform = projection(str(source_geo["epsg"]), target_epsg)
                staged_projected = staging_dir / f"lod-{level}.projected.ply"
                staged_projected.parent.mkdir(parents=True, exist_ok=True)
                proj_size, proj_sha = reproject_lod(
                    candidate_path,
                    staged_projected,
                    transform,
                    source_geo["offset"],
                    projected_offset,
                    target_epsg,
                    settings,
                )
                if not hmac.compare_digest(proj_sha, str(expected_sha)):
                    staged_projected.unlink(missing_ok=True)
                    raise ValueError(
                        f"LOD {level} 按原投影参数转换后与原记录指纹（SHA-256）不一致，请确认是否选错了模型或层级"
                    )
                return {
                    "mode": "reprojected",
                    "staged_projected": staged_projected,
                    "bytes": proj_size,
                    "sha256": proj_sha,
                    "source_bytes": actual_size,
                    "source_sha256": actual_sha,
                    "count": layout.count,
                }

            raise ValueError(
                f"LOD {level} 所选文件与原模型指纹（SHA-256）不一致，请确认是否选错了模型或层级"
            )

        # Case 3: Legacy task without recorded sha256 -> require exact bytes + count + coordinate match
        if isinstance(expected_bytes, int) and expected_bytes > 0 and actual_size != expected_bytes:
            raise ValueError(
                f"LOD {level} 文件大小不一致（期望 {expected_bytes:,} 字节，所选文件为 {actual_size:,} 字节），请确认是否选错了模型或层级"
            )
        header_geo = read_ply_coordinates(candidate_path)
        expected_epsg = str((source_geo or model).get("epsg") or "")
        if expected_epsg and header_geo.get("epsg") and str(header_geo["epsg"]) != expected_epsg:
            raise ValueError(
                f"LOD {level} 投影 EPSG 不一致（期望 EPSG:{expected_epsg}，所选文件为 EPSG:{header_geo['epsg']}）"
            )
        return {"mode": "direct", "bytes": actual_size, "sha256": actual_sha, "count": layout.count}

    @router.post("/{task_id}/models/{model_index}/reattach-host")
    async def reattach_model_from_host(task_id: str, model_index: int, payload: dict) -> dict:
        if not tasks.source_registry.enabled:
            raise HTTPException(status_code=403, detail="服务端未配置受控只读数据根目录")
        directory, status = tasks.read(task_id)
        if not 0 <= model_index < len(status.get("models", [])):
            raise HTTPException(status_code=404, detail="模型索引超出范围")
        raw_files = payload.get("files")
        if not isinstance(raw_files, list) or not raw_files:
            raise HTTPException(status_code=422, detail="请提供至少一个待挂载的 LOD 文件")
        level_count = int(status["level_count"])
        seen_levels: set[int] = set()
        requests_by_level: list[tuple[int, str, str]] = []
        for item in raw_files:
            if not isinstance(item, dict):
                raise HTTPException(status_code=422, detail="挂载文件条目格式无效")
            level = item.get("level")
            root_id = str(item.get("root_id") or "")
            relative_path = str(item.get("relative_path") or "")
            if type(level) is not int or not 0 <= level < level_count or level in seen_levels:
                raise HTTPException(status_code=422, detail="LOD 层级无效或重复")
            if not root_id or not relative_path:
                raise HTTPException(status_code=422, detail=f"LOD {level} 缺少 root_id 或 relative_path")
            seen_levels.add(level)
            requests_by_level.append((level, root_id, relative_path))

        model_snapshot = status["models"][model_index]
        staging_dir = directory / ".reattach-staging" / uuid.uuid4().hex
        staging_dir.mkdir(parents=True, exist_ok=True)
        try:
            def verify_all() -> dict[int, dict]:
                verified: dict[int, dict] = {}
                for level, root_id, relative_path in requests_by_level:
                    ref, path = tasks.source_registry.build_source_ref(root_id, relative_path)
                    check = _verify_reattach_candidate(
                        path,
                        model_snapshot,
                        model_snapshot["lods"][level],
                        level,
                        staging_dir,
                        precomputed_size=ref["expected_bytes"],
                    )
                    verified[level] = {**check, "source_ref": ref, "name": path.name}
                return verified

            try:
                verified_map = await asyncio.to_thread(verify_all)
            except SourceAccessError as error:
                raise HTTPException(status_code=403, detail=str(error)) from error
            except (OSError, ValueError, ProjError, OverflowError, struct.error) as error:
                raise HTTPException(status_code=422, detail=str(error)) from error

            async with tasks.task_lock(task_id):
                directory, latest = tasks.read(task_id)
                busy_reason = _merge_busy_reason(task_id, latest)
                if busy_reason:
                    raise HTTPException(status_code=409, detail=busy_reason)
                if not 0 <= model_index < len(latest.get("models", [])):
                    raise HTTPException(status_code=409, detail="任务模型结构已变更，请刷新后重试")
                target_lods = latest["models"][model_index]["lods"]
                for level, info in verified_map.items():
                    lod = target_lods[level]
                    if info["mode"] == "reprojected":
                        dest = directory / "projected" / f"model-{model_index}" / f"lod-{level}.projected.ply"
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        info["staged_projected"].replace(dest)
                        lod["path"] = dest.relative_to(directory).as_posix()
                        lod["source_ref"] = info["source_ref"]
                        lod["source_bytes"] = info["source_bytes"]
                        lod["source_sha256"] = info["source_sha256"]
                        lod["bytes"] = info["bytes"]
                        lod["sha256"] = info["sha256"]
                        lod.pop("editor_ref", None)
                    else:
                        # Clear stale local path so resolve_lod_path uses source_ref directly (zero-copy)
                        lod.pop("path", None)
                        lod.pop("editor_ref", None)
                        lod["source_ref"] = info["source_ref"]
                        lod["bytes"] = info["bytes"]
                        lod["sha256"] = info["sha256"]
                write_status(directory, latest)
                return _present_merge(directory, latest)
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)

    @router.post("/{task_id}/models/{model_index}/reattach-upload")
    async def reattach_model_from_upload(
        task_id: str,
        model_index: int,
        levels: Annotated[str, Form()],
        files: Annotated[list[UploadFile], File()],
    ) -> dict:
        directory, status = tasks.read(task_id)
        if not 0 <= model_index < len(status.get("models", [])):
            raise HTTPException(status_code=404, detail="模型索引超出范围")
        try:
            parsed_levels = json.loads(levels)
            level_count = int(status["level_count"])
            if (
                not isinstance(parsed_levels, list)
                or not parsed_levels
                or len(parsed_levels) != len(files)
                or len(set(parsed_levels)) != len(parsed_levels)
                or any(type(lvl) is not int or not 0 <= lvl < level_count for lvl in parsed_levels)
            ):
                raise ValueError("LOD 层级与上传文件数量不匹配或存在重复")
        except (ValueError, TypeError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

        model_snapshot = status["models"][model_index]
        staging_dir = directory / ".reattach-staging" / uuid.uuid4().hex
        staging_dir.mkdir(parents=True, exist_ok=True)
        try:
            verified_map: dict[int, dict] = {}
            for level, upload in zip(parsed_levels, files):
                if Path(upload.filename or "").suffix.lower() != ".ply":
                    raise HTTPException(status_code=422, detail=f"LOD {level} 仅接收 Gaussian PLY 文件")
                staged_raw = staging_dir / f"raw-lod-{level}.ply"
                size, digest = await save_upload_with_sha256(upload, staged_raw)
                try:
                    check = await asyncio.to_thread(
                        _verify_reattach_candidate,
                        staged_raw,
                        model_snapshot,
                        model_snapshot["lods"][level],
                        level,
                        staging_dir,
                        precomputed_size=size,
                        precomputed_sha256=digest,
                    )
                except (OSError, ValueError, ProjError, OverflowError, struct.error) as error:
                    raise HTTPException(status_code=422, detail=str(error)) from error
                verified_map[level] = {**check, "staged_raw": staged_raw}

            async with tasks.task_lock(task_id):
                directory, latest = tasks.read(task_id)
                busy_reason = _merge_busy_reason(task_id, latest)
                if busy_reason:
                    raise HTTPException(status_code=409, detail=busy_reason)
                if not 0 <= model_index < len(latest.get("models", [])):
                    raise HTTPException(status_code=409, detail="任务模型结构已变更，请刷新后重试")
                target_lods = latest["models"][model_index]["lods"]
                for level, info in verified_map.items():
                    lod = target_lods[level]
                    if info["mode"] == "reprojected":
                        dest = directory / "projected" / f"model-{model_index}" / f"lod-{level}.projected.ply"
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        info["staged_projected"].replace(dest)
                        lod["path"] = dest.relative_to(directory).as_posix()
                        lod["source_bytes"] = info["source_bytes"]
                        lod["source_sha256"] = info["source_sha256"]
                        lod["bytes"] = info["bytes"]
                        lod["sha256"] = info["sha256"]
                        lod.pop("source_ref", None)
                        lod.pop("editor_ref", None)
                    else:
                        dest = directory / "input" / f"model-{model_index}" / f"lod-{level}.ply"
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        info["staged_raw"].replace(dest)
                        lod["path"] = dest.relative_to(directory).as_posix()
                        lod["bytes"] = info["bytes"]
                        lod["sha256"] = info["sha256"]
                        lod.pop("source_ref", None)
                        lod.pop("editor_ref", None)
                write_status(directory, latest)
                return _present_merge(directory, latest)
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)

    @router.post("/{task_id}/pick-output-dir")
    async def pick_output_dir(task_id: str, request: Request, payload: dict | None = None) -> dict:
        tasks.read(task_id)
        body = payload or {}
        operation = str(body.get("operation") or "merge")
        if operation not in {"merge", "generate"}:
            raise HTTPException(status_code=422, detail="无效的输出操作类型")
        if not is_local_desktop_request(request):
            return {"supported": False, "cancelled": False}
        raw_dir = str(body.get("directory") or "").strip()
        if not raw_dir:
            return {"supported": True, "cancelled": False}
        picked = Path(raw_dir)
        try:
            check_directory_writable(picked)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        grant = output_grants.issue(task_id, operation, picked)
        return {
            "supported": True,
            "cancelled": False,
            "grant_token": grant.token,
            "display_dir": str(grant.directory),
        }

    @router.post("/{task_id}/merge", status_code=202)
    async def start_merge(task_id: str, payload: dict | None = None) -> dict:
        async with tasks.task_lock(task_id):
            directory, status = tasks.read(task_id)
            if status["merge_status"] == "running":
                return _present_merge(directory, status)
            if task_id in tasks.readers:
                raise HTTPException(status_code=409, detail="合并成果正在下载")
            if status["cache_status"] in {"queued", "running"}:
                raise HTTPException(status_code=409, detail="流式生成期间不能重新合并")
            if not status.get("units_confirmed"):
                raise HTTPException(status_code=422, detail="请先确认文件 XYZ 与投影坐标单位及高度基准一致")
            selected = (payload or {}).get("levels", list(range(status["level_count"])))
            if not isinstance(selected, list) or not selected or any(type(level) is not int or
                    level < 0 or level >= status["level_count"] for level in selected) or len(set(selected)) != len(selected):
                raise HTTPException(status_code=422, detail="请选择有效的合并层级")
            raw_sh_degree = (payload or {}).get("output_sh_degree")
            if raw_sh_degree is not None and (type(raw_sh_degree) is not int or raw_sh_degree not in {0, 1, 2, 3}):
                raise HTTPException(status_code=422, detail="输出 SH 阶数仅支持 0、1、2 或 3")
            output_grant = (payload or {}).get("output_grant")
            selected.sort()
            for level in selected:
                for model in status["models"]:
                    try:
                        source_path = tasks.resolve_lod_path(directory, model["lods"][level])
                        if not source_path.is_file():
                            raise FileNotFoundError(str(model["lods"][level].get("path") or f"lod-{level}"))
                    except (FileNotFoundError, ValueError, SourceAccessError) as error:
                        raise HTTPException(
                            status_code=422,
                            detail=f"LOD {level} 原始输入文件已释放或不可用，无法重新合并：{error}",
                        ) from error
            if output_grant:
                try:
                    parent_dir = output_grants.consume(str(output_grant), task_id, "merge")
                    batch_id, batch_dir = create_exclusive_batch_dir(parent_dir, "merge", task_id)
                except (ValueError, OSError) as error:
                    raise HTTPException(status_code=422, detail=str(error)) from error
                register_output_batch(directory, batch_id, "merge", batch_dir)
                status["output_sh_degree"] = raw_sh_degree
                completed = []
                status["selected_levels"] = selected
                status["level_progress"] = [{"level": level, "status": "queued" if level in selected else "not_selected",
                                             "processed": 0, "total": 0} for level in range(status["level_count"])]
                status["merge_path"] = f"external/{batch_id}"
            else:
                if status.get("output_sh_degree") != raw_sh_degree:
                    status["merged_lods"] = []
                status["output_sh_degree"] = raw_sh_degree
                completed = matching_completed_levels(directory, status)
                ready_levels = {item["level"] for item in completed}
                status["selected_levels"] = selected
                status["level_progress"] = [{"level": level, "status": "ready" if level in ready_levels else
                                             "queued" if level in selected else "not_selected",
                                             "processed": 0, "total": 0} for level in range(status["level_count"])]
                status["merge_path"] = f"merged/{uuid.uuid4().hex}"
            status.update(merge_status="queued", merge_error=None, merged_lods=completed,
                          cache_status="not_requested", cache_path=None, pending_cache_path=None)
            write_status(directory, status)
            tasks.start(task_id, "merge")
            return _present_merge(directory, status, completed)

    @router.post("/{task_id}/cancel", status_code=202)
    async def cancel_merge(task_id: str) -> dict:
        directory, status = tasks.read(task_id)
        if status["merge_status"] not in {"queued", "running", "cancelling"}:
            raise HTTPException(status_code=409, detail="当前没有正在执行的合并任务")
        tasks.cancel(task_id)
        if task_id not in tasks.cancellations:
            status.update(merge_status="cancelled", merge_error="合并已终止")
            for item in status.get("level_progress", []):
                if item["status"] in {"queued", "running"}:
                    item["status"] = "cancelled"
            restore_completed_merge(directory, status)
        else:
            status["merge_status"] = "cancelling"
        write_status(directory, status)
        return status

    @router.post("/{task_id}/generate", status_code=202)
    async def generate(task_id: str, payload: dict | None = None) -> dict:
        async with tasks.task_lock(task_id):
            directory, status = tasks.read(task_id)
            if status["merge_status"] != "ready":
                raise HTTPException(status_code=409, detail="请先完成 PLY 合并")
            completed_list = matching_completed_levels(directory, status)
            if not completed_list:
                raise HTTPException(status_code=409, detail="合并成果已释放或不存在，请先重新合并 PLY")
            completed = {item["level"]: item for item in completed_list}
            if len(completed) > len(status.get("merged_lods", [])):
                status["merged_lods"] = [completed[level] for level in sorted(completed)]
                for item in status.get("level_progress", []):
                    if item["level"] in completed:
                        item["status"] = "ready"
                write_status(directory, status)
            try:
                validate_merged_levels(directory, status)
            except (OSError, ValueError) as error:
                raise HTTPException(status_code=422, detail=f"流式生成前校验失败：{error}") from error
            if status["cache_status"] in {"queued", "running"}:
                return _present_merge(directory, status, completed_list)
            try:
                parsed = parse_generate_options(payload, allow_lod_levels=True)
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            output_grant = (payload or {}).get("output_grant") if isinstance(payload, dict) else None
            if output_grant:
                try:
                    parent_dir = output_grants.consume(str(output_grant), task_id, "generate")
                    batch_id, batch_dir = create_exclusive_batch_dir(parent_dir, "streamed", task_id)
                except (ValueError, OSError) as error:
                    raise HTTPException(status_code=422, detail=str(error)) from error
                register_output_batch(directory, batch_id, "streamed", batch_dir)
                status["pending_cache_path"] = f"external/{batch_id}/lod-meta.json"
            else:
                status["pending_cache_path"] = f"streamed/{uuid.uuid4().hex}/lod-meta.json"
            status["pending_cache_options"] = {
                "backend": parsed["backend"],
                "quality": parsed["quality"],
                "lod_levels": parsed["lod_levels"],
            }
            status.update(cache_status="queued", cache_error=None)
            write_status(directory, status)
            tasks.start(task_id, "generate")
            return _present_merge(directory, status, completed_list)

    @router.get("/{task_id}/download/{kind}")
    def download(task_id: str, kind: str) -> StreamingResponse:
        directory, status = tasks.read(task_id)
        allowed_files: list[str] | None = None
        if kind == "ply" and status["merge_status"] == "ready":
            try:
                merge_path = status.get("merge_path") or "merged"
                root = resolve_output_path(directory, merge_path)
                if is_external_logical_path(merge_path):
                    allowed_files = registered_batch_files(directory, merge_path)
            except (OSError, ValueError) as error:
                raise HTTPException(status_code=404, detail="合并成果已释放或不可访问") from error
            if not root.is_dir() or not matching_completed_levels(directory, status):
                raise HTTPException(status_code=404, detail="合并成果已释放或尚未就绪")
        elif kind == "streamed" and status["cache_status"] == "ready" and status.get("cache_path"):
            try:
                cache_path = status["cache_path"]
                is_ext = is_external_logical_path(cache_path)
                cache_entry = resolve_output_path(directory, cache_path, require_registered_file=is_ext)
                if is_ext:
                    allowed_files = registered_batch_files(directory, cache_path)
            except (OSError, ValueError) as error:
                raise HTTPException(status_code=404, detail="流式缓存已释放或不可访问") from error
            if not cache_entry.is_file():
                raise HTTPException(status_code=404, detail="流式缓存已释放或尚未就绪")
            root = cache_entry.parent
        else:
            raise HTTPException(status_code=404, detail="成果尚未就绪")
        try:
            count, size = directory_zip_metadata(root, allowed_files)
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=404, detail="成果文件不可访问") from error
        return _ProtectedMergeResponse(stream_directory_zip(root, allowed_files), tasks=tasks, task_id=task_id,
                                      media_type="application/zip", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote('gaussian-merge-' + kind + '.zip')}",
            "X-Cache-File-Count": str(count), "X-Cache-Source-Bytes": str(size),
        })

    @router.get("/{task_id}/download/ply/{level}")
    def download_merged_lod(task_id: str, level: int) -> FileResponse:
        directory, status = tasks.read(task_id)
        entry = next((item for item in matching_completed_levels(directory, status) if item["level"] == level), None)
        if entry is None:
            raise HTTPException(status_code=404, detail="合并 LOD 尚未就绪")
        try:
            source = resolve_output_path(directory, entry["path"], require_registered_file=is_external_logical_path(entry["path"]))
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=404, detail="合并 PLY 文件不存在") from error
        if not source.is_file():
            raise HTTPException(status_code=404, detail="合并 PLY 文件不存在")
        layout = read_layout(source)
        if layout.count <= 0 or source.stat().st_size != layout.data_start + layout.count * layout.stride or \
                (entry and layout.count != entry["count"]):
            raise HTTPException(status_code=409, detail="合并 PLY 文件不完整")
        return _ProtectedMergeFileResponse(source, tasks=tasks, task_id=task_id,
                                           media_type="application/octet-stream",
                                           filename=f"gaussian-merge-lod-{level}.ply")

    return router


def create_merge_resource_router(tasks: MergeTasks) -> APIRouter:
    router = APIRouter()

    @router.get("/merge-resources/{task_id}/{token}/{resource_path:path}")
    def merge_resource(task_id: str, token: str, resource_path: str) -> FileResponse:
        directory = tasks.directory(task_id)
        status = read_status(directory)
        if not hmac.compare_digest(token, status.get("resource_token", "")) or \
                status.get("cache_status") != "ready" or not status.get("cache_path"):
            raise HTTPException(status_code=404, detail="流式缓存不存在")
        try:
            root = resolve_output_path(directory, status["cache_path"]).parent.resolve()
            norm_req = resource_path.replace("\\", "/")
            path = resolve_output_path(directory, norm_req, require_registered_file=is_external_logical_path(norm_req))
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=404, detail="流式缓存文件不存在") from error
        if (path != root and root not in path.parents) or not path.is_file() or \
                path.suffix.lower() not in {".json", ".webp", ".bin"}:
            raise HTTPException(status_code=404, detail="流式缓存文件不存在")
        media = {".json": "application/json", ".webp": "image/webp"}
        return _ProtectedMergeFileResponse(path, tasks=tasks, task_id=task_id,
                                           media_type=media.get(path.suffix.lower(), "application/octet-stream"))

    return router
