"""Milestone M1 acceptance tests: lightweight archives stay inspectable when heavy payloads are removed."""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
import shutil
import struct
import tempfile
import time
import unittest
import uuid

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from service.routes.gaussian_editor import EditorTasks, create_editor_router
from service.routes.gaussian_merge import MergeTasks, create_merge_router


def _write_minimal_ply(path: Path, points: list[tuple[float, float, float]], epsg: int = 4549) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    props = [
        "x", "y", "z",
        "f_dc_0", "f_dc_1", "f_dc_2",
        "opacity",
        "scale_0", "scale_1", "scale_2",
        "rot_0", "rot_1", "rot_2", "rot_3",
    ]
    prop_lines = "".join(f"property float {p}\n" for p in props)
    header = (
        "ply\n"
        "format binary_little_endian 1.0\n"
        f"comment epsg {epsg}\n"
        "comment offsetx 552387.0\n"
        "comment offsety 3080092.0\n"
        "comment offsetz 200.0\n"
        f"element vertex {len(points)}\n"
        f"{prop_lines}"
        "end_header\n"
    ).encode("ascii")
    body = bytearray()
    for x, y, z in points:
        body.extend(struct.pack("<14f", x, y, z, 0.5, 0.5, 0.5, 1.0, 0.1, 0.1, 0.1, 1.0, 0.0, 0.0, 0.0))
    path.write_bytes(header + body)


def _endpoint(router: APIRouter, method: str, path: str):
    for route in router.routes:
        if getattr(route, "path", None) == path and method in getattr(route, "methods", set()):
            return route.endpoint
    raise KeyError(f"Route not found: {method} {path}")


def _call(fn, *args, **kwargs):
    result = fn(*args, **kwargs)
    if inspect.isawaitable(result):
        return asyncio.run(result)
    return result


