# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import io
import hashlib
import json
import queue
import threading
import zipfile
from collections.abc import Iterator
from pathlib import Path


MANIFEST_NAME = "cache-manifest.json"


class _QueueWriter(io.RawIOBase):
    def __init__(self, chunks: queue.Queue[bytes | BaseException | None], stopped: threading.Event) -> None:
        self.chunks = chunks
        self.stopped = stopped
        self.offset = 0

    def writable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def tell(self) -> int:
        return self.offset

    def write(self, data: bytes | bytearray) -> int:
        value = bytes(data)
        while value:
            if self.stopped.is_set():
                raise BrokenPipeError("ZIP download was cancelled")
            try:
                self.chunks.put(value, timeout=0.1)
                break
            except queue.Full:
                continue
        self.offset += len(value)
        return len(value)


def _collect_zip_files(root: Path, allowed_relative_paths: list[str] | None = None) -> list[Path]:
    resolved_root = root.resolve()
    if allowed_relative_paths is not None:
        files: list[Path] = []
        seen: set[Path] = set()
        for rel in sorted(set(allowed_relative_paths)):
            norm = rel.replace("\\", "/")
            if not norm or norm == MANIFEST_NAME or Path(norm).is_absolute() or ".." in Path(norm).parts:
                raise ValueError(f"非法的归档相对路径：{rel}")
            cursor = resolved_root
            for part in Path(norm).parts:
                cursor = cursor / part
                if cursor.is_symlink():
                    raise ValueError(f"不允许归档符号链接或目录联接：{rel}")
            resolved = cursor.resolve()
            try:
                rel_after = resolved.relative_to(resolved_root).as_posix()
            except ValueError as error:
                raise ValueError(f"归档路径超出目录范围：{rel}") from error
            if rel_after != norm:
                raise ValueError(f"归档路径解析结果与登记路径不一致：{rel}")
            if not resolved.is_file():
                raise FileNotFoundError(f"归档文件缺失：{rel}")
            if resolved not in seen:
                files.append(resolved)
                seen.add(resolved)
        return files
    result: list[Path] = []
    for path in sorted(resolved_root.rglob("*")):
        if path.name == MANIFEST_NAME or path.is_symlink() or not path.is_file():
            continue
        try:
            path.resolve().relative_to(resolved_root)
        except ValueError:
            continue
        result.append(path.resolve())
    return result


def directory_zip_metadata(root: Path, allowed_relative_paths: list[str] | None = None) -> tuple[int, int]:
    files = _collect_zip_files(root, allowed_relative_paths)
    return len(files), sum(path.stat().st_size for path in files)


def stream_directory_zip(root: Path, allowed_relative_paths: list[str] | None = None) -> Iterator[bytes]:
    root = root.resolve()
    files = _collect_zip_files(root, allowed_relative_paths)
    chunks: queue.Queue[bytes | BaseException | None] = queue.Queue(maxsize=8)
    stopped = threading.Event()

    def publish(value: bytes | BaseException | None) -> None:
        while not stopped.is_set():
            try:
                chunks.put(value, timeout=0.1)
                return
            except queue.Full:
                continue

    def produce() -> None:
        try:
            writer = _QueueWriter(chunks, stopped)
            manifest_files: list[dict[str, str | int]] = []
            with zipfile.ZipFile(writer, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
                for path in files:
                    digest = hashlib.sha256()
                    size = 0
                    with path.open("rb") as source, archive.open(
                        path.relative_to(root).as_posix(), "w", force_zip64=True,
                    ) as destination:
                        while block := source.read(1024 * 1024):
                            digest.update(block)
                            size += len(block)
                            destination.write(block)
                    manifest_files.append({
                        "path": path.relative_to(root).as_posix(),
                        "bytes": size,
                        "sha256": digest.hexdigest(),
                    })
                archive.writestr(MANIFEST_NAME, json.dumps({
                    "schema_version": 1,
                    "hash_algorithm": "sha256",
                    "files": manifest_files,
                }, ensure_ascii=False, separators=(",", ":")))
        except BrokenPipeError:
            pass
        except BaseException as error:
            publish(error)
        finally:
            publish(None)

    producer = threading.Thread(target=produce, name="streamed-sog-zip", daemon=True)
    producer.start()
    try:
        while True:
            item = chunks.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            yield item
    finally:
        stopped.set()
