"""Regression tests covering all P0/P1 defects identified in M1-M5 code review."""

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

from service.auth import Principal, _principal_context
from service.boundary_recipe import apply_merge_recipe_to_status, export_merge_recipe
from service.gaussian_merge import _keep, validate_regions
from service.routes.gaussian_editor import EditorTasks, create_editor_router
from service.routes.gaussian_merge import MergeTasks, create_merge_router
from service.task_archive import (
    ensure_merge_archive,
    read_merge_archive,
    verify_external_copies,
)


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


def _write_ply(path: Path, points: list[tuple[float, float, float]], epsg: str = "4549", offset=(500000.0, 3000000.0, 100.0)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "ply\n"
        "format binary_little_endian 1.0\n"
        f"comment projection EPSG:{epsg}\n"
        f"comment offset {offset[0]} {offset[1]} {offset[2]}\n"
        f"element vertex {len(points)}\n"
        "property float x\n"
        "property float y\n"
        "property float z\n"
        "property float f_dc_0\n"
        "property float f_dc_1\n"
        "property float f_dc_2\n"
        "property float opacity\n"
        "property float scale_0\n"
        "property float scale_1\n"
        "property float scale_2\n"
        "property float rot_0\n"
        "property float rot_1\n"
        "property float rot_2\n"
        "property float rot_3\n"
        "end_header\n"
    ).encode("ascii")
    body = b"".join(struct.pack("<14f", x, y, z, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0) for x, y, z in points)
    path.write_bytes(header + body)


class ReviewFixesRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="review-fixes-test-"))
        self.workspace_id = str(uuid.uuid4())
        self.merge_tasks = MergeTasks(self.tmp, converter=["node"])
        self.editor_tasks = EditorTasks(self.tmp, converter=["node"], worker="worker", retention_hours=24)
        self.merge_router = create_merge_router(self.merge_tasks)
        self.editor_router = create_editor_router(self.editor_tasks, resolve_merge_lod=self.merge_tasks.resolve_lod_path)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    # P0 #1: internal task files cannot validate each other as external copies
    def test_p0_1_internal_files_cannot_validate_as_external_copy(self) -> None:
        task_dir = self.tmp / "task-p0-1"
        f1 = task_dir / "merged" / "b1" / "lod-0.ply"
        f2 = task_dir / "merged" / "b1" / "lod-0-copy.ply"
        _write_ply(f1, [(0.0, 0.0, 0.0)])
        shutil.copy2(f1, f2)

        errors = verify_external_copies(
            task_dir,
            [f1],
            [{"relative_path": "merged/b1/lod-0.ply", "external_path": str(f2)}],
        )
        self.assertTrue(errors)
        self.assertIn("任务目录之外", errors[0])

        # Valid external copy strictly outside task_dir succeeds
        ext = self.tmp / "external-backup" / "lod-0.ply"
        ext.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f1, ext)
        errors_ok = verify_external_copies(
            task_dir,
            [f1],
            [{"relative_path": "merged/b1/lod-0.ply", "external_path": str(ext)}],
        )
        self.assertEqual(errors_ok, [])

    # P0 #2: pending locked results cannot bypass downstream merge protection or confirmation on retry
    def test_p0_2_pending_results_cannot_bypass_downstream_or_confirm(self) -> None:
        ed_id = str(uuid.uuid4())
        ed_dir = self.tmp / "gaussian-editor-tasks" / ed_id
        res_file = ed_dir / "results" / "v1" / "lod-0.ply"
        _write_ply(res_file, [(0.0, 0.0, 0.0)])
        ed_status = {
            "task_id": ed_id,
            "workspace_id": self.workspace_id,
            "owner_id": "anonymous",
            "resource_token": "tok-ed",
            "created_at_unix": time.time(),
            "input_kind": "single",
            "filename": "tower.ply",
            "format": "gaussian_ply",
            "status": "ready",
            "history": [{"label": "init", "at": time.time(), "state": {"rules": []}}],
            "history_cursor": 0,
            "versions": [{"version": "v1", "levels": [{"level": 0, "path": "results/v1/lod-0.ply", "count": 1}]}],
            "lods": [],
            "derived_lods": [],
        }
        (ed_dir / "status.json").write_text(json.dumps(ed_status), encoding="utf-8")

        # Seed pending-release.json as if an earlier results release got locked
        st = res_file.stat()
        (ed_dir / "archive").mkdir(parents=True, exist_ok=True)
        (ed_dir / "archive" / "pending-release.json").write_text(
            json.dumps({"files": [{"scope": "results", "path": "results/v1/lod-0.ply", "bytes": st.st_size, "mtime_ns": st.st_mtime_ns}]}),
            encoding="utf-8",
        )

        # Create a downstream merge task referencing this editor task with UPPERCASE/DASHLESS UUID (also tests P1 #14)
        mg_id = str(uuid.uuid4())
        mg_dir = self.tmp / "gaussian-merge-tasks" / mg_id
        mg_dir.mkdir(parents=True)
        mg_status = {
            "task_id": mg_id,
            "workspace_id": self.workspace_id,
            "owner_id": "anonymous",
            "created_at_unix": time.time(),
            "models": [{
                "name": "m0",
                "lods": [{"level": 0, "path": "", "editor_ref": {"editor_task_id": uuid.UUID(ed_id).hex.upper(), "version": "v1", "level": 0, "relative_path": "results/v1/lod-0.ply"}}],
            }],
        }
        (mg_dir / "status.json").write_text(json.dumps(mg_status), encoding="utf-8")

        release_ed_ep = _endpoint(self.editor_router, "POST", "/api/v2/gaussian-editor-tasks/{task_id}/release")
        # Retrying with scopes=[] must STILL trigger 409 because pending-release touches results!
        with self.assertRaises(HTTPException) as ctx:
            _call(release_ed_ep, ed_id, {"scopes": [], "confirm_discard_results": True})
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertTrue(res_file.is_file())

        # Remove downstream reference -> retrying with scopes=[] without confirm_discard_results must fail 422!
        shutil.rmtree(mg_dir)
        with self.assertRaises(HTTPException) as ctx:
            _call(release_ed_ep, ed_id, {"scopes": []})
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertTrue(res_file.is_file())

    # P0 #3: non-bool confirm_discard_results ("false") must be rejected with 422
    def test_p0_3_string_false_confirm_rejected(self) -> None:
        mg_id = str(uuid.uuid4())
        mg_dir = self.tmp / "gaussian-merge-tasks" / mg_id
        _write_ply(mg_dir / "models" / "model-0" / "lod-0.ply", [(0.0, 0.0, 0.0)])
        _write_ply(mg_dir / "merged" / "b1" / "lod-0.ply", [(0.0, 0.0, 0.0)])
        mg_status = {
            "task_id": mg_id,
            "workspace_id": self.workspace_id,
            "owner_id": "anonymous",
            "created_at_unix": time.time(),
            "axes": [1, 2, 3],
            "target_model": 0,
            "level_count": 1,
            "merge_status": "ready",
            "cache_status": "not_requested",
            "regions": [],
            "models": [{"name": "m0", "epsg": "4549", "offset": [0, 0, 0], "correction": [0, 0, 0], "lods": [{"level": 0, "path": "models/model-0/lod-0.ply"}]}],
        }
        (mg_dir / "status.json").write_text(json.dumps(mg_status), encoding="utf-8")

        release_mg_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/release")
        with self.assertRaises(HTTPException) as ctx:
            _call(release_mg_ep, mg_id, {"scopes": ["results"], "confirm_discard_results": "false"})
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertTrue((mg_dir / "merged" / "b1" / "lod-0.ply").is_file())

    # P0 #4: archive failure must block deleting input
    def test_p0_4_archive_failure_blocks_input_deletion(self) -> None:
        mg_id = str(uuid.uuid4())
        mg_dir = self.tmp / "gaussian-merge-tasks" / mg_id
        bad_ply = mg_dir / "models" / "model-0" / "lod-0.ply"
        bad_ply.parent.mkdir(parents=True, exist_ok=True)
        bad_ply.write_bytes(b"corrupt-not-a-ply")
        mg_status = {
            "task_id": mg_id,
            "workspace_id": self.workspace_id,
            "owner_id": "anonymous",
            "created_at_unix": time.time(),
            "axes": [1, 2, 3],
            "target_model": 0,
            "level_count": 1,
            "merge_status": "editing",
            "cache_status": "not_requested",
            "regions": [],
            "models": [{"name": "m0", "epsg": "4549", "offset": [0, 0, 0], "correction": [0, 0, 0], "lods": [{"level": 0, "path": "models/model-0/lod-0.ply"}]}],
        }
        (mg_dir / "status.json").write_text(json.dumps(mg_status), encoding="utf-8")

        release_mg_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/release")
        with self.assertRaises(HTTPException) as ctx:
            _call(release_mg_ep, mg_id, {"scopes": ["input"]})
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertTrue(bad_ply.is_file())

    # P0 #5: legacy region kinds produce identical _keep() outcomes after recipe round-trip
    def test_p0_5_legacy_region_kinds_match_keep_semantics(self) -> None:
        poly = [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]]
        legacy_cases = [
            {"kind": "keep", "model": 1, "polygon": poly},
            {"kind": "remove", "model": 1, "polygon": poly},
            {"kind": "clip", "models": [0, 2], "side": "inside", "polygon": poly},
            {"kind": "clip", "models": [0, 2], "side": "outside", "polygon": poly},
            {"kind": "select", "models": [1], "side": "inside", "polygon": poly},
            {"kind": "select", "models": [1], "side": "outside", "polygon": poly},
        ]
        test_points = [(5.0, 5.0), (20.0, 20.0)]  # inside, outside
        base_models = [
            {"name": f"m{i}", "epsg": "4549", "offset": [500000.0, 3000000.0, 100.0]}
            for i in range(3)
        ]
        for legacy_region in legacy_cases:
            status = {"task_id": "t1", "target_model": 0, "axes": [1, 2, 3], "models": base_models, "regions": [legacy_region]}
            recipe = export_merge_recipe(status)
            applied = apply_merge_recipe_to_status(
                recipe,
                status,
                {"model-0": 0, "model-1": 1, "model-2": 2},
            )
            validated_before = [dict(legacy_region, bounds=(0.0, 10.0, 0.0, 10.0))]
            validated_after = [dict(r, bounds=(0.0, 10.0, 0.0, 10.0)) for r in applied["regions"]]
            for m in range(3):
                for x, y in test_points:
                    before = _keep(x, y, m, validated_before)
                    after = _keep(x, y, m, validated_after)
                    self.assertEqual(before, after, f"Mismatch for {legacy_region['kind']} side={legacy_region.get('side')} model={m} pt={(x, y)}")

    # P1 #7 & P1 #13: incremental manifest archive refresh + active projected/ excluded from derived scope
    def test_p1_7_and_p1_13_refresh_manifests_and_preserve_active_projected(self) -> None:
        mg_id = str(uuid.uuid4())
        mg_dir = self.tmp / "gaussian-merge-tasks" / mg_id
        proj_ply = mg_dir / "projected" / "model-0" / "lod-0.projected.ply"
        _write_ply(proj_ply, [(1.0, 2.0, 3.0)])
        mg_status = {
            "task_id": mg_id,
            "workspace_id": self.workspace_id,
            "owner_id": "anonymous",
            "created_at_unix": time.time(),
            "axes": [1, 2, 3],
            "target_model": 0,
            "level_count": 1,
            "merge_status": "ready",
            "cache_status": "not_requested",
            "regions": [],
            "models": [{"name": "m0", "epsg": "4549", "offset": [500000.0, 3000000.0, 100.0], "correction": [0, 0, 0], "lods": [{"level": 0, "path": "projected/model-0/lod-0.projected.ply"}]}],
        }
        (mg_dir / "status.json").write_text(json.dumps(mg_status), encoding="utf-8")

        # Build initial archive BEFORE merged batch exists
        ensure_merge_archive(mg_dir, mg_status, lambda d, s, level=None: {"models": [[[1.0, 2.0, 3.0]]]})

        # Now add a newly generated merge batch + manifest
        batch_dir = mg_dir / "merged" / "batch-new"
        _write_ply(batch_dir / "lod-0.ply", [(1.0, 2.0, 3.0)])
        (batch_dir / "merge-manifest.json").write_text(json.dumps({"merged_lods": [{"level": 0, "path": "merged/batch-new/lod-0.ply"}]}), encoding="utf-8")

        # Release derived + results: projected/ must survive (active LOD), and batch-new manifest must be archived!
        release_mg_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/release")
        _call(release_mg_ep, mg_id, {"scopes": ["derived", "results"], "confirm_discard_results": True})
        self.assertTrue(proj_ply.is_file(), "Active projected LOD must not be deleted by derived release")
        self.assertFalse((batch_dir / "lod-0.ply").exists())
        archive = read_merge_archive(mg_dir)
        self.assertIsNotNone(archive)
        self.assertTrue(any(b.get("batch_name") == "batch-new" for b in archive["batches"]))

    # P1 #8: non-admin inventory filters by owner_id and hides orphan_directories
    def test_p1_8_inventory_scoped_for_non_admin(self) -> None:
        for owner in ("alice", "bob"):
            tid = str(uuid.uuid4())
            tdir = self.tmp / "gaussian-editor-tasks" / tid
            tdir.mkdir(parents=True)
            (tdir / "status.json").write_text(json.dumps({
                "task_id": tid,
                "workspace_id": self.workspace_id,
                "owner_id": owner,
                "created_at_unix": time.time(),
                "filename": f"{owner}.ply",
            }), encoding="utf-8")
        # Create an orphan directory
        orphan = self.tmp / "gaussian-editor-tasks" / "orphan-dir"
        orphan.mkdir(parents=True)
        (orphan / "junk.bin").write_bytes(b"1234")

        inv_ep = _endpoint(self.editor_router, "GET", "/api/v2/gaussian-editor-tasks/inventory")
        token = _principal_context.set(Principal("alice", "user"))
        try:
            inv = _call(inv_ep)
            self.assertEqual(len(inv["editor_tasks"]), 1)
            self.assertEqual(inv["editor_tasks"][0]["filename"], "alice.ply")
            self.assertEqual(inv["orphan_directories"], [])
        finally:
            _principal_context.reset(token)

    # P1 #9: editor direct-link rejects non-identity transform
    def test_p1_9_editor_direct_link_rejects_non_identity_transform(self) -> None:
        ed_id = str(uuid.uuid4())
        ed_dir = self.tmp / "gaussian-editor-tasks" / ed_id
        _write_ply(ed_dir / "results" / "v1" / "lod-0.ply", [(0.0, 0.0, 0.0)])
        ed_status = {
            "task_id": ed_id,
            "workspace_id": self.workspace_id,
            "owner_id": "anonymous",
            "resource_token": "tok-ed-10",
            "created_at_unix": time.time(),
            "filename": "rotated.ply",
            "versions": [{
                "version": "v1",
                "state": {"transform": {"translation": [1.0, 0.0, 0.0], "rotation_degrees": [0.0, 0.0, 15.0], "scale": [1.0, 1.0, 1.0]}},
                "levels": [{"level": 0, "path": "results/v1/lod-0.ply", "count": 1}],
            }],
        }
        (ed_dir / "status.json").write_text(json.dumps(ed_status), encoding="utf-8")

        from_sources_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/from-sources")
        with self.assertRaises(HTTPException) as ctx:
            _call(from_sources_ep, {
                "workspace": self.workspace_id,
                "target_model": 0,
                "models": [
                    {"editor_source": {"task_id": ed_id, "version": "v1"}},
                    {"editor_source": {"task_id": ed_id, "version": "v1"}},
                ],
            })
        self.assertEqual(ctx.exception.status_code, 422)

    # P1 #10, #11, #12: NaN checkpoint rejected, unverified commit blocked, cross-CRS sphere blocked
    def test_p1_10_11_12_recipe_validation_guards(self) -> None:
        ed_id = str(uuid.uuid4())
        ed_dir = self.tmp / "gaussian-editor-tasks" / ed_id
        ed_dir.mkdir(parents=True)
        ed_status = {
            "task_id": ed_id,
            "workspace_id": self.workspace_id,
            "owner_id": "anonymous",
            "resource_token": "tok-ed-10",
            "created_at_unix": time.time(),
            "input_kind": "single",
            "filename": "tower.ply",
            "format": "gaussian_ply",
            "status": "ready",
            "coordinate_metadata": {"epsg": "4549", "offset": ["552300", "3080100", "200"], "source": "header"},
            "history": [{"label": "init", "at": time.time(), "state": {"rules": []}}],
            "history_cursor": 0,
            "versions": [],
            "lods": [],
            "derived_lods": [],
        }
        (ed_dir / "status.json").write_text(json.dumps(ed_status), encoding="utf-8")
        ed_apply_ep = _endpoint(self.editor_router, "POST", "/api/v2/gaussian-editor-tasks/{task_id}/apply-recipe")

        # NaN checkpoint must be rejected (422)
        recipe_same = {
            "schema_version": 1,
            "kind": "gaussian_editor_recipe",
            "coordinate_frame": {"epsg": "4549", "origin": [552300.0, 3080100.0, 200.0]},
            "rules": [{"type": "polygon", "action": "keep", "points": [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0]]}],
        }
        with self.assertRaises(HTTPException) as ctx:
            _call(ed_apply_ep, ed_id, {
                "recipe": recipe_same,
                "check_points": [{"old_xyz": ["NaN", 0.0, 0.0], "new_xyz": [0.0, 0.0, 0.0]}],
                "commit": False,
            })
        self.assertEqual(ctx.exception.status_code, 422)

        # Empty checkpoints must report checkpoints_verified=False
        preview = _call(ed_apply_ep, ed_id, {"recipe": recipe_same, "commit": False})
        self.assertTrue(preview["alignment"]["crs_mapped"])
        self.assertFalse(preview["alignment"]["checkpoints_verified"])

        # Unverified recipe with commit=True must be rejected (422), commit=False allowed
        recipe_no_crs = {
            "schema_version": 1,
            "kind": "gaussian_editor_recipe",
            "coordinate_frame": {"epsg": "", "origin": None},
            "rules": [{"type": "polygon", "action": "keep", "points": [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0]]}],
        }
        with self.assertRaises(HTTPException) as ctx:
            _call(ed_apply_ep, ed_id, {"recipe": recipe_no_crs, "allow_unverified": True, "commit": True})
        self.assertEqual(ctx.exception.status_code, 422)
        ok_preview = _call(ed_apply_ep, ed_id, {"recipe": recipe_no_crs, "allow_unverified": True, "commit": False})
        self.assertFalse(ok_preview["committed"])
        self.assertFalse(ok_preview["alignment"]["crs_mapped"])

        # Cross-CRS (4548 -> 4549) with sphere rule must be rejected (422)
        recipe_cross_sphere = {
            "schema_version": 1,
            "kind": "gaussian_editor_recipe",
            "coordinate_frame": {"epsg": "4548", "origin": [500000.0, 3080100.0, 200.0]},
            "rules": [{"type": "sphere", "action": "remove", "center": [1.0, 2.0, 3.0], "radius": 2.0}],
        }
        with self.assertRaises(HTTPException) as ctx:
            _call(ed_apply_ep, ed_id, {"recipe": recipe_cross_sphere, "commit": False})
        self.assertEqual(ctx.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
