# SPDX-License-Identifier: GPL-3.0-or-later
"""Python wrapper around the native C++ gaussian_sog_worker executable with GPU-first routing."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from service.gaussian_lod import find_lod_worker

_MAX_DIAGNOSTIC_CHARS = 65536
_CUDA_PROBE_TTL_SECONDS = 60.0
_CUDA_PROBE_LOCK = threading.Lock()
_CUDA_PROBE_CACHE: dict[tuple[str, int], tuple[float, bool, str | None]] = {}
_GPU_HW_CACHE: tuple[float, dict[str, Any]] | None = None
_RECOMMENDED_NVIDIA_DRIVER = (572, 61)
_NVIDIA_DRIVER_DOWNLOAD_URL = "https://www.nvidia.cn/drivers/lookup/"

_QUALITY_PRESETS: dict[str, tuple[int, str, int]] = {
    "fast": (0, "ivf", 10),
    "balanced": (-1, "ivf", 10),
    "high": (-1, "exact", 10),
}


@dataclass(frozen=True)
class EffectiveSogConfig:
    quality: str
    sh_bands: int
    sh_search: str
    sh_iterations: int
    ivf_nprobe: int


def resolve_sog_config(
    *,
    quality: str | None = None,
    sh_bands: int | None = None,
    sh_search: str | None = None,
    sh_iterations: int | None = None,
    ivf_nprobe: int | None = None,
) -> EffectiveSogConfig:
    """Resolve effective 3-tier SOG encoding settings.

    Priority: explicit fine-grained options > explicit quality > env GAUSSIAN_SOG_QUALITY > balanced.
    """
    env_quality = os.getenv("GAUSSIAN_SOG_QUALITY", "").strip().lower()
    chosen_quality = (quality or env_quality or "balanced").strip().lower()
    if chosen_quality not in _QUALITY_PRESETS:
        raise ValueError(f"不支持的流式 SOG 质量档位: {chosen_quality}（可选 fast / balanced / high）")

    base_bands, base_search, base_iters = _QUALITY_PRESETS[chosen_quality]

    eff_bands = base_bands if sh_bands is None else int(sh_bands)
    if eff_bands < -1 or eff_bands > 3:
        raise ValueError(f"无效的 sh_bands: {eff_bands}（允许 -1 或 0..3）")

    env_search = os.getenv("GAUSSIAN_SOG_SH_SEARCH", "").strip().lower()
    eff_search = (sh_search or (env_search if quality is None else "") or base_search).strip().lower()
    if eff_search not in {"ivf", "exact"}:
        raise ValueError(f"无效的 sh_search: {eff_search}（允许 ivf 或 exact）")

    eff_iters = base_iters if sh_iterations is None else int(sh_iterations)
    if eff_iters <= 0:
        raise ValueError(f"无效的 sh_iterations: {eff_iters}（必须 >= 1）")

    eff_nprobe = 12 if ivf_nprobe is None else int(ivf_nprobe)
    if eff_nprobe <= 0:
        raise ValueError(f"无效的 ivf_nprobe: {eff_nprobe}（必须 >= 1）")

    return EffectiveSogConfig(
        quality=chosen_quality,
        sh_bands=eff_bands,
        sh_search=eff_search,
        sh_iterations=eff_iters,
        ivf_nprobe=eff_nprobe,
    )


def find_sog_worker() -> Path | None:
    """Locate the native C++ gaussian_sog_worker binary if built/bundled."""
    configured = os.getenv("GAUSSIAN_SOG_WORKER_PATH", "").strip()
    if configured:
        candidate = Path(configured)
        if candidate.is_file():
            return candidate
    repo_root = Path(__file__).resolve().parents[1]
    exe = "gaussian_sog_worker.exe" if os.name == "nt" else "gaussian_sog_worker"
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


def _probe_worker_cuda(worker: Path, *, force_refresh: bool = False) -> tuple[bool, str | None]:
    try:
        stat = worker.stat()
    except OSError:
        return False, None
    key = (str(worker), stat.st_mtime_ns)
    now = time.monotonic()
    with _CUDA_PROBE_LOCK:
        cached = _CUDA_PROBE_CACHE.get(key)
        if not force_refresh and cached is not None and (now - cached[0]) < _CUDA_PROBE_TTL_SECONDS:
            return cached[1], cached[2]

    available = False
    device_info: str | None = None
    try:
        result = subprocess.run(
            [str(worker), "--probe-gpu"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        if result.returncode == 0:
            for line in (result.stdout or "").splitlines():
                stripped = line.strip()
                if stripped.startswith("CUDA_AVAILABLE"):
                    available = True
                    info = stripped[len("CUDA_AVAILABLE"):].strip()
                    device_info = info or None
                    break
    except (OSError, subprocess.TimeoutExpired):
        available = False
        device_info = None

    with _CUDA_PROBE_LOCK:
        _CUDA_PROBE_CACHE[key] = (time.monotonic(), available, device_info)
    return available, device_info


def is_sog_worker_cuda_ready(worker: Path | None = None) -> bool:
    """Return True iff the native C++ worker is built with CUDA and a CUDA GPU is usable."""
    resolved = worker or find_sog_worker()
    if resolved is None or not resolved.is_file():
        return False
    available, _ = _probe_worker_cuda(resolved)
    return available


def normalize_nvidia_driver_version(
    raw_version: str | None,
    *,
    source: str = "nvidia-smi",
) -> tuple[str | None, tuple[int, int] | None]:
    """Normalize NVIDIA driver version from nvidia-smi ('581.83') or Windows WMI ('32.0.15.7261' -> '572.61')."""
    if not raw_version:
        return None, None
    text = raw_version.strip()
    parts = text.split(".")
    if source == "wmi" and len(parts) == 4 and all(p.isdigit() for p in parts):
        # Windows WDDM format A.B.1X.YYYY -> public NVIDIA version is last 5 digits (XYYYY -> XYY.YY).
        tail = f"{parts[2][-1:]}{parts[3].zfill(4)}"
        if len(tail) == 5 and tail.isdigit():
            major = int(tail[:3])
            minor = int(tail[3:])
            if 300 <= major <= 999:
                return f"{major}.{minor:02d}", (major, minor)
        return None, None
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        major = int(parts[0])
        minor = int(parts[1][:2])
        if 300 <= major <= 999:
            return f"{major}.{parts[1]}", (major, minor)
    return None, None


def _detect_gpu_hardware(*, force_refresh: bool = False) -> dict[str, Any]:
    """Detect installed GPU vendor, model name, and NVIDIA driver version."""
    global _GPU_HW_CACHE
    now = time.monotonic()
    with _CUDA_PROBE_LOCK:
        if not force_refresh and _GPU_HW_CACHE is not None and (now - _GPU_HW_CACHE[0]) < _CUDA_PROBE_TTL_SECONDS:
            return dict(_GPU_HW_CACHE[1])

    info: dict[str, Any] = {
        "has_nvidia": False,
        "gpu_name": None,
        "driver_version": None,
        "driver_source": None,
        "all_gpus": [],
    }

    # 1. Try nvidia-smi (present whenever NVIDIA driver is installed, even without CUDA Toolkit).
    try:
        smi = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if smi.returncode == 0 and (smi.stdout or "").strip():
            first_line = smi.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first_line.split(",")]
            if parts and parts[0]:
                info["has_nvidia"] = True
                info["gpu_name"] = parts[0]
                if len(parts) >= 2 and parts[1]:
                    info["driver_version"] = parts[1]
                    info["driver_source"] = "nvidia-smi"
                info["all_gpus"] = [parts[0]]
    except (OSError, subprocess.TimeoutExpired):
        pass

    # 2. Fallback on Windows: query Win32_VideoController including PNPDeviceID (VEN_10DE = NVIDIA).
    if not info["all_gpus"] and os.name == "nt":
        try:
            import json as _json
            ps = subprocess.run(
                [
                    "powershell", "-NoProfile", "-NonInteractive", "-Command",
                    "Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion,PNPDeviceID | ConvertTo-Json -Compress",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=6,
                check=False,
            )
            if ps.returncode == 0 and (ps.stdout or "").strip():
                parsed = _json.loads(ps.stdout.strip())
                items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
                names: list[str] = []
                for item in items:
                    name = str(item.get("Name") or "").strip()
                    pnp = str(item.get("PNPDeviceID") or "").upper()
                    if not name:
                        continue
                    names.append(name)
                    is_nv = ("nvidia" in name.lower()) or ("VEN_10DE" in pnp)
                    if is_nv and not info["has_nvidia"]:
                        info["has_nvidia"] = True
                        info["gpu_name"] = name
                        drv = str(item.get("DriverVersion") or "").strip()
                        if drv:
                            info["driver_version"] = drv
                            info["driver_source"] = "wmi"
                info["all_gpus"] = names
                if not info["gpu_name"] and names:
                    # Treat Microsoft Basic Display Adapter as unknown rather than definitively non-NVIDIA.
                    non_generic = [n for n in names if "basic display" not in n.lower() and "基本显示" not in n]
                    info["gpu_name"] = non_generic[0] if non_generic else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass

    with _CUDA_PROBE_LOCK:
        _GPU_HW_CACHE = (time.monotonic(), dict(info))
    return info


def build_gpu_diagnostic(
    *,
    cuda_available: bool,
    cuda_device: str | None,
    cpp_worker_available: bool,
    hw_info: dict[str, Any],
    js_fallback_available: bool = True,
) -> dict[str, Any]:
    """Build 4-scenario GPU diagnostic and official NVIDIA driver download guidance."""
    gpu_name = hw_info.get("gpu_name") or cuda_device
    raw_driver = hw_info.get("driver_version")
    driver_source = str(hw_info.get("driver_source") or "nvidia-smi")
    norm_driver, parsed_ver = normalize_nvidia_driver_version(raw_driver, source=driver_source)
    display_driver = norm_driver or raw_driver
    has_nvidia = bool(hw_info.get("has_nvidia")) or cuda_available
    rec_str = f"{_RECOMMENDED_NVIDIA_DRIVER[0]}.{_RECOMMENDED_NVIDIA_DRIVER[1]:02d}"
    fallback_note = "（当前暂自动走 splat-transform GPU）" if js_fallback_available else ""

    if cuda_available:
        drv_note = f"（驱动 {display_driver}）" if display_driver else ""
        return {
            "status": "ready",
            "gpu_name": gpu_name,
            "driver_version": display_driver,
            "min_driver_version": rec_str,
            "message": f"已就绪：{cuda_device or gpu_name or 'NVIDIA CUDA GPU'}{drv_note}，可直接运行零 DLL 原生 C++ CUDA 精确聚类。",
            "action_label": None,
            "action_url": None,
        }

    if has_nvidia:
        if not cpp_worker_available:
            return {
                "status": "cuda_runtime_missing",
                "gpu_name": gpu_name,
                "driver_version": display_driver,
                "min_driver_version": rec_str,
                "message": f"检测到 NVIDIA 显卡（{gpu_name or 'NVIDIA GPU'}），但缺少原生 gaussian_sog_worker 程序，请修复或重新安装完整程序包{fallback_note}。",
                "action_label": None,
                "action_url": None,
            }
        if parsed_ver is not None and parsed_ver < _RECOMMENDED_NVIDIA_DRIVER:
            return {
                "status": "driver_too_old",
                "gpu_name": gpu_name,
                "driver_version": display_driver,
                "min_driver_version": rec_str,
                "message": (
                    f"检测到 NVIDIA 显卡（{gpu_name or 'NVIDIA GPU'}），当前驱动版本为 {display_driver}，"
                    f"CUDA 内核探测未通过（推荐升级至 NVIDIA 驱动 {rec_str}+）。无需安装 CUDA Toolkit，直接升级显卡驱动即可开启极速 CUDA 加速{fallback_note}。"
                ),
                "action_label": "前往 NVIDIA 官网下载最新驱动",
                "action_url": _NVIDIA_DRIVER_DOWNLOAD_URL,
            }
        return {
            "status": "cuda_runtime_missing",
            "gpu_name": gpu_name,
            "driver_version": display_driver,
            "min_driver_version": rec_str,
            "message": (
                f"检测到 NVIDIA 显卡（{gpu_name or 'NVIDIA GPU'}）"
                f"{f'（驱动 {display_driver}）' if display_driver else ''}，但 CUDA 内核执行探测未通过（原因未定：可能为驱动不兼容、显卡架构不受支持或当前构建未启用 CUDA）。"
                f"建议确认已安装最新 NVIDIA 显卡驱动（推荐 {rec_str}+，无需安装 CUDA Toolkit）后点击「刷新探测」{fallback_note}。"
            ),
            "action_label": "前往 NVIDIA 官网下载最新驱动",
            "action_url": _NVIDIA_DRIVER_DOWNLOAD_URL,
        }

    if gpu_name:
        non_nv_msg = (
            f"检测到非 NVIDIA 显卡（{gpu_name}），不支持 CUDA，已自动为您选用跨显卡 splat-transform WebGPU 线路。"
            if js_fallback_available
            else f"检测到非 NVIDIA 显卡（{gpu_name}），不支持 CUDA，且未配置 splat-transform WebGPU 转换器。"
        )
        return {
            "status": "non_nvidia",
            "gpu_name": gpu_name,
            "driver_version": display_driver,
            "min_driver_version": rec_str,
            "message": non_nv_msg,
            "action_label": None,
            "action_url": None,
        }

    return {
        "status": "unknown",
        "gpu_name": None,
        "driver_version": None,
        "min_driver_version": rec_str,
        "message": "未能探测到处理服务器显卡信息，已默认选用跨显卡 splat-transform WebGPU 候选线路。",
        "action_label": None,
        "action_url": None,
    }


def probe_sog_capabilities(
    *,
    has_fallback_converter: bool = True,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Probe available Streamed SOG backends and return structured capability metadata."""
    worker = find_sog_worker()
    cpp_worker_available = worker is not None and worker.is_file()
    cuda_available = False
    cuda_device: str | None = None
    if cpp_worker_available and worker is not None:
        cuda_available, cuda_device = _probe_worker_cuda(worker, force_refresh=force_refresh)

    hw_info = _detect_gpu_hardware(force_refresh=force_refresh)
    gpu_diagnostic = build_gpu_diagnostic(
        cuda_available=cuda_available,
        cuda_device=cuda_device,
        cpp_worker_available=cpp_worker_available,
        hw_info=hw_info,
        js_fallback_available=bool(has_fallback_converter),
    )

    lod_worker_available = find_lod_worker() is not None
    js_available = bool(has_fallback_converter)

    if cuda_available:
        recommended_backend = "cpp-cuda"
        recommended_status = "verified"
        recommended_label = (
            f"C++ CUDA GPU · {cuda_device}" if cuda_device else "C++ CUDA GPU"
        )
    elif js_available:
        recommended_backend = "js-gpu"
        recommended_status = "candidate"
        recommended_label = "splat-transform WebGPU（候选 GPU 线路）"
    elif cpp_worker_available:
        recommended_backend = "cpp-cpu"
        recommended_status = "verified"
        recommended_label = "C++ CPU（仅极速 sh0 或显式 CPU 模式）"
    else:
        recommended_backend = "unavailable"
        recommended_status = "unavailable"
        recommended_label = "未检测到可用流式编码器"

    backends = [
        {
            "id": "auto",
            "label": "自动推荐（优先 C++ CUDA，次之 splat-transform GPU）",
            "available": cuda_available or js_available,
            "status": recommended_status,
            "detail": recommended_label,
        },
        {
            "id": "cpp-cuda",
            "label": f"C++ CUDA GPU{f' · {cuda_device}' if cuda_device else ''}",
            "available": cuda_available,
            "status": "verified" if cuda_available else "unavailable",
            "detail": cuda_device if cuda_available else (
                "未检测到可用 CUDA GPU 或原生程序未启用 CUDA" if cpp_worker_available else "未安装 gaussian_sog_worker"
            ),
        },
        {
            "id": "js-gpu",
            "label": "splat-transform WebGPU",
            "available": js_available,
            "status": "candidate" if js_available else "unavailable",
            "detail": "跨显卡候选 GPU 线路（由服务端 Node WebGPU 执行）" if js_available else "未配置 splat-transform",
        },
        {
            "id": "cpp-cpu",
            "label": "C++ CPU（保留选项）",
            "available": cpp_worker_available,
            "status": "verified" if cpp_worker_available else "unavailable",
            "detail": "原生多线程 CPU（纯 sh0 极速；SH3 较慢）" if cpp_worker_available else "未安装 gaussian_sog_worker",
        },
        {
            "id": "js-cpu",
            "label": "splat-transform CPU（保留选项）",
            "available": js_available,
            "status": "candidate" if js_available else "unavailable",
            "detail": "Node.js 纯 CPU 兜底（大场景耗时很长）" if js_available else "未配置 splat-transform",
        },
    ]

    qualities = [
        {"id": "balanced", "label": "标准（保留源 SH 阶数，CUDA 下为精确聚类）"},
        {"id": "fast", "label": "极速（纯 sh0，无高阶反光）"},
        {"id": "high", "label": "精细（保留源 SH 阶数，CPU 下强制精确 KD-tree）"},
    ]

    return {
        "recommended_backend": recommended_backend,
        "recommended_status": recommended_status,
        "recommended_label": recommended_label,
        "cuda_available": cuda_available,
        "cuda_device": cuda_device,
        "cpp_worker_available": cpp_worker_available,
        "lod_worker_available": lod_worker_available,
        "js_fallback_available": js_available,
        "gpu_diagnostic": gpu_diagnostic,
        "backends": backends,
        "qualities": qualities,
    }


