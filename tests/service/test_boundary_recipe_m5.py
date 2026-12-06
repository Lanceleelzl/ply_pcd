"""Milestone M5 acceptance tests: portable recipes, role rebinding on swapped models, CRS origin shift, and residual gate."""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
import shutil
import tempfile
import time
import unittest
import uuid

from fastapi import APIRouter, HTTPException

from service.routes.gaussian_editor import EditorTasks, create_editor_router
from service.routes.gaussian_merge import MergeTasks, create_merge_router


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


class BoundaryRecipeM5Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="m5-recipe-test-"))
        self.workspace_id = str(uuid.uuid4())
        self.merge_tasks = MergeTasks(self.tmp, converter=["node"])
        self.editor_tasks = EditorTasks(self.tmp, converter=["node"], worker="worker", retention_hours=24)
        self.merge_router = create_merge_router(self.merge_tasks)
        self.editor_router = create_editor_router(self.editor_tasks)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_merge_recipe_role_rebinding_origin_shift_and_residual_gate(self) -> None:
        # Old task: model-0 = tower (target), model-1 = corridor; origin = (552300, 3080100, 200)
        old_id = str(uuid.uuid4())
        old_dir = self.tmp / "gaussian-merge-tasks" / old_id
        old_dir.mkdir(parents=True)
        old_status = {
            "task_id": old_id,
            "workspace_id": self.workspace_id,
            "resource_token": "tok-old",
            "created_at_unix": time.time(),
            "axes": [1, 2, 3],
            "units_confirmed": True,
            "target_model": 0,
            "level_count": 1,
            "merge_status": "editing",
            "cache_status": "not_requested",
            "regions": [{
                "kind": "per_model",
                "actions": ["none", "remove_inside"],
                "polygon": [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]],
            }],
            "models": [
                {"name": "tower-old", "epsg": "4549", "offset": [552300.0, 3080100.0, 200.0], "correction": [0, 0, 0], "lods": []},
                {"name": "corridor-old", "epsg": "4549", "offset": [552300.0, 3080100.0, 200.0], "correction": [0, 0, 0], "lods": []},
            ],
        }
        (old_dir / "status.json").write_text(json.dumps(old_status), encoding="utf-8")

        # New task: SWAPPED order (0 = corridor-new, 1 = tower-new) and SHIFTED origin (+100, -50, +5)
        new_id = str(uuid.uuid4())
        new_dir = self.tmp / "gaussian-merge-tasks" / new_id
        new_dir.mkdir(parents=True)
        new_status = {
            "task_id": new_id,
            "workspace_id": self.workspace_id,
            "resource_token": "tok-new",
            "created_at_unix": time.time(),
            "axes": [1, 2, 3],
            "units_confirmed": True,
            "target_model": 0,
            "level_count": 1,
            "merge_status": "editing",
            "cache_status": "not_requested",
            "regions": [],
            "models": [
                {"name": "corridor-new", "epsg": "4549", "offset": [552400.0, 3080050.0, 205.0], "correction": [0, 0, 0], "lods": []},
                {"name": "tower-new", "epsg": "4549", "offset": [552400.0, 3080050.0, 205.0], "correction": [0, 0, 0], "lods": []},
            ],
        }
        (new_dir / "status.json").write_text(json.dumps(new_status), encoding="utf-8")

        recipe_ep = _endpoint(self.merge_router, "GET", "/api/v2/gaussian-merges/{task_id}/recipe")
        apply_ep = _endpoint(self.merge_router, "POST", "/api/v2/gaussian-merges/{task_id}/apply-recipe")

        recipe = _call(recipe_ep, old_id)
        self.assertEqual(recipe["kind"], "gaussian_merge_recipe")
        self.assertEqual(recipe["coordinate_frame"]["target_role_id"], "model-0")
        self.assertNotIn("resource_token", json.dumps(recipe))

        # Missing role binding must be rejected (422)
        with self.assertRaises(HTTPException) as ctx:
            _call(apply_ep, new_id, {"recipe": recipe, "role_binding": {"model-0": 1}})
        self.assertEqual(ctx.exception.status_code, 422)

        # Residual gate blocks out-of-tolerance checkpoint (2.5 m error > 0.5 m threshold)
        with self.assertRaises(HTTPException) as ctx:
            _call(apply_ep, new_id, {
                "recipe": recipe,
                "role_binding": {"model-0": 1, "model-1": 0},
                "check_points": [{"old_xyz": [5.0, 5.0, 10.0], "new_xyz": [-92.5, 55.0, 5.0]}],
                "max_residual_m": 0.5,
            })
        self.assertEqual(ctx.exception.status_code, 422)

        # Valid role rebinding + in-tolerance checkpoint succeeds and maps actions & polygon accurately
        applied = _call(apply_ep, new_id, {
            "recipe": recipe,
            "role_binding": {"model-0": 1, "model-1": 0},
            "check_points": [{"old_xyz": [5.0, 5.0, 10.0], "new_xyz": [-95.0, 55.0, 5.0]}],
            "max_residual_m": 0.5,
            "commit": True,
        })
        self.assertTrue(applied["committed"])
        self.assertTrue(applied["alignment"]["verified"])
        # Target model switched to index 1 (tower-new)
        self.assertEqual(applied["target_model"], 1)
        # Actions flipped so corridor-new (0) is clipped and tower-new (1) is kept!
        self.assertEqual(applied["regions"][0]["actions"], ["remove_inside", "none"])
        # Polygon shifted by old_origin - new_origin = (-100, +50)
        self.assertEqual(applied["regions"][0]["polygon"][0], [-100.0, 50.0])
        self.assertEqual(applied["regions"][0]["polygon"][2], [-90.0, 60.0])

    def test_editor_recipe_strips_stale_lod_and_decimation_and_shifts_rules(self) -> None:
        old_id = str(uuid.uuid4())
        old_dir = self.tmp / "gaussian-editor-tasks" / old_id
        old_dir.mkdir(parents=True)
        old_status = {
            "task_id": old_id,
            "workspace_id": self.workspace_id,
            "resource_token": "tok-e1",
            "created_at_unix": time.time(),
            "input_kind": "single",
            "filename": "tower-old.ply",
            "format": "gaussian_ply",
            "status": "ready",
            "coordinate_metadata": {"epsg": "4549", "offset": ["552300", "3080100", "200"], "source": "header"},
            "history": [{
                "label": "铁塔裁剪",
                "at": time.time(),
                "state": {
                    "rules": [
                        {"type": "polygon", "action": "keep", "points": [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0]]},
                        {"type": "sphere", "action": "remove", "center": [5.0, 5.0, 2.0], "radius": 1.5},
                    ],
                    "selected_lods": [0, 1, 2],
                    "decimation": {"version": "v99", "level": 0, "target_count": 50000},
                },
            }],
            "history_cursor": 0,
            "versions": [],
            "lods": [],
            "derived_lods": [],
        }
        (old_dir / "status.json").write_text(json.dumps(old_status), encoding="utf-8")

        new_id = str(uuid.uuid4())
        new_dir = self.tmp / "gaussian-editor-tasks" / new_id
        new_dir.mkdir(parents=True)
        new_status = {
            "task_id": new_id,
            "workspace_id": self.workspace_id,
            "resource_token": "tok-e2",
            "created_at_unix": time.time(),
            "input_kind": "single",
            "filename": "tower-new.ply",
            "format": "gaussian_ply",
            "status": "ready",
            "coordinate_metadata": {"epsg": "4549", "offset": ["552350", "3080120", "210"], "source": "header"},
            "history": [{"label": "初始", "at": time.time(), "state": {"rules": [], "selected_lods": [0]}}],
            "history_cursor": 0,
            "versions": [],
            "lods": [],
            "derived_lods": [],
        }
        (new_dir / "status.json").write_text(json.dumps(new_status), encoding="utf-8")

        ed_recipe_ep = _endpoint(self.editor_router, "GET", "/api/v2/gaussian-editor-tasks/{task_id}/recipe")
        ed_apply_ep = _endpoint(self.editor_router, "POST", "/api/v2/gaussian-editor-tasks/{task_id}/apply-recipe")

        recipe = _call(ed_recipe_ep, old_id, None)
        applied = _call(ed_apply_ep, new_id, {"recipe": recipe, "commit": True})
        self.assertTrue(applied["committed"])
        self.assertTrue(applied["alignment"]["verified"])
        # Target's own selected_lods preserved, stale decimation stripped!
        self.assertEqual(applied["state"]["selected_lods"], [0])
        self.assertNotIn("decimation", applied["state"])
        # Polygon & sphere shifted by (-50, -20, -10)
        self.assertEqual(applied["state"]["rules"][0]["points"][0], [-50.0, -20.0])
        self.assertEqual(applied["state"]["rules"][1]["center"], [-45.0, -15.0, -8.0])


if __name__ == "__main__":
    unittest.main()
