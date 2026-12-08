# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import json
import math
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from service.dataset_formats import validate_streamed_sog_directory
from service.dataset_preparation import _generate_streamed_sog
from service.gaussian_sog import (
    build_gpu_diagnostic,
    encode_streamed_sog,
    find_sog_worker,
    is_sog_worker_cuda_ready,
    normalize_nvidia_driver_version,
    parse_generate_options,
    probe_sog_capabilities,
    resolve_sog_config,
)
from service.merge_output_store import (
    collect_streamed_sog_manifest_files,
    record_batch_files,
    register_output_batch,
    registered_batch_files,
    resolve_output_path,
)
from service.streaming_zip import directory_zip_metadata, stream_directory_zip


def _write_binary_ply(path: Path, count: int, *, sh_bands: int = 1, truncate: bool = False) -> None:
    rest = {0: 0, 1: 9, 2: 24, 3: 45}[sh_bands]
    header = [
        "ply",
        "format binary_little_endian 1.0",
        f"element vertex {count}",
        "property float x",
        "property float y",
        "property float z",
        "property float f_dc_0",
        "property float f_dc_1",
        "property float f_dc_2",
    ]
    for i in range(rest):
        header.append(f"property float f_rest_{i}")
    header.extend([
        "property float opacity",
        "property float scale_0",
        "property float scale_1",
        "property float scale_2",
        "property float rot_0",
        "property float rot_1",
        "property float rot_2",
        "property float rot_3",
        "end_header",
    ])
    fmt = "<" + "f" * (14 + rest)
    write_n = max(0, count - 1) if truncate else count
    with path.open("wb") as f:
        f.write(("\n".join(header) + "\n").encode("ascii"))
        for i in range(write_n):
            t = i / max(1, count)
            sh = [0.05 * math.sin(t * 4.0 + r) for r in range(rest)]
            f.write(struct.pack(
                fmt,
                -5.0 + 10.0 * t,
                math.sin(t * 6.0),
                math.cos(t * 6.0),
                0.1 + 0.2 * t,
                0.2,
                0.3 - 0.1 * t,
                *sh,
                0.5,
                -2.5,
                -2.5,
                -2.5,
                1.0,
                0.0,
                0.0,
                0.0,
            ))


