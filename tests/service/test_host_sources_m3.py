"""Milestone M3 acceptance tests: controlled host disk read-only sources, zero-copy merge, and security bounds."""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
import uuid

from fastapi import APIRouter, HTTPException

from service.gaussian_merge import read_layout
from service.routes.gaussian_merge import MergeTasks, create_merge_router
from service.routes.sources import create_source_router
from service.source_registry import SourceAccessError, SourceRegistry, SourceRoot


def _write_gaussian_ply(
    path: Path,
    points: list[tuple[float, float, float]],
    epsg: int = 4549,
    offset: tuple[float, float, float] = (552387.0, 3080092.0, 200.0),
) -> int:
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
        f"comment offsetx {offset[0]}\n"
        f"comment offsety {offset[1]}\n"
        f"comment offsetz {offset[2]}\n"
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


class HostSourcesM3Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="m3-sources-test-"))
        self.host_disk = self.tmp / "host-disk"
        self.outside_dir = self.tmp / "outside-secret"
        self.runtime_dir = self.tmp / "runtime"
        self.host_disk.mkdir(parents=True)
        self.outside_dir.mkdir(parents=True)
        self.runtime_dir.mkdir(parents=True)

        self.workspace_id = str(uuid.uuid4())
        self.registry = SourceRegistry([SourceRoot("projects", "工程数据盘", self.host_disk)])
        self.source_router = create_source_router(self.registry)
        self.merge_tasks = MergeTasks(self.runtime_dir, converter=["node"], source_registry=self.registry)
        self.merge_router = create_merge_router(self.merge_tasks)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_source_browse_chinese_spaces_and_escape_blocked(self) -> None:
        nested = self.host_disk / "铁塔 项目 01" / "model A.ply"
        _write_gaussian_ply(nested, [(1.0, 2.0, 3.0), (4.0, 5.0, 6.0)], epsg=4549)
        (self.outside_dir / "secret.ply").write_bytes(b"secret")

        browse_ep = _endpoint(self.source_router, "GET", "/api/v2/sources/browse")
        header_ep = _endpoint(self.source_router, "GET", "/api/v2/sources/ply-header")

        listing = _call(browse_ep, "projects", "铁塔 项目 01", ".ply")
        self.assertEqual(len(listing["entries"]), 1)
        self.assertEqual(listing["entries"][0]["name"], "model A.ply")

        header = _call(header_ep, "projects", "铁塔 项目 01/model A.ply")
        self.assertEqual(header["count"], 2)
        self.assertEqual(header["epsg"], "4549")

        # Block traversal and drive-letter paths
        for bad_path in ("../outside-secret/secret.ply", "C:/Windows/win.ini", "/etc/passwd"):
            with self.assertRaises(HTTPException) as ctx:
                _call(header_ep, "projects", bad_path)
            self.assertEqual(ctx.exception.status_code, 403)

        # Block unauthorized root
        with self.assertRaises(HTTPException) as ctx:
            _call(browse_ep, "unknown-root", "", None)
        self.assertEqual(ctx.exception.status_code, 403)

    def test_zero_copy_merge_and_private_reprojection_output(self) -> None:
        # Model 0 in EPSG:4549 (CGCS2000 3-deg zone 40, central meridian 120E)
        m0_path = self.host_disk / "tower" / "m0-lod0.ply"
        _write_gaussian_ply(m0_path, [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0)], epsg=4549, offset=(500000.0, 3400000.0, 100.0))

        # Model 1 in EPSG:32650 (WGS84 UTM 50N, different EPSG to trigger reprojection!)
        m1_path = self.host_disk / "corridor" / "m1-lod0.ply"
        _write_gaussian_ply(m1_path, [(0.0, 0.0, 0.0), (0.0, 1.0, 0.0)], epsg=32650, offset=(210000.0, 3400000.0, 100.0))

        create_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/from-sources")
        preview_ep = _endpoint(self.merge_router, "GET", "/api/v2/gaussian-merges/{task_id}/preview")

        created = _call(
            create_ep,
            {
                "workspace": self.workspace_id,
                "target_model": 0,
                "models": [
                    {
                        "name": "tower",
                        "lods": [{"root_id": "projects", "relative_path": "tower/m0-lod0.ply"}],
                        "coordinates": {"epsg": "4549", "offset": ["500000", "3400000", "100"], "confirmed": True},
                    },
                    {
                        "name": "corridor",
                        "lods": [{"root_id": "projects", "relative_path": "corridor/m1-lod0.ply"}],
                        "coordinates": {
                            "epsg": "32650",
                            "offset": ["210000", "3400000", "100"],
                            "confirmed": True,
                            "convert_to": "4549",
                            "source_settings": {"axes": [1, 2, 3], "unit": "m", "scale": 1.0},
                        },
                    },
                ],
            },
        )

        task_id = created["task_id"]
        task_dir = self.runtime_dir / "gaussian-merge-tasks" / task_id

        # 1. Zero raw input copy in task directory
        self.assertFalse((task_dir / "input").exists())

        # 2. Reprojected PLY was written into task-private `projected/`, NEVER beside host source!
        self.assertFalse((self.host_disk / "corridor" / "m1-lod0.projected.ply").exists())
        proj_files = list((task_dir / "projected").rglob("*.projected.ply"))
        self.assertEqual(len(proj_files), 1)

        # 3. Preview works directly from host source + private reprojected file
        preview = _call(preview_ep, task_id, None)
        self.assertEqual(len(preview["models"]), 2)
        self.assertEqual(len(preview["models"][0]), 2)
        self.assertEqual(len(preview["models"][1]), 2)

        # 4. Run actual merge calculation directly against host source (no input copy)
        _, status_obj = self.merge_tasks.read(task_id)
        status_obj["selected_levels"] = [0]
        status_obj["level_progress"] = [{"level": 0, "status": "queued", "processed": 0, "total": 0}]
        self.merge_tasks._merge(task_dir, status_obj)
        merged_files = list((task_dir / "merged").rglob("lod-0.ply"))
        self.assertEqual(len(merged_files), 1)
        merged_layout = read_layout(merged_files[0])
        self.assertEqual(merged_layout.count, 4)

        # 5. Mutating host source triggers verify_unchanged detection
        _write_gaussian_ply(m0_path, [(0.0, 0.0, 0.0)], epsg=4549, offset=(500000.0, 3400000.0, 100.0))
        ref = created["models"][0]["lods"][0]["source_ref"]
        with self.assertRaises(SourceAccessError):
            self.registry.resolve_source_ref(ref, verify_unchanged=True)

    def test_update_source_roots_persists_hot_reloads_and_guards_non_admin(self) -> None:
        from service.auth import Principal, _principal_context
        from service.routes.sources import create_source_router

        cfg_dir = self.tmp / "cfg"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "local.json").write_text(json.dumps({"port": 8865}), encoding="utf-8")

        dir_a = self.tmp / "proj-a"
        dir_b = self.tmp / "proj-b"
        dir_a.mkdir()
        dir_b.mkdir()

        registry = SourceRegistry([])
        router = create_source_router(registry, config_dir=cfg_dir)
        get_cfg = _endpoint(router, "GET", "/api/v2/sources/roots/config")
        put_roots = _endpoint(router, "PUT", "/api/v2/sources/roots")

        # 1. Save two roots -> persists while keeping existing keys, and hot-reloads registry
        res = _call(put_roots, {
            "roots": [
                {"label": "项目A", "path": str(dir_a)},
                {"label": "项目B", "path": str(dir_b)},
            ],
        })
        self.assertTrue(res["enabled"])
        self.assertEqual(len(res["roots"]), 2)
        self.assertTrue(registry.enabled)
        persisted = json.loads((cfg_dir / "local.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["port"], 8865)
        self.assertEqual(len(persisted["source_roots"]), 2)

        # 2. Invalid/non-existent path is rejected with 422
        with self.assertRaises(HTTPException) as bad_ctx:
            _call(put_roots, {"roots": [{"label": "缺失", "path": str(self.tmp / "no-such-dir")}]})
        self.assertEqual(bad_ctx.exception.status_code, 422)

        # 3. Non-admin principal is rejected with 403
        token = _principal_context.set(Principal("user-1", "user"))
        try:
            with self.assertRaises(HTTPException) as ctx1:
                _call(get_cfg)
            self.assertEqual(ctx1.exception.status_code, 403)
            with self.assertRaises(HTTPException) as ctx2:
                _call(put_roots, {"roots": []})
            self.assertEqual(ctx2.exception.status_code, 403)
        finally:
            _principal_context.reset(token)

    def test_editor_and_streaming_create_from_host_sources(self) -> None:
        from unittest.mock import patch
        from service.routes.gaussian_editor import EditorTasks, create_editor_router
        from service.routes.streaming import StreamingTasks, create_streaming_router

        ply_path = self.host_disk / "tower" / "lod-0.ply"
        _write_gaussian_ply(ply_path, [(0.0, 0.0, 0.0), (1.0, 1.0, 1.0)], epsg=4549, offset=(500000.0, 3400000.0, 100.0))

        ed_tasks = EditorTasks(self.runtime_dir, converter=["node"], worker="worker", retention_hours=24, source_registry=self.registry)
        ed_router = create_editor_router(ed_tasks)
        ed_from_sources = _endpoint(ed_router, "POST", "/api/v2/gaussian-editor-tasks/from-sources")
        with patch.object(ed_tasks, "start", return_value=None) as ed_start:
            ed_res = _call(ed_from_sources, {
                "workspace_id": self.workspace_id,
                "input_kind": "single",
                "files": [{"root_id": "projects", "relative_path": "tower/lod-0.ply"}],
            })
        ed_start.assert_called_once()
        self.assertEqual(ed_res["filename"], "lod-0.ply")
        self.assertEqual(ed_res["source_ref"]["root_id"], "projects")
        self.assertTrue((ed_tasks.directory(ed_res["task_id"]) / ed_res["source_path"]).is_file())

        st_tasks = StreamingTasks(self.runtime_dir, converter=["node"], worker="worker", retention_hours=24, source_registry=self.registry)
        st_router = create_streaming_router(st_tasks)
        st_from_sources = _endpoint(st_router, "POST", "/api/v2/streaming-tasks/from-sources")
        with patch.object(st_tasks, "start", return_value=None) as st_start:
            st_res = _call(st_from_sources, {
                "workspace_id": self.workspace_id,
                "input_kind": "single",
                "files": [{"root_id": "projects", "relative_path": "tower/lod-0.ply"}],
            })
        st_start.assert_called_once()
        self.assertEqual(st_res["filename"], "lod-0.ply")
        self.assertEqual(st_res["source_ref"]["root_id"], "projects")
        self.assertTrue((st_tasks.directory(st_res["task_id"]) / st_res["source_path"]).is_file())


if __name__ == "__main__":
    unittest.main()
