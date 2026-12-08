import asyncio
import io
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi import UploadFile

from service.merge_output_store import (
    OutputDirectoryGrants,
    create_exclusive_batch_dir,
    external_batch_info,
    record_batch_files,
    register_output_batch,
    resolve_output_path,
)
from service.routes.gaussian_merge import MergeTasks, create_merge_resource_router, create_merge_router
from service.source_registry import SourceRegistry
from tests.service.test_gaussian_merge_routes import gaussian


class MergeOutputStoreTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_grants_are_one_time_and_scoped(self):
        grants = OutputDirectoryGrants()
        out_dir = self.root / "dest"
        out_dir.mkdir()
        grant = grants.issue("task-1", "merge", out_dir)
        with self.assertRaisesRegex(ValueError, "不匹配"):
            grants.consume(grant.token, "task-2", "merge")
        # Re-issue after mismatch popped token
        grant2 = grants.issue("task-1", "merge", out_dir)
        resolved = grants.consume(grant2.token, "task-1", "merge")
        self.assertEqual(resolved, out_dir.resolve())
        with self.assertRaisesRegex(ValueError, "无效或已过期"):
            grants.consume(grant2.token, "task-1", "merge")

    def test_exclusive_batch_dir_never_overwrites_and_blocks_escape(self):
        task_dir = self.root / "task"
        task_dir.mkdir()
        parent = self.root / "external_root"
        parent.mkdir()
        b1, d1 = create_exclusive_batch_dir(parent, "merge", "fe300d95-0000-0000-0000-000000000000")
        b2, d2 = create_exclusive_batch_dir(parent, "merge", "fe300d95-0000-0000-0000-000000000000")
        self.assertNotEqual(b1, b2)
        self.assertNotEqual(d1, d2)
        register_output_batch(task_dir, b1, "merge", d1)
        (d1 / "lod-0.ply").write_bytes(b"ply")
        (d1 / "extra-secret.txt").write_bytes(b"nope")
        record_batch_files(task_dir, b1, ["lod-0.ply"])

        self.assertEqual(resolve_output_path(task_dir, f"external/{b1}/lod-0.ply", require_registered_file=True), (d1 / "lod-0.ply").resolve())
        with self.assertRaises(FileNotFoundError):
            resolve_output_path(task_dir, f"external/{b1}/extra-secret.txt", require_registered_file=True)
        with self.assertRaises(ValueError):
            resolve_output_path(task_dir, f"external/{b1}/../outside.txt")

    async def test_external_merge_writes_independent_dir_and_survives_offline_check(self):
        runtime = self.root / "runtime"
        tasks = MergeTasks(runtime, ["node", "fake-converter"], source_registry=SourceRegistry([]))
        router = create_merge_router(tasks)
        routes = {route.name: route.endpoint for route in router.routes}
        resource_router = create_merge_resource_router(tasks)
        self.assertTrue(len(resource_router.routes) == 1)

        created = await routes["create_merge"](str(uuid.uuid4()), "[1,1]", [
            gaussian("a.ply", 1000), gaussian("b.ply", 1004)])
        task_id = created["task_id"]
        routes["save_regions"](task_id, {
            "axes": [1, 2, 3],
            "units_confirmed": True,
            "corrections": [[0, 0, 0], [0, 0, 0]],
            "regions": [],
        })

        ext_parent = self.root / "user-d-drive"
        ext_parent.mkdir()

        class _FakeClient:
            host = "127.0.0.1"

        class _FakeURL:
            hostname = "127.0.0.1"

        class _FakeRequest:
            client = _FakeClient()
            url = _FakeURL()
            headers = {}

        with patch("service.routes.gaussian_merge.is_local_desktop_request", return_value=True):
            picked = await routes["pick_output_dir"](
                task_id, _FakeRequest(), {"operation": "merge", "directory": str(ext_parent)}
            )
        self.assertTrue(picked["supported"])
        self.assertFalse(picked["cancelled"])
        grant_token = picked["grant_token"]

        await routes["start_merge"](task_id, {"levels": [0], "output_grant": grant_token})
        await asyncio.wait_for(tasks.running[task_id], 10)
        presented = routes["get_merge"](task_id)
        self.assertEqual(presented["merge_status"], "ready")
        self.assertTrue(presented["merge_path"].startswith("external/"))
        self.assertTrue(presented["external_merge_available"])
        ext_dir = Path(presented["external_merge_dir"])
        self.assertTrue((ext_dir / "lod-0.ply").is_file())
        self.assertTrue((ext_dir / "merge-manifest.json").is_file())

        # Simulate external drive temporarily offline: pointer must NOT be wiped
        shutil.rmtree(ext_dir)
        offline = routes["get_merge"](task_id)
        self.assertEqual(offline["merge_status"], "ready")
        self.assertEqual(offline["external_merge_dir"], str(ext_dir))
        self.assertFalse(offline["external_merge_available"])
        info = external_batch_info(tasks.directory(task_id), offline["merge_path"])
        self.assertFalse(info["available"])