class GaussianSogWrapperTest(unittest.TestCase):
    def test_native_worker_end_to_end_with_unicode_path(self) -> None:
        worker = find_sog_worker()
        self.assertIsNotNone(worker, "Expected built gaussian_sog_worker binary")

        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "中文目录 测试"
            work_dir.mkdir(parents=True)
            lod0 = work_dir / "lod-0.ply"
            lod1 = work_dir / "lod-1.ply"
            _write_binary_ply(lod0, 300, sh_bands=1)
            _write_binary_ply(lod1, 63, sh_bands=1)

            destination = work_dir / "out" / "lod-meta.json"
            progress_events: list[tuple[str, int]] = []

            expected = "cpp-cuda" if is_sog_worker_cuda_ready(worker) else "cpp-cpu"
            backend = encode_streamed_sog(
                [lod0, lod1],
                destination,
                fallback_converter=["should-not-run"],
                progress_callback=lambda phase, pct: progress_events.append((phase, pct)),
                backend="cpp",
                sh_iterations=2,
                threads=2,
            )
            self.assertEqual(backend, expected)
            self.assertTrue(destination.is_file())
            validate_streamed_sog_directory(destination)
            meta = json.loads(destination.read_text(encoding="utf-8"))
            self.assertEqual(meta["counts"], [300, 63])
            self.assertEqual(meta["lodLevels"], 2)
            self.assertTrue(any(pct == 100 for _, pct in progress_events))

    def test_native_failure_does_not_silently_fallback(self) -> None:
        self.assertIsNotNone(find_sog_worker())
        with tempfile.TemporaryDirectory() as tmp:
            bad_ply = Path(tmp) / "truncated.ply"
            _write_binary_ply(bad_ply, 20, sh_bands=0, truncate=True)

            with patch("service.gaussian_sog._run_fallback_converter") as fallback_mock:
                with self.assertRaisesRegex(ValueError, "Truncated PLY"):
                    encode_streamed_sog(
                        [bad_ply],
                        Path(tmp) / "out" / "lod-meta.json",
                        fallback_converter=["dummy"],
                        backend="cpp",
                    )
                fallback_mock.assert_not_called()

    def test_auto_routing_prefers_cuda_then_js_gpu_and_preserves_cpu_option(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lod0 = Path(tmp) / "lod-0.ply"
            _write_binary_ply(lod0, 10, sh_bands=0)
            destination = Path(tmp) / "out" / "lod-meta.json"

            # 1. No CUDA -> auto routes to splat-transform GPU (use_gpu=True).
            with patch("service.gaussian_sog.is_sog_worker_cuda_ready", return_value=False), \
                 patch("service.gaussian_sog._run_fallback_converter") as fallback_mock:
                backend = encode_streamed_sog(
                    [lod0],
                    destination,
                    fallback_converter=["node", "splat-transform"],
                )
                self.assertEqual(backend, "js-gpu")
                fallback_mock.assert_called_once()
                self.assertTrue(fallback_mock.call_args.kwargs["use_gpu"])

            # 2. CUDA ready -> auto routes to native C++ CUDA (gpu_mode="cuda").
            with patch("service.gaussian_sog.find_sog_worker", return_value=Path("fake_worker.exe")), \
                 patch("service.gaussian_sog.is_sog_worker_cuda_ready", return_value=True), \
                 patch("service.gaussian_sog._run_native_worker") as native_mock:
                backend = encode_streamed_sog(
                    [lod0],
                    destination,
                    fallback_converter=["node", "splat-transform"],
                )
                self.assertEqual(backend, "cpp-cuda")
                native_mock.assert_called_once()
                self.assertEqual(native_mock.call_args.kwargs["gpu_mode"], "cuda")

            # 3. Explicit cpp-cpu option still preserved.
            with patch("service.gaussian_sog.find_sog_worker", return_value=Path("fake_worker.exe")), \
                 patch("service.gaussian_sog._run_native_worker") as native_mock:
                backend = encode_streamed_sog(
                    [lod0],
                    destination,
                    fallback_converter=["node", "splat-transform"],
                    backend="cpp-cpu",
                )
                self.assertEqual(backend, "cpp-cpu")
                native_mock.assert_called_once()
                self.assertEqual(native_mock.call_args.kwargs["gpu_mode"], "cpu")

    def test_three_tier_quality_presets_and_overrides(self) -> None:
        cfg_default = resolve_sog_config()
        self.assertEqual((cfg_default.quality, cfg_default.sh_bands, cfg_default.sh_search), ("balanced", -1, "ivf"))

        cfg_fast = resolve_sog_config(quality="fast")
        self.assertEqual((cfg_fast.sh_bands, cfg_fast.sh_search), (0, "ivf"))

        cfg_high = resolve_sog_config(quality="high")
        self.assertEqual((cfg_high.sh_bands, cfg_high.sh_search), (-1, "exact"))

        cfg_override = resolve_sog_config(quality="fast", sh_bands=3, sh_search="exact", sh_iterations=6)
        self.assertEqual((cfg_override.sh_bands, cfg_override.sh_search, cfg_override.sh_iterations), (3, "exact", 6))

        with self.assertRaises(ValueError):
            resolve_sog_config(quality="ultra")

    def test_probe_capabilities_and_strict_option_parsing(self) -> None:
        caps = probe_sog_capabilities(has_fallback_converter=True)
        self.assertIn("recommended_backend", caps)
        self.assertIn("gpu_diagnostic", caps)
        self.assertIn("backends", caps)
        self.assertIn("qualities", caps)
        if is_sog_worker_cuda_ready():
            self.assertEqual(caps["recommended_backend"], "cpp-cuda")
            self.assertTrue(caps["cuda_available"])
            self.assertTrue(bool(caps["cuda_device"]))
            self.assertEqual(caps["gpu_diagnostic"]["status"], "ready")

        # Verify WMI driver version normalization (32.0.15.7261 -> 572.61).
        self.assertEqual(normalize_nvidia_driver_version("32.0.15.7261", source="wmi"), ("572.61", (572, 61)))
        self.assertEqual(normalize_nvidia_driver_version("581.83", source="nvidia-smi"), ("581.83", (581, 83)))

        # Verify GPU diagnostic scenarios (zero-DLL design directs users to NVIDIA driver, not CUDA Toolkit).
        d_old = build_gpu_diagnostic(
            cuda_available=False, cuda_device=None, cpp_worker_available=True,
            hw_info={"has_nvidia": True, "gpu_name": "NVIDIA GeForce RTX 3060", "driver_version": "535.98", "driver_source": "nvidia-smi"},
        )
        self.assertEqual(d_old["status"], "driver_too_old")
        self.assertIn("nvidia.cn/drivers", d_old["action_url"])

        d_missing_bin = build_gpu_diagnostic(
            cuda_available=False, cuda_device=None, cpp_worker_available=False,
            hw_info={"has_nvidia": True, "gpu_name": "NVIDIA GeForce RTX 5080", "driver_version": "32.0.15.7261", "driver_source": "wmi"},
        )
        self.assertEqual(d_missing_bin["status"], "cuda_runtime_missing")
        self.assertEqual(d_missing_bin["driver_version"], "572.61")
        self.assertIsNone(d_missing_bin["action_url"])

        d_non_nv = build_gpu_diagnostic(
            cuda_available=False, cuda_device=None, cpp_worker_available=True,
            hw_info={"has_nvidia": False, "gpu_name": "AMD Radeon RX 7900 XTX", "driver_version": "31.0", "driver_source": "wmi"},
        )
        self.assertEqual(d_non_nv["status"], "non_nvidia")
        self.assertIsNone(d_non_nv["action_url"])

        valid = parse_generate_options({"backend": "auto", "quality": "fast", "lod_levels": 3})
        self.assertEqual((valid["backend"], valid["quality"], valid["lod_levels"]), ("auto", "fast", 3))
        self.assertTrue(valid["explicit"])

        for bad_payload in [
            {"lod_levels": True},
            {"lod_levels": 0},
            {"lod_levels": 9},
            {"lod_levels": 3.5},
            {"backend": "unknown"},
            {"quality": "ultra"},
        ]:
            with self.assertRaises(ValueError):
                parse_generate_options(bad_payload)

    def test_single_lod0_derives_requested_total_lod_levels(self) -> None:
        import subprocess as _sp
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "lod0.ply"
            _write_binary_ply(src, 200, sh_bands=1)

            # Request 3 total levels -> LOD 0, LOD 1, LOD 2.
            dest3 = root / "out3" / "lod-meta.json"
            info3: dict = {}
            err3 = _generate_streamed_sog(
                src, dest3, ["dummy"], _sp.run,
                lod_levels=3, backend="cpp", quality="balanced",
                result_info=info3, build_root=root,
            )
            self.assertIsNone(err3)
            validate_streamed_sog_directory(dest3)
            meta3 = json.loads(dest3.read_text(encoding="utf-8"))
            self.assertEqual(meta3["lodLevels"], 3)
            self.assertEqual(len(meta3["counts"]), 3)
            self.assertEqual(meta3["counts"][0], 200)

            # Request 1 total level -> skip decimation, keep single LOD 0.
            dest1 = root / "out1" / "lod-meta.json"
            info1: dict = {}
            err1 = _generate_streamed_sog(
                src, dest1, ["dummy"], _sp.run,
                lod_levels=1, backend="cpp", quality="balanced",
                result_info=info1, build_root=root,
            )
            self.assertIsNone(err1)
            validate_streamed_sog_directory(dest1)
            meta1 = json.loads(dest1.read_text(encoding="utf-8"))
            self.assertEqual(meta1["lodLevels"], 1)
            self.assertEqual(meta1["counts"], [200])

    def test_external_batch_manifest_enforces_strict_file_and_zip_boundary(self) -> None:
        import io
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task_dir = root / "task"
            task_dir.mkdir()
            ext_dir = root / "ext-batch"
            ext_dir.mkdir()
            lod0 = root / "lod0.ply"
            _write_binary_ply(lod0, 40, sh_bands=0)
            dest = ext_dir / "lod-meta.json"
            encode_streamed_sog([lod0], dest, backend="cpp", sh_iterations=2)
            validate_streamed_sog_directory(dest)

            # Drop an extra unrelated file into the external directory.
            (ext_dir / "secret-extra.txt").write_text("do-not-leak", encoding="utf-8")

            register_output_batch(task_dir, "b1", "streamed", ext_dir)
            # Empty manifest must reject access!
            with self.assertRaises(FileNotFoundError):
                resolve_output_path(task_dir, "external/b1/lod-meta.json", require_registered_file=True)

            manifest = collect_streamed_sog_manifest_files(dest)
            self.assertNotIn("secret-extra.txt", manifest)
            record_batch_files(task_dir, "b1", manifest)

            allowed = registered_batch_files(task_dir, "external/b1/lod-meta.json")
            self.assertEqual(allowed, manifest)
            with self.assertRaises(FileNotFoundError):
                resolve_output_path(task_dir, "external/b1/secret-extra.txt", require_registered_file=True)

            fcount, _ = directory_zip_metadata(ext_dir, allowed)
            self.assertEqual(fcount, len(manifest))
            zip_bytes = b"".join(stream_directory_zip(ext_dir, allowed))
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
                names = set(zf.namelist())
                self.assertIn("lod-meta.json", names)
                self.assertNotIn("secret-extra.txt", names)


if __name__ == "__main__":
    unittest.main()
