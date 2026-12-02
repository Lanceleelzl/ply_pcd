import io
import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException, UploadFile

from service.routes import gim as gim_route
from service.routes.gim import SIGNATURE, build_package


class GimPackageTests(unittest.TestCase):
    def test_invalid_signature(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(ValueError):
            build_package(io.BytesIO(b"invalid"), Path(folder))

    def test_broken_archive(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(ValueError):
            build_package(io.BytesIO(b"GIMPKGS\x00" + SIGNATURE + bytes(100)), Path(folder))

    def test_reads_geometry_and_attribute_groups(self):
        tool = shutil.which("bsdtar") or shutil.which("tar")
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            for directory in ("CBM", "MOD", "DEV"):
                (root / directory).mkdir()
            (root / "CBM/project.cbm").write_text("SUBSYSTEM=part.cbm", encoding="utf-8")
            (root / "CBM/part.cbm").write_text("PARTNAME=套管", encoding="utf-8")
            (root / "CBM/part.prop").write_text("[工程属性]\n相序==B\n实物ID==", encoding="utf-8")
            (root / "MOD/shape.mod").write_bytes(b"<Device/>")
            (root / "DEV/building.ifc").write_bytes(b"ISO-10303-21;")
            subprocess.run([tool, "--format=7zip", "-cf", "fixture.7z", "CBM", "MOD", "DEV"], cwd=root, check=True)
            packed = io.BytesIO(b"GIMPKGS" + bytes(128) + (root / "fixture.7z").read_bytes())
            with zipfile.ZipFile(build_package(packed, root)) as result:
                index = json.loads(result.read("index.json"))
                self.assertEqual(index["objects"]["cbm/part.cbm"]["PARTNAME"], "套管")
                self.assertEqual(index["attrs"]["cbm/part.prop"], [["工程属性", "相序", "B"], ["工程属性", "实物ID", ""]])
                self.assertEqual(result.read("mod/shape.mod"), b"<Device/>")
                self.assertEqual(result.read("dev/building.ifc"), b"ISO-10303-21;")
                self.assertEqual(index["counts"]["ifc"], 1)

    def test_parse_caches_and_reuses_by_sha256(self):
        tool = shutil.which("bsdtar") or shutil.which("tar")
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            (root / "CBM").mkdir()
            (root / "CBM/project.cbm").write_text("SUBSYSTEM=part.cbm", encoding="utf-8")
            (root / "CBM/part.cbm").write_text("PARTNAME=套管", encoding="utf-8")
            subprocess.run([tool, "--format=7zip", "-cf", "fixture.7z", "CBM"], cwd=root, check=True)
            payload = b"GIMPKGS" + bytes(128) + (root / "fixture.7z").read_bytes()
            digest = gim_route.sha256_file(io.BytesIO(payload))
            with patch.object(gim_route, "RUNTIME_ROOT", root / "runtime"):
                with self.assertRaises(HTTPException) as not_found:
                    gim_route.get_cached_gim(digest)
                self.assertEqual(not_found.exception.status_code, 404)
                with self.assertRaises(HTTPException) as bad_req:
                    gim_route.get_cached_gim("not-a-hash")
                self.assertEqual(bad_req.exception.status_code, 400)

                first = gim_route.parse_gim(UploadFile(file=io.BytesIO(payload), filename="demo.gim"))
                self.assertTrue(Path(first.path).is_file())
                cached = gim_route.get_cached_gim(digest)
                self.assertEqual(Path(cached.path), Path(first.path))
                with zipfile.ZipFile(cached.path) as zf:
                    self.assertIn("index.json", zf.namelist())
                with patch.object(gim_route, "build_package", side_effect=AssertionError("should reuse cache")):
                    second = gim_route.parse_gim(UploadFile(file=io.BytesIO(payload), filename="demo.gim"))
                    self.assertEqual(Path(second.path), Path(first.path))
