"""Milestone M4 acceptance tests: editor version -> merge zero-copy link, manifest coords, and upstream protection."""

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

from service.gaussian_merge import read_layout
from service.routes.gaussian_editor import EditorTasks, create_editor_router
from service.routes.gaussian_merge import MergeTasks, create_merge_router
from service.source_registry import SourceRegistry, SourceRoot


def _write_ply(path: Path, points: list[tuple[float, float, float]], include_geo: bool = True) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    props = [
        "x", "y", "z",
        "f_dc_0", "f_dc_1", "f_dc_2",
        "opacity",
        "scale_0", "scale_1", "scale_2",
        "rot_0", "rot_1", "rot_2", "rot_3",
    ]
    prop_lines = "".join(f"property float {p}\n" for p in props)
    geo_lines = (
        "comment epsg 4549\n"
        "comment offsetx 552387.0\n"
        "comment offsety 3080092.0\n"
        "comment offsetz 200.0\n"
        if include_geo
        else ""
    )
    header = (
        "ply\n"
        "format binary_little_endian 1.0\n"
        f"{geo_lines}"
        f"element vertex {len(points)}\n"
        f"{prop_lines}"
        "end_header\n"
    ).encode("ascii")
    body = bytearray()
    for x, y, z in points:
        body.extend(struct.pack("<14f", x, y, z, 0.5, 0.5, 0.5, 1.0, 0.1, 0.1, 0.1, 1.0, 0.0, 0.0, 0.0))
    data = header + body
    path.write_bytes(data)
    return len(data)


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


class EditorToMergeLinkM4Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="m4-link-test-"))
        self.host_disk = self.tmp / "host-disk"
        self.runtime_dir = self.tmp / "runtime"
        self.host_disk.mkdir(parents=True)
        self.runtime_dir.mkdir(parents=True)
        self.workspace_id = str(uuid.uuid4())

        self.registry = SourceRegistry([SourceRoot("projects", "工程盘", self.host_disk)])
        self.editor_tasks = EditorTasks(self.runtime_dir, converter=["node"], worker="worker", retention_hours=24)
        self.merge_tasks = MergeTasks(self.runtime_dir, converter=["node"], source_registry=self.registry)
        self.editor_router = create_editor_router(self.editor_tasks)
        self.merge_router = create_merge_router(self.merge_tasks)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_editor_version_direct_link_manifest_coords_and_release_protection(self) -> None:
        # 1. Create an editor task with manifest-mode result (PLY header has NO geo comments, coords in state.geography)
        ed_id = str(uuid.uuid4())
        ed_dir = self.runtime_dir / "gaussian-editor-tasks" / ed_id
        _write_ply(ed_dir / "input" / "source.ply", [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0)], include_geo=True)
        res_sz = _write_ply(ed_dir / "results" / "v1" / "lod-0.ply", [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0)], include_geo=False)
        (ed_dir / "preview").mkdir(parents=True, exist_ok=True)
        (ed_dir / "preview" / "model-points.bin").write_bytes(struct.pack("<3f", 0.0, 0.0, 0.0))

        ed_status = {
            "task_id": ed_id,
            "workspace_id": self.workspace_id,
            "resource_token": "tok-ed",
            "created_at_unix": time.time(),
            "input_kind": "single",
            "filename": "tower-clipped.ply",
            "format": "gaussian_ply",
            "status": "ready",
            "dataset_entrypoint": "input/source.ply",
            "gaussian_path": "input/source.ply",
            "history": [],
            "history_cursor": 0,
            "versions": [{
                "version": "v1",
                "created_at_unix": time.time(),
                "history_cursor": 0,
                "state": {
                    "rules": [],
                    "selected_lods": [0],
                    "geography": {
                        "source_epsg": 4549,
                        "projected_origin": [552387.0, 3080092.0, 200.0],
                        "reference": [0.0, 0.0, 0.0],
                        "axes": [1, 2, 3],
                        "metres_per_unit": 1.0,
                    },
                },
                "levels": [{
                    "level": 0,
                    "count": 2,
                    "source_count": 2,
                    "path": "results/v1/lod-0.ply",
                    "bytes": res_sz,
                    "coordinate_mode": "manifest",
                }],
            }],
            "lods": [],
            "derived_lods": [],
        }
        (ed_dir / "status.json").write_text(json.dumps(ed_status), encoding="utf-8")

        # 2. Second model on host disk
        _write_ply(self.host_disk / "corridor.ply", [(2.0, 0.0, 0.0), (3.0, 0.0, 0.0)], include_geo=True)

        create_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/from-sources")
        ed_plan_ep = _endpoint(self.editor_router, "GET", "/api/v2/gaussian-editor-tasks/{task_id}/release-plan")
        ed_rel_ep = _endpoint(self.editor_router, "POST", "/api/v2/gaussian-editor-tasks/{task_id}/release")

        # Cross-workspace link is blocked (403)
        with self.assertRaises(HTTPException) as ctx:
            _call(create_ep, {
                "workspace": str(uuid.uuid4()),
                "target_model": 0,
                "models": [
                    {"editor_source": {"task_id": ed_id, "version": "v1"}},
                    {"lods": [{"root_id": "projects", "relative_path": "corridor.ply"}]},
                ],
            })
        self.assertEqual(ctx.exception.status_code, 403)

        # Same-workspace hybrid link (editor version + host disk) succeeds with manifest coords preserved
        merged_task = _call(create_ep, {
            "workspace": self.workspace_id,
            "target_model": 0,
            "models": [
                {"editor_source": {"task_id": ed_id, "version": "v1"}},
                {"lods": [{"root_id": "projects", "relative_path": "corridor.ply"}]},
            ],
        })
        merge_id = merged_task["task_id"]
        merge_dir = self.runtime_dir / "gaussian-merge-tasks" / merge_id
        self.assertFalse((merge_dir / "input").exists())
        self.assertEqual(merged_task["models"][0]["epsg"], "4549")
        self.assertEqual(merged_task["models"][0]["offset"], [552387.0, 3080092.0, 200.0])

        # Execute merge directly against linked editor result + host disk
        _, m_status = self.merge_tasks.read(merge_id)
        m_status["selected_levels"] = [0]
        m_status["level_progress"] = [{"level": 0, "status": "queued", "processed": 0, "total": 0}]
        self.merge_tasks._merge(merge_dir, m_status)
        out_plys = list((merge_dir / "merged").rglob("lod-0.ply"))
        self.assertEqual(len(out_plys), 1)
        self.assertEqual(read_layout(out_plys[0]).count, 4)

        # Upstream editor results release is BLOCKED (409) while referenced by merge task
        plan = _call(ed_plan_ep, ed_id)
        self.assertEqual(len(plan.get("downstream_merge_references", [])), 1)
        with self.assertRaises(HTTPException) as ctx:
            _call(ed_rel_ep, ed_id, {"scopes": ["results"], "confirm_discard_results": True})
        self.assertEqual(ctx.exception.status_code, 409)

        # Releasing upstream editor `input` (without touching `results`) is still allowed
        rep = _call(ed_rel_ep, ed_id, {"scopes": ["input"]})
        self.assertTrue(rep["completed"])
        self.assertGreater(rep["freed_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