def parse_generate_options(
    payload: dict[str, Any] | None,
    *,
    allow_lod_levels: bool = True,
) -> dict[str, Any]:
    """Strictly validate optional generate request body before consuming output grants."""
    if payload is None:
        return {"backend": None, "quality": None, "lod_levels": None, "explicit": False}
    if not isinstance(payload, dict):
        raise ValueError("请求体必须为 JSON 对象")

    backend_raw = payload.get("backend")
    backend: str | None = None
    if backend_raw is not None:
        if not isinstance(backend_raw, str):
            raise ValueError("backend 必须为字符串")
        backend = backend_raw.strip().lower()
        if backend not in {"auto", "cpp-cuda", "cpp-cpu", "js-gpu", "js-cpu", "cpp", "js"}:
            raise ValueError(f"不支持的计算线路：{backend_raw}")

    quality_raw = payload.get("quality")
    quality: str | None = None
    if quality_raw is not None:
        if not isinstance(quality_raw, str):
            raise ValueError("quality 必须为字符串")
        quality = quality_raw.strip().lower()
        if quality not in _QUALITY_PRESETS:
            raise ValueError(f"不支持的质量档位：{quality_raw}（可选 fast / balanced / high）")

    lod_levels_raw = payload.get("lod_levels")
    lod_levels: int | None = None
    if lod_levels_raw is not None:
        if isinstance(lod_levels_raw, bool) or not isinstance(lod_levels_raw, int):
            raise ValueError("lod_levels 必须为 1 到 8 之间的整数")
        if not 1 <= lod_levels_raw <= 8:
            raise ValueError("lod_levels 必须在 1 到 8 之间")
        if allow_lod_levels:
            lod_levels = lod_levels_raw

    explicit = any(
        payload.get(key) is not None
        for key in ("backend", "quality", "lod_levels", "output_grant")
    )
    return {
        "backend": backend,
        "quality": quality,
        "lod_levels": lod_levels,
        "explicit": explicit,
    }


