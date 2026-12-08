# SPDX-License-Identifier: GPL-3.0-or-later
"""Python wrapper around the native C++ gaussian_lod_worker executable."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def find_lod_worker() -> Path | None:
    """Locate the native C++ gaussian_lod_worker binary if built/bundled."""
    configured = os.getenv("GAUSSIAN_LOD_WORKER_PATH", "").strip()
    if configured:
        candidate = Path(configured)
        if candidate.is_file():
            return candidate
    repo_root = Path(__file__).resolve().parents[1]
    exe = "gaussian_lod_worker.exe" if os.name == "nt" else "gaussian_lod_worker"
    candidates = [
        repo_root / "runtime-bin" / ("win32-x64" if os.name == "nt" else sys.platform) / exe,
        repo_root / "build" / "windows-release" / "Release" / exe,
        repo_root / "build" / "windows-debug" / "Debug" / exe,
        repo_root / "build" / exe,
        Path("/usr/local/bin") / exe,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def generate_lods_cpp(
    source: Path,
    output_dir: Path,
    *,
    levels: int = 4,
    scale_boost: float = 0.25,
    threads: int | None = None,
    timeout: int = 3600,
    run=subprocess.run,
) -> tuple[list[Path] | None, str | None]:
    """Run gaussian_lod_worker to Morton-sort and emit `levels` LOD PLY files.

    Returns (paths, None) on success or (None, error_message) on failure.
    """
    worker = find_lod_worker()
    if worker is None:
        return None, "gaussian_lod_worker binary not found"
    output_dir.mkdir(parents=True, exist_ok=True)
    cmd = [str(worker), str(source), str(output_dir), str(levels), str(scale_boost)]
    if threads is not None and threads > 0:
        cmd.append(str(threads))
    result = run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        return None, err or f"gaussian_lod_worker exited with code {result.returncode}"
    paths = [output_dir / f"lod-{lvl}.ply" for lvl in range(levels)]
    for path in paths:
        if not path.is_file() or path.stat().st_size == 0:
            return None, f"gaussian_lod_worker did not produce {path.name}"
    return paths, None
