# SPDX-License-Identifier: GPL-3.0-or-later
"""Portable single-instance launcher for Gaussian Vision."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any


APP_DIR = Path(__file__).resolve().parent
PORTABLE_ROOT = APP_DIR.parent
RUNTIME_ROOT = PORTABLE_ROOT / "runtime"
CONFIG_PATH = PORTABLE_ROOT / "config" / "local.json"
MANIFEST_PATH = APP_DIR / "portable-manifest.json"
STATE_PATH = RUNTIME_ROOT / ".server.json"


def compute_instance_id(root: Path) -> str:
    normalized = str(root.resolve()).lower().encode("utf-8")
    return hashlib.sha256(normalized).hexdigest()[:16]


def read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.is_file():
        return dict(default)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else dict(default)
    except (OSError, ValueError):
        return dict(default)


def probe_health(port: int, timeout: float = 1.0) -> dict[str, Any] | None:
    url = f"http://127.0.0.1:{port}/health"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                return None
            data = json.loads(response.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def open_browser(url: str) -> None:
    try:
        if os.name == "nt":
            os.startfile(url)  # type: ignore[attr-defined]
            return
    except OSError:
        pass
    try:
        webbrowser.open(url)
    except Exception:
        print(f"[提示] 无法自动打开浏览器，请手动访问：{url}")


def is_port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def choose_port(preferred: int) -> int:
    for candidate in range(preferred, min(preferred + 31, 65536)):
        if is_port_free(candidate):
            return candidate
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def check_existing_instance(instance_id: str) -> int | None:
    state = read_json(STATE_PATH, {})
    port = state.get("port")
    if not isinstance(port, int) or port < 1 or port > 65535:
        return None
    health = probe_health(port, timeout=1.0)
    if health and health.get("status") == "ok" and health.get("instance_id") == instance_id:
        return port
    return None


def write_state(port: int, pid: int, instance_id: str) -> None:
    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    payload = {
        "port": port,
        "pid": pid,
        "instance_id": instance_id,
        "url": f"http://127.0.0.1:{port}/",
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    STATE_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def clear_state(instance_id: str) -> None:
    try:
        state = read_json(STATE_PATH, {})
        if state.get("instance_id") == instance_id and STATE_PATH.is_file():
            STATE_PATH.unlink()
    except OSError:
        pass


def terminate_process_tree(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/pid", str(proc.pid), "/t", "/f"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,
        )
    else:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def build_service_env(config: dict[str, Any], manifest: dict[str, Any], instance_id: str) -> dict[str, str]:
    env = os.environ.copy()
    modules = manifest.get("modules")
    if isinstance(modules, list) and modules:
        env["REGISTRATION_ENABLED_MODULES"] = ",".join(str(m) for m in modules)
    else:
        env["REGISTRATION_ENABLED_MODULES"] = "all"

    env["REGISTRATION_RUNTIME_ROOT"] = str(RUNTIME_ROOT)
    env["REGISTRATION_CONFIG_PATH"] = str(CONFIG_PATH)
    env["REGISTRATION_INSTANCE_ID"] = instance_id
    env["REGISTRATION_MAX_CONCURRENT_JOBS"] = str(config.get("max_concurrent_jobs", 1))
    env["REGISTRATION_WORKER_TIMEOUT_SECONDS"] = str(config.get("worker_timeout_seconds", 1800))
    env["REGISTRATION_RESULT_RETENTION_HOURS"] = str(config.get("result_retention_hours", 168))
    env["REGISTRATION_CLEANUP_INTERVAL_SECONDS"] = str(config.get("cleanup_interval_seconds", 3600))
    env["REGISTRATION_SOURCE_RETENTION_HOURS"] = str(config.get("source_retention_hours", 24))
    env["PYTHONUTF8"] = "1"

    worker = APP_DIR / "bin" / "registration_worker.exe"
    if worker.is_file():
        env["REGISTRATION_WORKER_PATH"] = str(worker)

    node_exe = APP_DIR / "node" / "node.exe"
    if node_exe.is_file():
        env["REGISTRATION_NODE_PATH"] = str(node_exe)

    splat_cli = APP_DIR / "node" / "node_modules" / "@playcanvas" / "splat-transform" / "bin" / "cli.mjs"
    if splat_cli.is_file():
        env["REGISTRATION_SPLAT_TRANSFORM_PATH"] = str(splat_cli)

    pdal_exe = APP_DIR / "copc" / "Library" / "bin" / "pdal.exe"
    if pdal_exe.is_file():
        env["REGISTRATION_COPC_PDAL_PATH"] = str(pdal_exe)

    existing_py_path = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(APP_DIR) if not existing_py_path else f"{APP_DIR}{os.pathsep}{existing_py_path}"
    return env


def start_reopen_listener(url: str, stop_event: threading.Event) -> None:
    def _listen() -> None:
        while not stop_event.is_set():
            try:
                line = sys.stdin.readline()
            except (OSError, ValueError):
                return
            if not line:
                return
            if stop_event.is_set():
                return
            print(f"[高斯视界] 正在重新打开浏览器：{url}", flush=True)
            open_browser(url)

    thread = threading.Thread(target=_listen, daemon=True)
    thread.start()


def main() -> int:
    parser = argparse.ArgumentParser(description="Gaussian Vision portable launcher")
    parser.add_argument("--no-browser", action="store_true", help="Do not open browser automatically")
    parser.add_argument("--port", type=int, default=0, help="Override preferred port")
    args = parser.parse_args()

    instance_id = compute_instance_id(PORTABLE_ROOT)
    running_port = check_existing_instance(instance_id)
    if running_port is not None:
        url = f"http://127.0.0.1:{running_port}/"
        print(f"[高斯视界] 检测到本目录服务已在运行：{url}", flush=True)
        if not args.no_browser:
            print("[高斯视界] 正在重新打开浏览器...", flush=True)
            open_browser(url)
        return 0

    config = read_json(CONFIG_PATH, {"port": 8865, "source_retention_hours": 24})
    manifest = read_json(MANIFEST_PATH, {"modules": ["viewer", "gim", "registration", "streaming", "merge", "editor"]})
    preferred_port = args.port if args.port > 0 else int(config.get("port", 8865))
    actual_port = choose_port(preferred_port)

    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    env = build_service_env(config, manifest, instance_id)
    logging_cfg = APP_DIR / "service" / "logging.json"

    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "service.app:app",
        "--app-dir",
        str(APP_DIR),
        "--host",
        "127.0.0.1",
        "--port",
        str(actual_port),
    ]
    if logging_cfg.is_file():
        cmd.extend(["--log-config", str(logging_cfg)])

    version = str(manifest.get("version") or "1.0.0")
    print("=" * 60, flush=True)
    print(f"  高斯视界 (Gaussian Vision) v{version} 绿色单机版", flush=True)
    print("=" * 60, flush=True)
    if actual_port != preferred_port:
        print(f"[提示] 首选端口 {preferred_port} 已被其他程序占用，已自动切换至端口 {actual_port}", flush=True)
    print(f"[启动] 正在启动本地服务 (http://127.0.0.1:{actual_port}/) ...", flush=True)

    proc = subprocess.Popen(cmd, cwd=str(PORTABLE_ROOT), env=env)
    stop_event = threading.Event()

    def _handle_stop(_signum: int, _frame: Any) -> None:
        stop_event.set()
        terminate_process_tree(proc)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_stop)
        except (ValueError, OSError):
            pass

    url = f"http://127.0.0.1:{actual_port}/"
    ready = False
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            print(f"[错误] 本地服务启动失败，退出码：{proc.returncode}", flush=True)
            return proc.returncode or 1
        health = probe_health(actual_port, timeout=0.8)
        if health and health.get("status") == "ok":
            ready = True
            break
        time.sleep(0.25)

    if not ready:
        print(f"[错误] 本地服务在 30 秒内未就绪，请检查上方日志。", flush=True)
        terminate_process_tree(proc)
        return 1

    write_state(actual_port, proc.pid, instance_id)
    module_versions = manifest.get("module_versions")
    if isinstance(module_versions, dict) and module_versions:
        modules_text = ", ".join(
            f"{mod}@v{meta.get('version', version)}" if isinstance(meta, dict) else f"{mod}@v{meta}"
            for mod, meta in module_versions.items()
        )
    else:
        modules_text = ", ".join(manifest.get("modules", [])) or "all"
    print("", flush=True)
    print(f"  访问地址：{url}", flush=True)
    print(f"  启用模块：{modules_text}", flush=True)
    print(f"  数据目录：{RUNTIME_ROOT}", flush=True)
    print("", flush=True)
    print("  提示：关闭浏览器不会停止服务。", flush=True)
    print("  如需再次打开页面：按 Enter 键，或重新双击「启动高斯视界.bat」。", flush=True)
    print("  关闭本窗口或按 Ctrl+C 将停止本地服务。", flush=True)
    print("=" * 60, flush=True)

    if not args.no_browser:
        open_browser(url)
        if sys.stdin and sys.stdin.isatty():
            start_reopen_listener(url, stop_event)

    try:
        return proc.wait()
    except KeyboardInterrupt:
        stop_event.set()
        terminate_process_tree(proc)
        return 0
    finally:
        stop_event.set()
        clear_state(instance_id)


if __name__ == "__main__":
    raise SystemExit(main())