def _drain_stream(stream, sink: list[str], max_chars: int) -> None:
    total = 0
    try:
        for chunk in iter(lambda: stream.read(4096), ""):
            if total < max_chars:
                take = chunk[: max_chars - total]
                sink.append(take)
                total += len(take)
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _terminate_process(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass


def _run_native_worker(
    worker: Path,
    level_paths: Sequence[Path],
    destination: Path,
    config: EffectiveSogConfig,
    *,
    gpu_mode: str = "auto",
    progress_callback: Callable[[str, int], None] | None = None,
    timeout: int = 7200,
    chunk_count_k: int | None = None,
    chunk_extent: float | None = None,
    threads: int | None = None,
) -> None:
    command: list[str] = [str(worker)]
    for index, path in enumerate(level_paths):
        command.extend(["--lod", str(index), str(path)])
    command.extend([
        "--output", str(destination),
        "--gpu", gpu_mode,
        "--quality", config.quality,
        "--sh-bands", str(config.sh_bands),
        "--sh-search", config.sh_search,
        "--sh-iterations", str(config.sh_iterations),
        "--ivf-nprobe", str(config.ivf_nprobe),
    ])
    if chunk_count_k is not None:
        command.extend(["--chunk-count", str(chunk_count_k)])
    if chunk_extent is not None:
        command.extend(["--chunk-extent", str(chunk_extent)])
    if threads is not None and threads > 0:
        command.extend(["--threads", str(threads)])

    proc = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    stderr_chunks: list[str] = []
    stdout_tail: list[str] = []
    stderr_thread = threading.Thread(
        target=_drain_stream,
        args=(proc.stderr, stderr_chunks, _MAX_DIAGNOSTIC_CHARS),
        daemon=True,
    )
    stderr_thread.start()

    timed_out = threading.Event()

    def _on_timeout() -> None:
        timed_out.set()
        _terminate_process(proc)

    timer = threading.Timer(timeout, _on_timeout)
    timer.daemon = True
    timer.start()

    last_emit = 0.0
    last_state: tuple[str, int] | None = None
    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("PROGRESS "):
                parts = line.split(" ", 2)
                if len(parts) == 3:
                    phase = parts[1]
                    try:
                        pct = max(0, min(100, int(parts[2])))
                    except ValueError:
                        pct = None
                    if pct is not None and progress_callback is not None:
                        now = time.monotonic()
                        state = (phase, pct)
                        if state != last_state and (now - last_emit >= 0.25 or pct >= 100 or last_state is None):
                            progress_callback(phase, pct)
                            last_emit = now
                            last_state = state
                continue
            if len(stdout_tail) < 32:
                stdout_tail.append(line)
        proc.stdout.close()
        returncode = proc.wait()
    except BaseException:
        _terminate_process(proc)
        raise
    finally:
        timer.cancel()
        stderr_thread.join(timeout=5)

    if timed_out.is_set():
        raise ValueError(f"gaussian_sog_worker 执行超时（>{timeout}s）")
    if returncode != 0:
        err = "".join(stderr_chunks).strip() or "\n".join(stdout_tail).strip()
        raise ValueError(err or f"gaussian_sog_worker 流式生成失败（exit={returncode}）")


def _run_fallback_converter(
    converter: Sequence[str],
    level_paths: Sequence[Path],
    destination: Path,
    config: EffectiveSogConfig,
    *,
    use_gpu: bool = True,
    timeout: int = 7200,
) -> None:
    command = [*converter]
    if not use_gpu:
        command.extend(["--gpu", "cpu"])
    if config.sh_iterations != 10:
        command.extend(["--sh-iterations", str(config.sh_iterations)])
    for index, path in enumerate(level_paths):
        command.extend([str(path), "--tag-lod", str(index)])
    if config.sh_bands >= 0:
        command.extend(["--filter-harmonics", str(config.sh_bands)])
    command.append(str(destination))
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or result.stdout.strip() or "流式生成失败")


