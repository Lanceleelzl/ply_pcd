# SPDX-License-Identifier: GPL-3.0-or-later
"""External output batch registry, safe path resolution, and desktop folder picker."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import Request


EXTERNAL_PREFIX = "external/"
_BATCH_REGISTRY_FILE = "output-batches.json"
_GRANT_TTL_SECONDS = 300.0


def is_local_desktop_request(request: Request) -> bool:
    """Return True only when running on Windows desktop and accessed via loopback."""
    if os.name != "nt":
        return False
    if os.getenv("REGISTRATION_DISABLE_LOCAL_PICKER", "").strip().lower() in {"1", "true", "yes"}:
        return False
    local = {"127.0.0.1", "::1", "localhost"}
    origin = request.headers.get("origin")
    if not request.client or request.client.host not in local:
        return False
    if request.url.hostname not in local:
        return False
    if origin and urlsplit(origin).hostname not in local:
        return False
    return True


def _registry_path(task_dir: Path) -> Path:
    return task_dir / _BATCH_REGISTRY_FILE


def read_output_batches(task_dir: Path) -> dict[str, dict[str, Any]]:
    path = _registry_path(task_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        batches = data.get("batches", {}) if isinstance(data, dict) else {}
        return batches if isinstance(batches, dict) else {}
    except (OSError, ValueError):
        return {}


def write_output_batches(task_dir: Path, batches: dict[str, dict[str, Any]]) -> None:
    path = _registry_path(task_dir)
    tmp = task_dir / f"{_BATCH_REGISTRY_FILE}.{uuid.uuid4().hex}.tmp"
    tmp.write_text(json.dumps({"schema_version": 1, "batches": batches}, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def register_output_batch(task_dir: Path, batch_id: str, kind: str, root: Path) -> dict[str, Any]:
    batches = read_output_batches(task_dir)
    entry = {
        "batch_id": batch_id,
        "kind": kind,
        "root": str(root.resolve()),
        "created_at_unix": time.time(),
        "files": [],
    }
    batches[batch_id] = entry
    write_output_batches(task_dir, batches)
    return entry


def record_batch_files(task_dir: Path, batch_id: str, rel_files: list[str]) -> None:
    batches = read_output_batches(task_dir)
    entry = batches.get(batch_id)
    if not entry:
        return
    existing = list(entry.get("files", []))
    seen = set(existing)
    for item in rel_files:
        norm = item.replace("\\", "/").lstrip("/")
        if norm and norm not in seen:
            existing.append(norm)
            seen.add(norm)
    entry["files"] = existing
    batches[batch_id] = entry
    write_output_batches(task_dir, batches)


def is_external_logical_path(logical_path: str | None) -> bool:
    return isinstance(logical_path, str) and logical_path.startswith(EXTERNAL_PREFIX)


def split_external_logical_path(logical_path: str) -> tuple[str, str]:
    """Split 'external/<batch_id>' or 'external/<batch_id>/<rel>' into (batch_id, rel)."""
    rest = logical_path[len(EXTERNAL_PREFIX):].replace("\\", "/")
    parts = rest.split("/", 1)
    batch_id = parts[0]
    rel = parts[1] if len(parts) > 1 else ""
    if not batch_id or ".." in batch_id or "/" in batch_id:
        raise ValueError("无效的外部批次标识")
    return batch_id, rel


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def resolve_output_path(
    task_dir: Path,
    logical_path: str,
    *,
    require_registered_file: bool = False,
) -> Path:
    """Resolve either an internal runtime relative path or an external batch logical path."""
    norm = logical_path.replace("\\", "/")
    if is_external_logical_path(norm):
        batch_id, rel = split_external_logical_path(norm)
        batches = read_output_batches(task_dir)
        entry = batches.get(batch_id)
        if not entry or not entry.get("root"):
            raise FileNotFoundError(f"外部输出批次未注册：{batch_id}")
        root = Path(entry["root"])
        if not rel:
            return root
        if ".." in Path(rel).parts or Path(rel).is_absolute():
            raise ValueError("外部批次相对路径越界")
        if root.is_symlink():
            raise ValueError("外部授权批次根目录不允许为符号链接")
        resolved_root = root.resolve()
        cursor = resolved_root
        for part in Path(rel).parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise ValueError("不允许访问外部批次中的符号链接或目录联接")
        candidate = cursor.resolve()
        if not _is_within(candidate, resolved_root) or candidate.relative_to(resolved_root).as_posix() != rel:
            raise ValueError("解析后的路径与外部批次登记路径不一致")
        if require_registered_file:
            registered = set(entry.get("files", []))
            if not registered or rel not in registered:
                raise FileNotFoundError("请求的文件不在该批次登记清单内")
        return candidate
    if Path(norm).is_absolute() or ".." in Path(norm).parts:
        raise ValueError("任务相对路径越界")
    candidate = (task_dir / norm).resolve()
    if not _is_within(candidate, task_dir):
        raise ValueError("解析后的路径超出任务目录")
    return candidate


def external_batch_info(task_dir: Path, logical_path: str | None) -> dict[str, Any] | None:
    if not is_external_logical_path(logical_path):
        return None
    assert logical_path is not None
    try:
        batch_id, rel = split_external_logical_path(logical_path)
    except ValueError:
        return None
    batches = read_output_batches(task_dir)
    entry = batches.get(batch_id)
    if not entry or not entry.get("root"):
        return {"batch_id": batch_id, "root": None, "available": False}
    root = Path(entry["root"])
    if rel:
        target = root / rel
        available = root.is_dir() and target.is_file()
    else:
        available = root.is_dir()
    return {"batch_id": batch_id, "root": str(root), "available": available}


def registered_batch_files(task_dir: Path, logical_path: str) -> list[str]:
    """Return the non-empty registered file list for an external batch."""
    if not is_external_logical_path(logical_path):
        raise ValueError("仅外部输出批次包含登记清单")
    batch_id, _ = split_external_logical_path(logical_path)
    batches = read_output_batches(task_dir)
    entry = batches.get(batch_id)
    if not entry or not entry.get("root"):
        raise FileNotFoundError(f"外部输出批次未注册：{batch_id}")
    files = [str(item).replace("\\", "/") for item in entry.get("files", []) if isinstance(item, str) and item]
    if not files:
        raise FileNotFoundError(f"外部输出批次缺少有效文件清单：{batch_id}")
    return files


def collect_streamed_sog_manifest_files(entrypoint: Path) -> list[str]:
    """Collect the exact relative file list referenced by a validated Streamed SOG lod-meta.json."""
    root = entrypoint.parent.resolve()
    metadata = json.loads(entrypoint.read_text(encoding="utf-8"))
    files: list[str] = [entrypoint.relative_to(root).as_posix()]
    seen: set[str] = set(files)

    def add_path(target: Path) -> None:
        if target.is_symlink():
            raise ValueError(f"不允许流式成果包含符号链接：{target.name}")
        resolved = target.resolve()
        if not _is_within(resolved, root) or not resolved.is_file():
            raise ValueError(f"流式成果缺少或越界引用文件：{target.name}")
        rel = resolved.relative_to(root).as_posix()
        if rel not in seen:
            files.append(rel)
            seen.add(rel)

    for filename in metadata.get("filenames", []):
        chunk_meta_path = root / Path(*filename.replace("\\", "/").split("/"))
        add_path(chunk_meta_path)
        chunk = json.loads(chunk_meta_path.read_text(encoding="utf-8"))
        for section in ("means", "scales", "quats", "sh0", "shN"):
            value = chunk.get(section)
            if isinstance(value, dict) and isinstance(value.get("files"), list):
                for ref in value["files"]:
                    add_path(chunk_meta_path.parent / Path(*ref.replace("\\", "/").split("/")))

    coord_manifest = root / "coordinate-manifest.json"
    if coord_manifest.is_file() and not coord_manifest.is_symlink():
        add_path(coord_manifest)

    return files


def create_exclusive_batch_dir(parent_dir: Path, kind: str, task_id: str) -> tuple[str, Path]:
    """Create an exclusive timestamped subdirectory inside `parent_dir`, never overwriting existing folders."""
    if not parent_dir.is_dir():
        raise ValueError(f"所选输出目录不存在：{parent_dir}")
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    prefix = "merge" if kind == "merge" else "streamed"
    short_id = task_id.split("-")[0][:8]
    for _ in range(16):
        suffix = secrets.token_hex(2)
        batch_id = f"{prefix}-{short_id}-{stamp}-{suffix}"
        candidate = parent_dir / batch_id
        try:
            candidate.mkdir(parents=False, exist_ok=False)
            return batch_id, candidate
        except FileExistsError:
            continue
    raise OSError("无法在目标目录创建唯一输出子目录")


def check_directory_writable(directory: Path) -> None:
    if not directory.is_dir():
        raise ValueError("所选目录不存在或不可访问")
    probe = directory / f".geosv-write-test-{uuid.uuid4().hex}.tmp"
    try:
        probe.write_bytes(b"ok")
    except OSError as error:
        raise ValueError(f"所选目录不可写：{error}") from error
    finally:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass


@dataclass(frozen=True)
class OutputGrant:
    token: str
    task_id: str
    operation: str
    directory: Path
    expires_at: float


class OutputDirectoryGrants:
    """One-time server-issued grants binding a native-picked directory to (task_id, operation)."""

    def __init__(self) -> None:
        self._grants: dict[str, OutputGrant] = {}
        self.picker_lock = asyncio.Lock()

    def _prune(self) -> None:
        now = time.monotonic()
        expired = [k for k, v in self._grants.items() if v.expires_at <= now]
        for k in expired:
            self._grants.pop(k, None)

    def issue(self, task_id: str, operation: str, directory: Path) -> OutputGrant:
        self._prune()
        token = secrets.token_urlsafe(24)
        grant = OutputGrant(
            token=token,
            task_id=task_id,
            operation=operation,
            directory=directory.resolve(),
            expires_at=time.monotonic() + _GRANT_TTL_SECONDS,
        )
        self._grants[token] = grant
        return grant

    def consume(self, token: str, task_id: str, operation: str) -> Path:
        self._prune()
        grant = self._grants.pop(token, None)
        if grant is None:
            raise ValueError("输出目录凭据无效或已过期，请重新选择保存目录")
        if grant.task_id != task_id or grant.operation != operation:
            raise ValueError("输出目录凭据与当前任务或操作不匹配")
        check_directory_writable(grant.directory)
        return grant.directory


def list_local_directories(raw_path: str | None = None) -> dict[str, Any]:
    """List Windows drive roots or subdirectories of a local path with free space info."""
    import shutil
    import string

    drives: list[dict[str, Any]] = []
    if os.name == "nt":
        for letter in string.ascii_uppercase:
            root = Path(f"{letter}:\\")
            if root.exists():
                try:
                    usage = shutil.disk_usage(root)
                    free_gb = round(usage.free / (1024 ** 3), 1)
                    total_gb = round(usage.total / (1024 ** 3), 1)
                except OSError:
                    free_gb = None
                    total_gb = None
                drives.append({"name": f"{letter}:", "path": str(root), "free_gb": free_gb, "total_gb": total_gb})
    else:
        root = Path("/")
        usage = shutil.disk_usage(root)
        drives.append({
            "name": "/",
            "path": "/",
            "free_gb": round(usage.free / (1024 ** 3), 1),
            "total_gb": round(usage.total / (1024 ** 3), 1),
        })

    trimmed = (raw_path or "").strip()
    if not trimmed:
        return {"path": "", "parent": None, "free_gb": None, "drives": drives, "entries": []}

    current = Path(trimmed).resolve()
    if not current.is_dir():
        raise ValueError(f"目录不存在：{trimmed}")
    parent = str(current.parent) if current.parent != current else ""
    try:
        free_gb = round(shutil.disk_usage(current).free / (1024 ** 3), 1)
    except OSError:
        free_gb = None

    entries: list[dict[str, str]] = []
    try:
        for child in sorted(current.iterdir(), key=lambda p: p.name.casefold()):
            try:
                if child.name.startswith(".") or child.name in {"$RECYCLE.BIN", "System Volume Information"}:
                    continue
                if child.is_dir():
                    entries.append({"name": child.name, "path": str(child)})
            except OSError:
                continue
    except OSError as error:
        raise ValueError(f"无法读取目录内容：{error}") from error

    return {
        "path": str(current),
        "parent": parent,
        "free_gb": free_gb,
        "drives": drives,
        "entries": entries,
    }


def create_local_subdirectory(parent_raw: str, name: str) -> Path:
    clean_name = name.strip()
    if not clean_name or clean_name in {".", ".."} or any(ch in clean_name for ch in '\\/:*?"<>|'):
        raise ValueError("文件夹名称无效")
    parent = Path(parent_raw).resolve()
    if not parent.is_dir():
        raise ValueError("父目录不存在")
    target = (parent / clean_name).resolve()
    if not _is_within(target, parent):
        raise ValueError("文件夹路径越界")
    target.mkdir(parents=False, exist_ok=True)
    return target