class TaskArchiveM1Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="m1-archive-test-"))
        self.workspace_id = str(uuid.uuid4())
        self.merge_tasks = MergeTasks(self.tmp, converter=["node"])
        self.editor_tasks = EditorTasks(self.tmp, converter=["node"], worker="worker", retention_hours=24)
        self.merge_router = create_merge_router(self.merge_tasks)
        self.editor_router = create_editor_router(self.editor_tasks)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_merge_task_archive_survives_input_and_merged_removal(self) -> None:
        task_id = str(uuid.uuid4())
        task_dir = self.tmp / "gaussian-merge-tasks" / task_id
        m0_ply = task_dir / "input" / "model-0" / "lod-0.ply"
        m1_ply = task_dir / "input" / "model-1" / "lod-0.ply"
        _write_minimal_ply(m0_ply, [(0.0, 0.0, 0.0), (1.0, 2.0, 3.0)])
        _write_minimal_ply(m1_ply, [(4.0, 5.0, 6.0), (7.0, 8.0, 9.0)])

        batch_dir = task_dir / "merged" / "batch-001"
        merged_ply = batch_dir / "lod-0.ply"
        _write_minimal_ply(merged_ply, [(0.0, 0.0, 0.0), (4.0, 5.0, 6.0)])

        status = {
            "task_id": task_id,
            "workspace_id": self.workspace_id,
            "resource_token": "tok-merge",
            "created_at_unix": time.time(),
            "axes": [1, 2, 3],
            "units_confirmed": True,
            "target_model": 0,
            "level_count": 1,
            "merge_status": "ready",
            "cache_status": "not_requested",
            "regions": [{"kind": "per_model", "actions": ["none", "remove_inside"], "polygon": [[0, 0], [5, 0], [5, 5], [0, 5]]}],
            "models": [
                {
                    "name": "tower-a",
                    "epsg": "4549",
                    "offset": [552387.0, 3080092.0, 200.0],
                    "correction": [0.0, 0.0, 0.0],
                    "rotation": [1.0, 0.0, 0.0, 0.0],
                    "lods": [{"name": "lod-0.ply", "path": "input/model-0/lod-0.ply", "count": 2}],
                },
                {
                    "name": "corridor-b",
                    "epsg": "4549",
                    "offset": [552387.0, 3080092.0, 200.0],
                    "correction": [0.0, 0.0, 0.0],
                    "rotation": [1.0, 0.0, 0.0, 0.0],
                    "lods": [{"name": "lod-0.ply", "path": "input/model-1/lod-0.ply", "count": 2}],
                },
            ],
            "merged_lods": [{"level": 0, "path": "merged/batch-001/lod-0.ply", "count": 2, "by_model": [1, 1]}],
        }
        (task_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")
        manifest = {
            "run_complete": True,
            "models": status["models"],
            "regions": status["regions"],
            "axes": status["axes"],
            "target_model": 0,
            "scene_origin": status["models"][0]["offset"],
            "source_epsg": "4549",
            "merged_lods": status["merged_lods"],
        }
        (batch_dir / "merge-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        archive_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/archive")
        get_ep = _endpoint(self.merge_router, "GET", "/api/v2/gaussian-merges/{task_id}")
        preview_ep = _endpoint(self.merge_router, "GET", "/api/v2/gaussian-merges/{task_id}/preview")
        lod_ep = _endpoint(self.merge_router, "GET", "/api/v2/gaussian-merges/{task_id}/lod/{level}/{model}")

        # 1. Build lightweight archive while inputs & merged exist
        arch = _call(archive_ep, task_id)
        self.assertTrue(arch["capabilities"]["archive_ready"])
        self.assertTrue(arch["capabilities"]["can_download_result"])

        # 2. Remove heavy payloads (`input/` and `merged/`)
        shutil.rmtree(task_dir / "input")
        shutil.rmtree(task_dir / "merged")

        # 3. Verify task detail, capabilities, archived batches, and preview all work
        detail = _call(get_ep, task_id)
        self.assertEqual(detail["merged_lods"], [])
        self.assertEqual(len(detail["archived_batches"]), 1)
        self.assertEqual(detail["archived_batches"][0]["batch_name"], "batch-001")
        caps = detail["capabilities"]
        self.assertTrue(caps["can_view_bounds"])
        self.assertTrue(caps["archive_ready"])
        self.assertFalse(caps["can_view_gaussian"])
        self.assertFalse(caps["can_download_result"])
        self.assertFalse(caps["can_rerun"])

        preview = _call(preview_ep, task_id, None)
        self.assertTrue(preview.get("from_archive"))
        self.assertEqual(len(preview["models"]), 2)
        self.assertEqual(len(preview["models"][0]), 2)
        self.assertEqual(preview["models"][1][0], [4.0, 5.0, 6.0])

        # Missing source LOD returns clean 404
        with self.assertRaises(HTTPException) as ctx:
            _call(lod_ep, task_id, 0, 0)
        self.assertEqual(ctx.exception.status_code, 404)

    def test_editor_task_archive_and_orphan_inventory(self) -> None:
        task_id = str(uuid.uuid4())
        task_dir = self.tmp / "gaussian-editor-tasks" / task_id
        src_meta = task_dir / "datasets" / "lod-meta.json"
        src_meta.parent.mkdir(parents=True, exist_ok=True)
        src_meta.write_text(
            json.dumps({"lodLevels": 2, "tree": {"lods": {"0": {"count": 100}, "1": {"count": 50}}}}),
            encoding="utf-8",
        )
        res_ply = task_dir / "results" / "v1" / "lod-0.ply"
        _write_minimal_ply(res_ply, [(1.0, 2.0, 3.0)])
        prev_bin = task_dir / "preview" / "model-points.bin"
        prev_bin.parent.mkdir(parents=True, exist_ok=True)
        prev_bin.write_bytes(struct.pack("<3f", 1.0, 2.0, 3.0))

        status = {
            "task_id": task_id,
            "workspace_id": self.workspace_id,
            "resource_token": "tok-editor",
            "created_at_unix": time.time(),
            "input_kind": "dataset",
            "filename": "tower-stream",
            "format": "streamed_sog",
            "status": "ready",
            "dataset_entrypoint": "datasets/lod-meta.json",
            "gaussian_path": "datasets/lod-meta.json",
            "history": [{"label": "初始边界", "state": {"rules": [{"type": "polygon", "action": "keep", "points": [[0, 0], [2, 0], [2, 2]]}], "selected_lods": [0]}, "at": time.time()}],
            "history_cursor": 0,
            "versions": [
                {
                    "version": "v1",
                    "created_at_unix": time.time(),
                    "history_cursor": 0,
                    "state": {"rules": [{"type": "polygon", "action": "keep", "points": [[0, 0], [2, 0], [2, 2]]}], "selected_lods": [0]},
                    "levels": [{"level": 0, "count": 1, "source_count": 100, "path": "results/v1/lod-0.ply", "bytes": res_ply.stat().st_size, "coordinate_mode": "embedded"}],
                }
            ],
            "lods": [],
            "derived_lods": [],
        }
        (task_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")

        # Also create an orphan editor directory missing status.json
        orphan_dir = self.tmp / "gaussian-editor-tasks" / "orphan-no-status"
        (orphan_dir / "input").mkdir(parents=True, exist_ok=True)
        (orphan_dir / "input" / "source.ply").write_bytes(b"0" * 1234)

        archive_ep = _endpoint(self.editor_router, "POST", "/api/v2/gaussian-editor-tasks/{task_id}/archive")
        list_ep = _endpoint(self.editor_router, "GET", "/api/v2/gaussian-editor-tasks")
        get_ep = _endpoint(self.editor_router, "GET", "/api/v2/gaussian-editor-tasks/{task_id}")
        manifest_ep = _endpoint(self.editor_router, "GET", "/api/v2/gaussian-editor-tasks/{task_id}/manifest/{version}/{level}/{format_name}")
        inv_ep = _endpoint(self.editor_router, "GET", "/api/v2/gaussian-editor-tasks/inventory")

        # 1. Archive editor task while datasets & results exist
        arch = _call(archive_ep, task_id)
        self.assertTrue(arch["capabilities"]["archive_ready"])

        # 2. Remove heavy payloads (`datasets/` and `results/`)
        shutil.rmtree(task_dir / "datasets")
        shutil.rmtree(task_dir / "results")

        # 3. List and detail must still succeed (not skip or 500 on missing lod-meta.json)
        listed = _call(list_ep, self.workspace_id)
        self.assertEqual(len(listed), 1)

        detail = _call(get_ep, task_id)
        self.assertEqual(detail["available_levels"], [0, 1])
        self.assertEqual(detail["versions"][0]["levels"][0]["file_available"], False)
        caps = detail["capabilities"]
        self.assertTrue(caps["can_view_bounds"])
        self.assertTrue(caps["archive_ready"])
        self.assertFalse(caps["can_view_gaussian"])
        self.assertFalse(caps["can_download_result"])
        self.assertFalse(caps["can_rerun"])

        # 4. Archived manifest remains readable without result PLY on disk
        man_resp = _call(manifest_ep, task_id, "v1", 0, "ply")
        self.assertIsInstance(man_resp, JSONResponse)
        man = json.loads(man_resp.body.decode("utf-8"))
        self.assertEqual(man["version"], "v1")
        self.assertEqual(man["result_ply_coordinate_hints"]["epsg"], "4549")

        # 5. Inventory reports orphan directory explicitly
        inv = _call(inv_ep)
        orphans = inv["orphan_directories"]
        self.assertEqual(len(orphans), 1)
        self.assertEqual(orphans[0]["directory_name"], "orphan-no-status")
        self.assertEqual(orphans[0]["total_bytes"], 1234)


if __name__ == "__main__":
    unittest.main()