def encode_streamed_sog(
    level_paths: Sequence[Path],
    destination: Path,
    *,
    fallback_converter: Sequence[str] | None = None,
    progress_callback: Callable[[str, int], None] | None = None,
    timeout: int = 7200,
    backend: str | None = None,
    quality: str | None = None,
    sh_bands: int | None = None,
    sh_search: str | None = None,
    sh_iterations: int | None = None,
    ivf_nprobe: int | None = None,
    chunk_count_k: int | None = None,
    chunk_extent: float | None = None,
    threads: int | None = None,
) -> str:
    """Encode multi-LOD PLY files into Streamed SOG (`lod-meta.json`).

    Default routing (`backend="auto"`):
      1. Native C++ `gaussian_sog_worker` with CUDA GPU (`cpp-cuda`) when CUDA is available.
      2. `splat-transform` GPU mode (`js-gpu`) when CUDA is unavailable.
      3. Pure CPU modes (`cpp-cpu`, `js-cpu`) remain available as explicit backend options.

    Note: for `quality="fast"` (sh_bands=0, no shN clustering), C++ CPU is already fast
    and is used if no CUDA GPU is present and no JS fallback is configured.

    Returns the backend used: `"cpp-cuda"`, `"cpp-cpu"`, `"js-gpu"`, or `"js-cpu"`.
    """
    if not level_paths:
        raise ValueError("至少需要一层 LOD PLY 文件才能生成流式 SOG")

    mode = (backend or os.getenv("GAUSSIAN_SOG_BACKEND", "auto")).strip().lower()
    valid_modes = {"auto", "cpp-cuda", "cpp-cpu", "js-gpu", "js-cpu", "cpp", "js"}
    if mode not in valid_modes:
        raise ValueError(f"不支持的 GAUSSIAN_SOG_BACKEND 配置: {mode}")

    config = resolve_sog_config(
        quality=quality,
        sh_bands=sh_bands,
        sh_search=sh_search,
        sh_iterations=sh_iterations,
        ivf_nprobe=ivf_nprobe,
    )

    destination.parent.mkdir(parents=True, exist_ok=True)
    worker = find_sog_worker()

    # Explicit CPU or GPU backend selections.
    if mode == "cpp-cuda":
        if worker is None:
            raise ValueError("未找到原生 gaussian_sog_worker 可执行文件")
        _run_native_worker(
            worker, level_paths, destination, config,
            gpu_mode="cuda", progress_callback=progress_callback,
            timeout=timeout, chunk_count_k=chunk_count_k,
            chunk_extent=chunk_extent, threads=threads,
        )
        return "cpp-cuda"

    if mode == "cpp-cpu":
        if worker is None:
            raise ValueError("未找到原生 gaussian_sog_worker 可执行文件")
        _run_native_worker(
            worker, level_paths, destination, config,
            gpu_mode="cpu", progress_callback=progress_callback,
            timeout=timeout, chunk_count_k=chunk_count_k,
            chunk_extent=chunk_extent, threads=threads,
        )
        return "cpp-cpu"

    if mode == "cpp":
        if worker is None:
            raise ValueError("未找到原生 gaussian_sog_worker 可执行文件")
        cuda_ready = is_sog_worker_cuda_ready(worker)
        _run_native_worker(
            worker, level_paths, destination, config,
            gpu_mode="cuda" if cuda_ready else "cpu",
            progress_callback=progress_callback,
            timeout=timeout, chunk_count_k=chunk_count_k,
            chunk_extent=chunk_extent, threads=threads,
        )
        return "cpp-cuda" if cuda_ready else "cpp-cpu"

    if mode in {"js", "js-gpu"}:
        if not fallback_converter:
            raise ValueError("未配置 splat-transform 转换器")
        _run_fallback_converter(fallback_converter, level_paths, destination, config, use_gpu=True, timeout=timeout)
        return "js-gpu"

    if mode == "js-cpu":
        if not fallback_converter:
            raise ValueError("未配置 splat-transform 转换器")
        _run_fallback_converter(fallback_converter, level_paths, destination, config, use_gpu=False, timeout=timeout)
        return "js-cpu"

    # mode == "auto": Priority 1 -> C++ CUDA GPU; Priority 2 -> splat-transform GPU.
    if worker is not None and is_sog_worker_cuda_ready(worker):
        _run_native_worker(
            worker, level_paths, destination, config,
            gpu_mode="cuda", progress_callback=progress_callback,
            timeout=timeout, chunk_count_k=chunk_count_k,
            chunk_extent=chunk_extent, threads=threads,
        )
        return "cpp-cuda"

    if fallback_converter:
        _run_fallback_converter(fallback_converter, level_paths, destination, config, use_gpu=True, timeout=timeout)
        return "js-gpu"

    # If neither CUDA nor fallback_converter is available, allow explicit sh_bands=0 (fast) on C++ CPU.
    if worker is not None and config.sh_bands == 0:
        _run_native_worker(
            worker, level_paths, destination, config,
            gpu_mode="cpu", progress_callback=progress_callback,
            timeout=timeout, chunk_count_k=chunk_count_k,
            chunk_extent=chunk_extent, threads=threads,
        )
        return "cpp-cpu"

    raise ValueError("当前机器未检测到可用 CUDA GPU，且未配置 splat-transform GPU 转换器（如需强制使用 CPU，请设置 GAUSSIAN_SOG_BACKEND=cpp-cpu）")
