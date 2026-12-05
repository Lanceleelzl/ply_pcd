# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded, cooperatively cancellable async task manager for Document 57 GIM + Gaussian semantic segmentation."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from service.config import RUNTIME_ROOT
from service.gaussian_editor_rules import export_ply_by_labels
from service.gim_semantic import (
    ALGORITHM_VERSION,
    SemanticTaskCancelled,
    extract_semantic_entities,
    label_gaussian_ply,
)

MAX_CONCURRENT_TASKS = 2
MAX_RETAINED_TASKS = 16


def get_tasks_root() -> Path:
    path = RUNTIME_ROOT / "gim-semantic-tasks"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_ply_uploads_root() -> Path:
    path = RUNTIME_ROOT / "gim-semantic-uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


def validate_matrix_4x4(raw: Any) -> list[list[float]]:
    if not isinstance(raw, list) or len(raw) != 4:
        raise ValueError("配准矩阵必须为 4x4 二维数组")
    out: list[list[float]] = []
    for row in raw:
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError("配准矩阵每行必须包含 4 个数值")
        parsed = [float(v) for v in row]
        if not all(math.isfinite(v) for v in parsed):
            raise ValueError("配准矩阵包含非有限数值")
        out.append(parsed)
    return out


@dataclass
class SemanticTaskRecord:
    task_id: str
    dedup_key: str
    gim_digest: str
    status: str = "queued"  # queued | running | cancelling | cancelled | completed | failed
    progress: float = 0.0
    stage: str = "排队等待执行"
    done_items: int = 0
    total_items: int = 0
    entity_count: int = 0
    has_labels: bool = False
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    result_json_path: Path | None = None
    labels_path: Path | None = None
    source_ply_path: Path | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "gim_digest": self.gim_digest,
            "status": self.status,
            "progress": round(self.progress, 1),
            "stage": self.stage,
            "done_items": self.done_items,
            "total_items": self.total_items,
            "entity_count": self.entity_count,
            "has_labels": self.has_labels,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class GimSemanticTaskManager:
    """Thread-safe single-process async task coordinator for GIM + Gaussian semantic jobs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[str, SemanticTaskRecord] = {}
        self._semaphore = threading.Semaphore(MAX_CONCURRENT_TASKS)
        self._bg_tasks: set[asyncio.Task[None]] = set()

    def _compute_dedup_key(
        self,
        gim_digest: str,
        matrix: list[list[float]],
        bay_filter: str | None,
        device_types: list[str] | None,
        ply_path: Path | None,
    ) -> str:
        payload = {
            "v": ALGORITHM_VERSION,
            "gim": gim_digest,
            "m": [[round(v, 6) for v in r] for r in matrix],
            "bay": bay_filter or "",
            "dt": sorted(device_types or []),
            "ply": f"{ply_path.resolve()}:{ply_path.stat().st_size}" if ply_path and ply_path.is_file() else "",
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()

    def _prune_old_locked(self) -> None:
        if len(self._tasks) <= MAX_RETAINED_TASKS:
            return
        terminal = [
            t for t in self._tasks.values()
            if t.status in {"completed", "failed", "cancelled"}
        ]
        terminal.sort(key=lambda t: t.updated_at)
        for stale in terminal[: max(0, len(self._tasks) - MAX_RETAINED_TASKS)]:
            self._tasks.pop(stale.task_id, None)
            task_dir = get_tasks_root() / stale.task_id
            shutil.rmtree(task_dir, ignore_errors=True)

    def submit(
        self,
        scene_zip: Path,
        gim_digest: str,
        matrix: list[list[float]],
        bay_filter: str | None = None,
        device_types: list[str] | None = None,
        ply_path: Path | None = None,
    ) -> SemanticTaskRecord:
        dedup_key = self._compute_dedup_key(gim_digest, matrix, bay_filter, device_types, ply_path)
        with self._lock:
            for existing in self._tasks.values():
                if existing.dedup_key == dedup_key and existing.status in {"queued", "running", "completed"}:
                    if existing.status != "completed" or (existing.result_json_path and existing.result_json_path.is_file()):
                        return existing
            task_id = uuid.uuid4().hex[:16]
            record = SemanticTaskRecord(
                task_id=task_id,
                dedup_key=dedup_key,
                gim_digest=gim_digest,
                source_ply_path=ply_path,
            )
            self._tasks[task_id] = record
            self._prune_old_locked()

        coro = self._run_async(record, scene_zip, matrix, bay_filter, device_types, ply_path)
        bg = asyncio.create_task(coro)
        self._bg_tasks.add(bg)
        bg.add_done_callback(self._bg_tasks.discard)
        return record

    def get(self, task_id: str) -> SemanticTaskRecord | None:
        with self._lock:
            return self._tasks.get(task_id)

    def cancel(self, task_id: str) -> SemanticTaskRecord | None:
        with self._lock:
            rec = self._tasks.get(task_id)
            if not rec:
                return None
            if rec.status in {"queued", "running"}:
                rec.cancel_event.set()
                rec.status = "cancelling"
                rec.stage = "正在停止计算..."
                rec.updated_at = time.time()
            return rec

    def _update(self, rec: SemanticTaskRecord, **kwargs: Any) -> None:
        with self._lock:
            if rec.status in {"cancelled", "failed", "completed"}:
                return
            for k, v in kwargs.items():
                setattr(rec, k, v)
            rec.updated_at = time.time()

    async def _run_async(
        self,
        rec: SemanticTaskRecord,
        scene_zip: Path,
        matrix: list[list[float]],
        bay_filter: str | None,
        device_types: list[str] | None,
        ply_path: Path | None,
    ) -> None:
        await asyncio.to_thread(self._execute_blocking, rec, scene_zip, matrix, bay_filter, device_types, ply_path)

    def _execute_blocking(
        self,
        rec: SemanticTaskRecord,
        scene_zip: Path,
        matrix: list[list[float]],
        bay_filter: str | None,
        device_types: list[str] | None,
        ply_path: Path | None,
    ) -> None:
        acquired = False
        task_dir = get_tasks_root() / rec.task_id
        try:
            self._semaphore.acquire()
            acquired = True
            if rec.cancel_event.is_set():
                raise SemanticTaskCancelled("任务在启动前已取消")

            task_dir.mkdir(parents=True, exist_ok=True)
            self._update(rec, status="running", progress=5.0, stage="正在解析 GIM 装配树与几何体")

            has_ply = ply_path is not None and ply_path.is_file()
            gim_weight = 45.0 if has_ply else 90.0

            def on_gim_progress(done: int, total: int, stage: str) -> None:
                pct = 5.0 + (done / max(1, total)) * gim_weight
                self._update(rec, progress=pct, stage=stage, done_items=done, total_items=total)

            extraction = extract_semantic_entities(
                scene_zip,
                explicit_matrix_row_major=matrix,
                bay_filter=bay_filter or None,
                device_types_filter=set(device_types) if device_types else None,
                progress_cb=on_gim_progress,
                cancel_event=rec.cancel_event,
            )

            result_json = task_dir / "semantic_result.json"
            labels_file = task_dir / "semantic_labels.u16"

            if has_ply and ply_path is not None:
                self._update(rec, progress=50.0, stage="正在执行高斯逐点表面距离消歧赋标")

                def on_ply_progress(done: int, total: int) -> None:
                    pct = 50.0 + (done / max(1, total)) * 48.0
                    self._update(
                        rec,
                        progress=pct,
                        stage=f"正在对高斯点执行表面距离消歧（{done:,}/{total:,}）",
                        done_items=done,
                        total_items=total,
                    )

                meta = label_gaussian_ply(
                    ply_path,
                    extraction,
                    labels_file,
                    result_json,
                    progress=on_ply_progress,
                    cancel_event=rec.cancel_event,
                )
                meta["mode"] = "gaussian_disambiguated"
                meta["coordinate_space"] = "world_meters"
                meta["quaternion_order"] = "wxyz"
                result_json.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                entity_count = len(meta.get("entities", []))
                has_labels = labels_file.is_file()
            else:
                entities = extraction["entities"]
                payload = {
                    "algorithm_version": extraction["algorithm_version"],
                    "mode": "gim_preview_only",
                    "coordinate_space": extraction.get("coordinate_space", "world_meters"),
                    "quaternion_order": "wxyz",
                    "coordinate_transform": extraction["coordinate_transform"],
                    "ifc_files": extraction["ifc_files"],
                    "summary": {
                        "entity_count": len(entities),
                        "total_gaussians": None,
                        "labeled_gaussians": None,
                    },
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
                            "status": ent.status,
                            "source_nodes": ent.source_nodes,
                            "obbs": ent.obbs,
                            "virtual_inspection_points": ent.virtual_inspection_points,
                            "gaussian_count": None,
                        }
                        for ent in entities
                    ],
                }
                result_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                entity_count = len(entities)
                has_labels = False

            with self._lock:
                if rec.cancel_event.is_set():
                    rec.status = "cancelled"
                    rec.stage = "任务已取消"
                    shutil.rmtree(task_dir, ignore_errors=True)
                else:
                    rec.result_json_path = result_json
                    rec.labels_path = labels_file if has_labels else None
                    rec.has_labels = has_labels
                    rec.entity_count = entity_count
                    rec.progress = 100.0
                    rec.stage = f"完成，共识别 {entity_count} 个设备语义实体"
                    rec.status = "completed"
                rec.updated_at = time.time()
        except SemanticTaskCancelled:
            with self._lock:
                rec.status = "cancelled"
                rec.stage = "任务已取消"
                rec.updated_at = time.time()
            shutil.rmtree(task_dir, ignore_errors=True)
        except Exception as exc:
            with self._lock:
                rec.status = "failed"
                rec.error = str(exc)
                rec.stage = f"计算失败：{exc}"
                rec.updated_at = time.time()
            shutil.rmtree(task_dir, ignore_errors=True)
        finally:
            if acquired:
                self._semaphore.release()

    def export_single_ply(self, task_id: str, label_ids: set[int]) -> Path:
        rec = self.get(task_id)
        if not rec or rec.status != "completed":
            raise ValueError("任务不存在或尚未完成")
        if not rec.labels_path or not rec.labels_path.is_file() or not rec.source_ply_path or not rec.source_ply_path.is_file():
            raise ValueError("该任务未包含高斯逐点语义标签（仅执行了 GIM OBB 模式）")
        out_dir = get_tasks_root() / task_id / "exports"
        out_dir.mkdir(parents=True, exist_ok=True)
        tag = "-".join(str(i) for i in sorted(label_ids))[:48]
        out_path = out_dir / f"entity_{tag}.ply"
        if not out_path.is_file():
            export_ply_by_labels(rec.source_ply_path, out_path, rec.labels_path, label_ids)
        return out_path


semantic_task_manager = GimSemanticTaskManager()
