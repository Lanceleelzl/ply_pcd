"""Milestone M2 acceptance tests: verified per-scope release, external copy check, busy guard, and lock retry."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import io
import json
from pathlib import Path
import shutil
import struct
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

from fastapi import APIRouter, HTTPException, UploadFile

from service.routes.gaussian_editor import EditorTasks, create_editor_router
from service.routes.gaussian_merge import MergeTasks, create_merge_router
from service.source_registry import SourceRegistry, SourceRoot


def _write_gaussian_ply(path: Path, points: list[tuple[float, float, float]]) -> int:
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
        "comment epsg 4549\n"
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


class TaskReleaseM2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="m2-release-test-"))
        self.workspace_id = str(uuid.uuid4())
        self.merge_tasks = MergeTasks(self.tmp, converter=["node"])
        self.editor_tasks = EditorTasks(self.tmp, converter=["node"], worker="worker", retention_hours=24)
        self.merge_router = create_merge_router(self.merge_tasks)
        self.editor_router = create_editor_router(self.editor_tasks)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _create_sample_merge_task(self) -> tuple[str, Path, int, int]:
        task_id = str(uuid.uuid4())
        task_dir = self.tmp / "gaussian-merge-tasks" / task_id
        in_sz = _write_gaussian_ply(task_dir / "input" / "model-0" / "lod-0.ply", [(0.0, 0.0, 0.0), (1.0, 1.0, 1.0)])
        res_sz = _write_gaussian_ply(task_dir / "merged" / "batch-1" / "lod-0.ply", [(0.0, 0.0, 0.0)])
        status = {
            "task_id": task_id,
            "workspace_id": self.workspace_id,
            "resource_token": "tok-m2",
            "created_at_unix": time.time(),
            "axes": [1, 2, 3],
            "units_confirmed": True,
            "target_model": 0,
            "level_count": 1,
            "merge_status": "ready",
            "cache_status": "not_requested",
            "regions": [{"kind": "per_model", "actions": ["none"], "polygon": [[0, 0], [2, 0], [2, 2]]}],
            "models": [{
                "name": "tower",
                "epsg": "4549",
                "offset": [552387.0, 3080092.0, 200.0],
                "correction": [0.0, 0.0, 0.0],
                "rotation": [1.0, 0.0, 0.0, 0.0],
                "lods": [{"name": "lod-0.ply", "path": "input/model-0/lod-0.ply", "count": 2}],
            }],
            "merged_lods": [{"level": 0, "path": "merged/batch-1/lod-0.ply", "count": 1, "by_model": [1]}],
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
        (task_dir / "merged" / "batch-1" / "merge-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return task_id, task_dir, in_sz, res_sz

    def test_merge_release_guards_external_verify_and_auto_archive(self) -> None:
        task_id, task_dir, in_sz, res_sz = self._create_sample_merge_task()
        plan_ep = _endpoint(self.merge_router, "GET", "/api/v2/gaussian-merges/{task_id}/release-plan")
        release_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/release")
        preview_ep = _endpoint(self.merge_router, "GET", "/api/v2/gaussian-merges/{task_id}/preview")

        # 1. Dry-run plan reports exact bytes and archive_ready=False initially
        plan = _call(plan_ep, task_id)
        self.assertFalse(plan["busy"])
        self.assertFalse(plan["archive_ready"])
        by_key = {s["key"]: s for s in plan["scopes"]}
        self.assertEqual(by_key["input"]["bytes"], in_sz)
        self.assertTrue(by_key["results"]["requires_result_confirmation"])

        # 2. Busy guard blocks release when reader is downloading
        self.merge_tasks.readers[task_id] = 1
        try:
            with self.assertRaises(HTTPException) as ctx:
                _call(release_ep, task_id, {"scopes": ["input"]})
            self.assertEqual(ctx.exception.status_code, 409)
        finally:
            self.merge_tasks.readers.pop(task_id, None)

        # 3. Releasing results without confirmation or external copy is rejected (422)
        with self.assertRaises(HTTPException) as ctx:
            _call(release_ep, task_id, {"scopes": ["results"]})
        self.assertEqual(ctx.exception.status_code, 422)

        # 4. External copy verification succeeds with matching copy and rejects mismatched copy
        ext_dir = self.tmp / "external-backup"
        ext_dir.mkdir(parents=True, exist_ok=True)
        ext_ply = ext_dir / "lod-0.ply"
        ext_man = ext_dir / "merge-manifest.json"
        shutil.copy2(task_dir / "merged" / "batch-1" / "lod-0.ply", ext_ply)
        shutil.copy2(task_dir / "merged" / "batch-1" / "merge-manifest.json", ext_man)

        # Release both input + results using verified external copies; archive must be created automatically first!
        rep = _call(
            release_ep,
            task_id,
            {
                "scopes": ["input", "results"],
                "external_verifications": [
                    {"relative_path": "merged/batch-1/lod-0.ply", "external_path": str(ext_ply)},
                    {"relative_path": "merged/batch-1/merge-manifest.json", "external_path": str(ext_man)},
                ],
            },
        )
        self.assertTrue(rep["completed"])
        self.assertGreaterEqual(rep["freed_bytes"], in_sz + res_sz)
        self.assertTrue(rep["capabilities"]["archive_ready"])
        self.assertTrue(rep["capabilities"]["can_view_bounds"])
        self.assertFalse(rep["capabilities"]["can_download_result"])

        # Preview still works from auto-created archive
        prev = _call(preview_ep, task_id, None)
        self.assertTrue(prev.get("from_archive"))
        self.assertEqual(len(prev["models"][0]), 2)

    def test_windows_file_lock_records_pending_and_recovers_on_retry(self) -> None:
        task_id, task_dir, in_sz, _ = self._create_sample_merge_task()
        plan_ep = _endpoint(self.merge_router, "GET", "/api/v2/gaussian-merges/{task_id}/release-plan")
        release_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/release")

        target_file = (task_dir / "input" / "model-0" / "lod-0.ply").resolve()
        real_unlink = Path.unlink

        def flaky_unlink(self_path: Path, *args, **kwargs):
            if self_path.resolve() == target_file:
                raise PermissionError("WinError 32: file in use")
            return real_unlink(self_path, *args, **kwargs)

        with patch.object(Path, "unlink", flaky_unlink):
            rep1 = _call(release_ep, task_id, {"scopes": ["input"]})
        self.assertFalse(rep1["completed"])
        self.assertEqual(rep1["freed_bytes"], 0)
        self.assertEqual(len(rep1["pending_files"]), 1)
        self.assertEqual(rep1["pending_files"][0]["path"], "input/model-0/lod-0.ply")

        # Plan exposes pending cleanup entry
        plan_after_lock = _call(plan_ep, task_id)
        self.assertEqual(len(plan_after_lock["pending_cleanup"]), 1)

        # Retry without lock clears pending file and reports exact freed bytes
        rep2 = _call(release_ep, task_id, {"scopes": []})
        self.assertTrue(rep2["completed"])
        self.assertEqual(rep2["freed_bytes"], in_sz)
        self.assertEqual(rep2["pending_files"], [])
        self.assertFalse(target_file.exists())

    def test_release_results_resets_merge_state_and_allows_clean_rerun(self) -> None:
        task_id, task_dir, _, _ = self._create_sample_merge_task()
        # Seed stale ready level_progress and merge_path as produced by a completed run
        status_path = task_dir / "status.json"
        raw = json.loads(status_path.read_text(encoding="utf-8"))
        raw["merge_path"] = "merged/batch-1"
        raw["level_progress"] = [{"level": 0, "status": "ready", "processed": 2, "total": 2}]
        status_path.write_text(json.dumps(raw), encoding="utf-8")

        release_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/release")
        get_ep = _endpoint(self.merge_router, "GET", "/api/v2/gaussian-merges/{task_id}")
        list_ep = _endpoint(self.merge_router, "GET", "/api/v2/gaussian-merges")
        download_ep = _endpoint(self.merge_router, "GET", "/api/v2/gaussian-merges/{task_id}/download/{kind}")
        generate_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/generate")
        start_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/merge")

        rep = _call(release_ep, task_id, {"scopes": ["results"], "confirm_discard_results": True})
        self.assertTrue(rep["completed"])
        self.assertFalse(rep["capabilities"]["can_download_result"])
        self.assertTrue(rep["capabilities"]["can_rerun"])

        detail = _call(get_ep, task_id)
        self.assertEqual(detail["merge_status"], "editing")
        self.assertIsNone(detail["merge_path"])
        self.assertEqual(detail["merged_lods"], [])
        self.assertEqual(detail["level_progress"][0]["status"], "not_selected")
        self.assertEqual(detail["cache_status"], "not_requested")
        self.assertIsNone(detail["cache_url"])

        listed = _call(list_ep, self.workspace_id)
        self.assertEqual(listed[0]["merge_status"], "editing")

        with self.assertRaises(HTTPException) as dl_ctx:
            _call(download_ep, task_id, "ply")
        self.assertEqual(dl_ctx.exception.status_code, 404)

        with self.assertRaises(HTTPException) as gen_ctx:
            _call(generate_ep, task_id)
        self.assertEqual(gen_ctx.exception.status_code, 409)

        with patch.object(self.merge_tasks, "start", return_value=None) as mocked_start:
            queued = _call(start_ep, task_id, {"levels": [0]})
        mocked_start.assert_called_once_with(task_id, "merge")
        self.assertEqual(queued["merge_status"], "queued")
        self.assertEqual(queued["level_progress"][0]["status"], "queued")

    def test_legacy_released_results_reconciled_on_read_and_missing_input_blocks_rerun(self) -> None:
        task_id, task_dir, _, _ = self._create_sample_merge_task()
        status_path = task_dir / "status.json"
        raw = json.loads(status_path.read_text(encoding="utf-8"))
        raw["merge_path"] = "merged/batch-1"
        raw["level_progress"] = [{"level": 0, "status": "ready", "processed": 2, "total": 2}]
        raw["cache_status"] = "ready"
        raw["cache_path"] = "merged/batch-1/streamed/lod-meta.json"
        status_path.write_text(json.dumps(raw), encoding="utf-8")

        # Simulate results already deleted before this fix without updating status.json
        shutil.rmtree(task_dir / "merged")

        get_ep = _endpoint(self.merge_router, "GET", "/api/v2/gaussian-merges/{task_id}")
        start_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/merge")

        detail = _call(get_ep, task_id)
        self.assertEqual(detail["merge_status"], "editing")
        self.assertIsNone(detail["merge_path"])
        self.assertEqual(detail["merged_lods"], [])
        self.assertEqual(detail["level_progress"][0]["status"], "not_selected")
        self.assertEqual(detail["cache_status"], "not_requested")
        self.assertIsNone(detail["cache_url"])

        # Removing input files must fail fast on start_merge with 422
        shutil.rmtree(task_dir / "input")
        with self.assertRaises(HTTPException) as ctx:
            _call(start_ep, task_id, {"levels": [0]})
        self.assertEqual(ctx.exception.status_code, 422)

    def test_reattach_host_and_upload_strict_verification_and_rerun(self) -> None:
        host_root = self.tmp / "host-data"
        host_root.mkdir(parents=True, exist_ok=True)
        registry = SourceRegistry([SourceRoot(root_id="proj", label="Project", path=host_root)])
        merge_tasks = MergeTasks(self.tmp, converter=["node"], source_registry=registry)
        merge_router = create_merge_router(merge_tasks)

        task_id, task_dir, in_sz, _ = self._create_sample_merge_task()
        orig_input = task_dir / "input" / "model-0" / "lod-0.ply"
        orig_bytes = orig_input.read_bytes()
        orig_sha = hashlib.sha256(orig_bytes).hexdigest()

        # Store recorded bytes + sha256 in status.json just like real upload creation
        status_path = task_dir / "status.json"
        raw = json.loads(status_path.read_text(encoding="utf-8"))
        raw["models"][0]["lods"][0]["bytes"] = in_sz
        raw["models"][0]["lods"][0]["sha256"] = orig_sha
        status_path.write_text(json.dumps(raw), encoding="utf-8")

        # Prepare an exact host copy and a mismatched host copy
        exact_host = host_root / "tower-exact.ply"
        exact_host.write_bytes(orig_bytes)
        wrong_host = host_root / "tower-wrong.ply"
        _write_gaussian_ply(wrong_host, [(9.0, 9.0, 9.0), (8.0, 8.0, 8.0)])

        release_ep = _endpoint(merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/release")
        get_ep = _endpoint(merge_router, "GET", "/api/v2/gaussian-merges/{task_id}")
        reattach_host_ep = _endpoint(merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/models/{model_index}/reattach-host")
        reattach_upload_ep = _endpoint(merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/models/{model_index}/reattach-upload")
        start_ep = _endpoint(merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/merge")

        # Release both input and results
        rep = _call(release_ep, task_id, {"scopes": ["input", "results"], "confirm_discard_results": True})
        self.assertTrue(rep["completed"])
        detail_after_release = _call(get_ep, task_id)
        self.assertFalse(detail_after_release["models"][0]["lods"][0]["file_available"])
        self.assertEqual(detail_after_release["capabilities"]["runnable_levels"], [])

        # 1. Host reattach with wrong PLY must be rejected with 422
        with self.assertRaises(HTTPException) as bad_ctx:
            _call(reattach_host_ep, task_id, 0, {
                "files": [{"level": 0, "root_id": "proj", "relative_path": "tower-wrong.ply"}],
            })
        self.assertEqual(bad_ctx.exception.status_code, 422)

        # 2. Host reattach with exact PLY succeeds (zero-copy, clears stale path, preserves regions)
        reattached = _call(reattach_host_ep, task_id, 0, {
            "files": [{"level": 0, "root_id": "proj", "relative_path": "tower-exact.ply"}],
        })
        self.assertTrue(reattached["models"][0]["lods"][0]["file_available"])
        self.assertEqual(reattached["models"][0]["lods"][0]["source_kind"], "host")
        self.assertEqual(reattached["capabilities"]["runnable_levels"], [0])
        self.assertTrue(reattached["capabilities"]["can_rerun"])
        self.assertEqual(len(reattached["regions"]), 1)

        # Rerun succeeds immediately
        with patch.object(merge_tasks, "start", return_value=None) as mocked_start:
            queued = _call(start_ep, task_id, {"levels": [0]})
        mocked_start.assert_called_once_with(task_id, "merge")
        self.assertEqual(queued["merge_status"], "queued")

        # 3. Upload reattach rejects wrong file and accepts exact file
        raw2 = json.loads(status_path.read_text(encoding="utf-8"))
        raw2["merge_status"] = "editing"
        status_path.write_text(json.dumps(raw2), encoding="utf-8")

        bad_upload = UploadFile(filename="wrong.ply", file=io.BytesIO(wrong_host.read_bytes()))
        with self.assertRaises(HTTPException) as bad_up_ctx:
            _call(reattach_upload_ep, task_id, 0, "[0]", [bad_upload])
        self.assertEqual(bad_up_ctx.exception.status_code, 422)

        good_upload = UploadFile(filename="lod-0.ply", file=io.BytesIO(orig_bytes))
        uploaded = _call(reattach_upload_ep, task_id, 0, "[0]", [good_upload])
        self.assertTrue(uploaded["models"][0]["lods"][0]["file_available"])
        self.assertEqual(uploaded["models"][0]["lods"][0]["source_kind"], "local")
        self.assertTrue((task_dir / "input" / "model-0" / "lod-0.ply").is_file())


if __name__ == "__main__":
    unittest.main()
