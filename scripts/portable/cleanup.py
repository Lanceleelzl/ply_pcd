# SPDX-License-Identifier: GPL-3.0-or-later
"""Interactive cache and runtime data cleanup tool for Gaussian Vision portable."""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path


APP_DIR = Path(__file__).resolve().parent
PORTABLE_ROOT = APP_DIR.parent
RUNTIME_ROOT = PORTABLE_ROOT / "runtime"
STATE_PATH = RUNTIME_ROOT / ".server.json"

PRESERVED_IN_SAFE_MODE = {"history", ".server.json"}


def compute_instance_id(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).lower().encode("utf-8")).hexdigest()[:16]


def is_service_running() -> tuple[bool, int | None]:
    if not STATE_PATH.is_file():
        return False, None
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        port = state.get("port")
        if not isinstance(port, int):
            return False, None
        req = urllib.request.Request(f"http://127.0.0.1:{port}/health", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if resp.status == 200 and data.get("status") == "ok" and data.get("instance_id") == compute_instance_id(PORTABLE_ROOT):
                return True, port
    except (OSError, ValueError, urllib.error.URLError):
        return False, None
    return False, None


def entry_size(path: Path) -> int:
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for child in path.rglob("*"):
        if child.is_file():
            try:
                total += child.stat().st_size
            except OSError:
                pass
    return total


def format_bytes(size: int) -> str:
    units = ("B", "KB", "MB", "GB", "TB")
    value = float(size)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            return f"{value:.2f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{size} B"


def remove_entry(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def main() -> int:
    print("=" * 60)
    print("  高斯视界 (Gaussian Vision) 缓存与数据清理工具")
    print("=" * 60)
    print(f"数据目录：{RUNTIME_ROOT}\n")

    running, port = is_service_running()
    if running:
        print(f"[拦截] 检测到本目录服务正在运行（端口 {port}）。")
        print("请先关闭「高斯视界」服务窗口，再执行清理，避免文件占用或中断任务。")
        return 1

    if not RUNTIME_ROOT.exists():
        print("当前没有需要清理的缓存或运行数据。")
        return 0

    entries = sorted(
        [item for item in RUNTIME_ROOT.iterdir() if item.name != ".server.json"],
        key=lambda p: p.name.lower(),
    )
    if not entries:
        print("当前数据目录为空，无需清理。")
        return 0

    total_size = 0
    safe_clean_size = 0
    print("当前占用明细：")
    for item in entries:
        size = entry_size(item)
        total_size += size
        tag = "（历史记录，安全模式保留）" if item.name in PRESERVED_IN_SAFE_MODE else ""
        if item.name not in PRESERVED_IN_SAFE_MODE:
            safe_clean_size += size
        print(f"  - {item.name:<24} {format_bytes(size):>12} {tag}")

    print(f"\n总计占用：{format_bytes(total_size)}")
    print(f"可安全清理：{format_bytes(safe_clean_size)}\n")
    print("请选择清理方式：")
    print("  [1] 仅清理临时缓存与任务数据（保留 history 历史矩阵记录）")
    print("  [2] 彻底清空全部 runtime 数据（含历史记录，恢复初始状态）")
    print("  [0] 退出，不删除任何文件\n")

    choice = input("请输入选项数字并按 Enter：").strip()
    if choice not in {"1", "2"}:
        print("已取消清理。")
        return 0

    targets = [
        item for item in entries
        if choice == "2" or item.name not in PRESERVED_IN_SAFE_MODE
    ]
    if not targets:
        print("没有符合条件的待清理文件。")
        return 0

    mode_name = "彻底清空全部 runtime 数据" if choice == "2" else "仅清理临时缓存与任务数据"
    confirm = input(f"确认执行「{mode_name}」吗？此操作不可撤销 [y/N]：").strip().lower()
    if confirm not in {"y", "yes"}:
        print("已取消清理。")
        return 0

    freed = 0
    errors: list[str] = []
    for item in targets:
        size = entry_size(item)
        try:
            remove_entry(item)
            freed += size
            print(f"  [已清理] {item.name} ({format_bytes(size)})")
        except OSError as exc:
            errors.append(f"{item.name}: {exc}")

    print(f"\n清理完成，共释放空间：{format_bytes(freed)}")
    if errors:
        print("以下条目未能完全删除（可能仍被其他程序占用）：")
        for err in errors:
            print(f"  - {err}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
