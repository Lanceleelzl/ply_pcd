import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from service.config import SERVICE_VERSION, load_ui_config
from service.routes.web import create_web_router


class UiConfigTests(unittest.TestCase):
    def test_reads_watermark_and_versions_from_config_dir(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg = Path(folder)
            (cfg / "local.json").write_text(
                json.dumps(
                    {
                        "port": 8865,
                        "watermark": {
                            "enabled": True,
                            "text": "ZKMP·GEOSV",
                            "show_version": True,
                        },
                    }
                ),
                encoding="utf-8",
            )
            (cfg / "versions.json").write_text(
                json.dumps(
                    {
                        "app_version": "1.2.3",
                        "modules": {
                            "viewer": {"version": "1.2.4"},
                            "editor": {"version": "1.2.5"},
                        },
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("REGISTRATION_WATERMARK_ENABLED", None)
                os.environ.pop("REGISTRATION_WATERMARK_TEXT", None)
                result = load_ui_config(cfg)

            wm = result["watermark"]
            self.assertTrue(wm["enabled"])
            self.assertEqual(wm["text"], "ZKMP·GEOSV")
            self.assertTrue(wm["show_version"])
            self.assertEqual(wm["version"], "1.2.3")
            self.assertEqual(wm["module_versions"], {"viewer": "1.2.4", "editor": "1.2.5"})

    def test_disabled_or_blank_text_disables_watermark(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg = Path(folder)
            (cfg / "local.json").write_text(
                json.dumps({"watermark": {"enabled": False, "text": "ZKMP·GEOSV"}}),
                encoding="utf-8",
            )
            self.assertFalse(load_ui_config(cfg)["watermark"]["enabled"])

            (cfg / "local.json").write_text(
                json.dumps({"watermark": {"enabled": True, "text": "   "}}),
                encoding="utf-8",
            )
            self.assertFalse(load_ui_config(cfg)["watermark"]["enabled"])

    def test_missing_config_falls_back_to_service_version(self):
        with tempfile.TemporaryDirectory() as folder:
            result = load_ui_config(Path(folder))
            self.assertEqual(result["watermark"]["version"], SERVICE_VERSION)
            self.assertTrue(result["watermark"]["enabled"])

    def test_web_router_exposes_ui_config_endpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            expected = {
                "watermark": {
                    "enabled": True,
                    "text": "ZKMP·GEOSV",
                    "show_version": True,
                    "version": "1.0.0",
                    "module_versions": {"viewer": "1.0.0"},
                }
            }
            router = create_web_router(
                root,
                lambda sid: root / sid,
                lambda path: {},
                read_ui_config=lambda: expected,
            )
            route = next(r for r in router.routes if getattr(r, "path", None) == "/api/ui-config")
            result = asyncio.run(route.endpoint())
            self.assertEqual(result, expected)
