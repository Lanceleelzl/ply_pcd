"""Controlled read-only host disk source registry for local and LAN Windows deployments.

Milestone M3: allow authorized users to browse and reference large models directly on
configured host disk roots without copying multi-GB files into `runtime/*/input/`.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
from typing import Any
from urllib.parse import unquote, urlparse

from service.gaussian_merge import read_layout, sh_degree_from_fields
from service.ply_coordinates import read_ply_coordinates


class SourceAccessError(ValueError):
    """Raised when a requested source root or relative path violates access constraints."""


ALLOWED_MEDIA_MIME: dict[str, tuple[str, str]] = {
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".png": ("image", "image/png"),
    ".webp": ("image", "image/webp"),
    ".gif": ("image", "image/gif"),
    ".bmp": ("image", "image/bmp"),
    ".mp4": ("video", "video/mp4"),
    ".webm": ("video", "video/webm"),
    ".mov": ("video", "video/quicktime"),
    ".m4v": ("video", "video/mp4"),
    ".ogg": ("video", "video/ogg"),
}


def clean_local_path_input(raw_path: str) -> str:
    cleaned = raw_path.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'"}:
        cleaned = cleaned[1:-1].strip()
    if cleaned.lower().startswith("file://"):
        parsed = urlparse(cleaned)
        decoded = unquote(parsed.path or "")
        if os.name == "nt" and len(decoded) >= 3 and decoded[0] == "/" and decoded[2] == ":":
            decoded = decoded[1:]
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            cleaned = f"//{parsed.netloc}{decoded}"
        else:
            cleaned = decoded
    return cleaned


@dataclass(frozen=True)
class SourceRoot:
    root_id: str
    label: str
    path: Path


def _sanitize_root_id(raw: str) -> str:
    cleaned = "".join(ch for ch in raw.strip().lower() if ch.isalnum() or ch in {"-", "_"})
    if not cleaned:
        raise ValueError(f"无效的数据根目录 ID：{raw!r}")
    return cleaned


def load_source_roots_from_env_and_config(config_dir: Path | None = None) -> list[SourceRoot]:
    """Load configured read-only source roots from env (`REGISTRATION_SOURCE_ROOTS`) and `config/local.json`."""
    roots: dict[str, SourceRoot] = {}

    # 1. config/local.json: { "source_roots": [{ "id": "projects", "label": "工程盘", "path": "E:/Projects" }] }
    if config_dir is not None:
        cfg_file = config_dir / "local.json"
        if cfg_file.is_file():
            try:
                data = json.loads(cfg_file.read_text(encoding="utf-8"))
                raw_list = data.get("source_roots") if isinstance(data, dict) else None
                if isinstance(raw_list, list):
                    for item in raw_list:
                        if not isinstance(item, dict):
                            continue
                        raw_path = str(item.get("path") or "").strip()
                        if not raw_path:
                            continue
                        rid = _sanitize_root_id(str(item.get("id") or Path(raw_path).name or "root"))
                        label = str(item.get("label") or rid).strip() or rid
                        roots[rid] = SourceRoot(rid, label, Path(raw_path))
            except (OSError, ValueError):
                pass

    # 2. Environment variable overrides / appends:
    #    JSON array OR semicolon-separated `id=path` (e.g. `projects=E:\Projects;nas=D:\Models`)
    env_raw = os.getenv("REGISTRATION_SOURCE_ROOTS", "").strip()
    if env_raw:
        if env_raw.startswith("["):
            try:
                parsed = json.loads(env_raw)
                if isinstance(parsed, list):
                    for item in parsed:
                        if not isinstance(item, dict) or not item.get("path"):
                            continue
                        rid = _sanitize_root_id(str(item.get("id") or Path(str(item["path"])).name or "root"))
                        label = str(item.get("label") or rid).strip() or rid
                        roots[rid] = SourceRoot(rid, label, Path(str(item["path"])))
            except ValueError:
                pass
        else:
            for chunk in env_raw.split(";"):
                chunk = chunk.strip()
                if not chunk:
                    continue
                if "=" in chunk:
                    raw_id, raw_path = chunk.split("=", 1)
                    rid = _sanitize_root_id(raw_id)
                    p = Path(raw_path.strip())
                    roots[rid] = SourceRoot(rid, raw_id.strip() or rid, p)
                else:
                    p = Path(chunk)
                    rid = _sanitize_root_id(p.name or "root")
                    roots[rid] = SourceRoot(rid, p.name or rid, p)

    return list(roots.values())


def save_source_roots_to_config(
    config_dir: Path,
    raw_roots: list[dict[str, Any]],
) -> list[SourceRoot]:
    """Validate and persist `source_roots` into `config/local.json`, preserving other keys."""
    if not isinstance(raw_roots, list):
        raise ValueError("source_roots 必须为数组")
    normalized: list[dict[str, str]] = []
    used_ids: set[str] = set()
    for idx, item in enumerate(raw_roots):
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx + 1} 条数据目录格式无效")
        raw_path = str(item.get("path") or "").strip()
        if not raw_path:
            raise ValueError(f"第 {idx + 1} 条数据目录缺少路径")
        path = Path(raw_path)
        if not path.is_absolute():
            raise ValueError(f"数据目录必须使用绝对路径：{raw_path}")
        try:
            if not path.exists() or not path.is_dir():
                raise ValueError(f"目录不存在或不可访问：{raw_path}")
        except OSError as error:
            raise ValueError(f"无法访问目录 {raw_path}：{error}") from error
        raw_id = str(item.get("id") or "").strip()
        base_id = raw_id or (path.name or f"root_{idx + 1}")
        try:
            rid = _sanitize_root_id(base_id)
        except ValueError:
            rid = f"root_{idx + 1}"
        candidate = rid
        suffix = 2
        while candidate in used_ids:
            candidate = f"{rid}_{suffix}"
            suffix += 1
        used_ids.add(candidate)
        label = str(item.get("label") or path.name or candidate).strip() or candidate
        normalized.append({"id": candidate, "label": label, "path": str(path)})

    config_dir.mkdir(parents=True, exist_ok=True)
    cfg_file = config_dir / "local.json"
    existing: dict[str, Any] = {}
    if cfg_file.is_file():
        try:
            loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = {}
    existing["source_roots"] = normalized
    tmp_file = config_dir / f".local.{os.getpid()}.tmp"
    tmp_file.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_file.replace(cfg_file)
    return load_source_roots_from_env_and_config(config_dir)


def link_or_copy_source_file(src: Path, dst: Path) -> tuple[int, str]:
    """Attach a controlled host file into a task input dir via hardlink (0 extra bytes on same drive) or copy fallback."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copyfile(src, dst)
    digest = hashlib.sha256()
    size = 0
    with dst.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def normalize_relative_path(raw: str) -> str:
    cleaned = raw.replace("\\", "/").strip()
    if not cleaned or cleaned == ".":
        return ""
    if cleaned.startswith("/") or ":" in cleaned:
        raise SourceAccessError("不允许使用绝对路径或盘符路径")
    parts = [part for part in PurePosixPath(cleaned).parts if part not in {"", "."}]
    if any(part == ".." for part in parts):
        raise SourceAccessError("路径不能包含上级目录跳转（..）")
    return "/".join(parts)


class SourceRegistry:
    """Manages read-only host source roots with strict symlink/junction containment checks."""

    def __init__(self, roots: list[SourceRoot] | None = None) -> None:
        self._roots: dict[str, SourceRoot] = {r.root_id: r for r in (roots or [])}

    @property
    def enabled(self) -> bool:
        return bool(self._roots)

    def replace_roots(self, roots: list[SourceRoot]) -> None:
        self._roots = {r.root_id: r for r in roots}

    def list_roots_with_paths(self) -> list[dict[str, Any]]:
        result = []
        for root in self._roots.values():
            available = False
            try:
                available = root.path.exists() and root.path.is_dir()
            except OSError:
                available = False
            result.append({
                "id": root.root_id,
                "label": root.label,
                "path": str(root.path),
                "available": available,
            })
        return result

    def list_roots(self) -> list[dict[str, Any]]:
        result = []
        for root in self._roots.values():
            available = False
            try:
                available = root.path.exists() and root.path.is_dir()
            except OSError:
                available = False
            result.append({
                "id": root.root_id,
                "label": root.label,
                "available": available,
            })
        return result

    def _get_root(self, root_id: str) -> SourceRoot:
        root = self._roots.get(root_id)
        if root is None:
            raise SourceAccessError(f"未授权或不存在的数据根目录：{root_id}")
        if not root.path.is_dir():
            raise SourceAccessError(f"数据根目录当前不可访问：{root.label}")
        return root

    def _resolve_within_root(self, root: SourceRoot, relative_path: str) -> tuple[str, Path]:
        norm = normalize_relative_path(relative_path)
        root_resolved = root.path.resolve()
        candidate = root.path / norm if norm else root.path

        # Check every intermediate component so symlinks/junctions cannot escape the root
        cur = root.path
        for part in ([p for p in norm.split("/") if p] if norm else []):
            cur = cur / part
            if cur.is_symlink():
                try:
                    target = cur.resolve()
                except OSError as error:
                    raise SourceAccessError("无法解析链接目标路径") from error
                if not target.is_relative_to(root_resolved):
                    raise SourceAccessError("拒绝访问越出授权根目录的符号链接或目录联接")

        try:
            final_resolved = candidate.resolve()
        except OSError as error:
            raise SourceAccessError(f"路径不可访问：{error}") from error
        if not final_resolved.is_relative_to(root_resolved):
            raise SourceAccessError("拒绝访问授权根目录之外的路径")
        return norm, final_resolved

    def browse(self, root_id: str, relative_path: str = "", extensions: set[str] | None = None) -> dict[str, Any]:
        root = self._get_root(root_id)
        norm, target_dir = self._resolve_within_root(root, relative_path)
        if not target_dir.is_dir():
            raise SourceAccessError("目标路径不是目录")
        allowed_ext = {e.lower() for e in extensions} if extensions else None
        dirs: list[dict[str, Any]] = []
        files: list[dict[str, Any]] = []
        try:
            children = sorted(target_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError as error:
            raise SourceAccessError(f"读取目录失败：{error}") from error
        root_resolved = root.path.resolve()
        for child in children:
            try:
                resolved = child.resolve()
                if not resolved.is_relative_to(root_resolved):
                    continue
                stat = resolved.stat()
            except OSError:
                continue
            child_rel = f"{norm}/{child.name}" if norm else child.name
            if resolved.is_dir():
                dirs.append({
                    "kind": "directory",
                    "name": child.name,
                    "relative_path": child_rel,
                    "mtime_unix": stat.st_mtime,
                })
            elif resolved.is_file():
                if allowed_ext and child.suffix.lower() not in allowed_ext:
                    continue
                files.append({
                    "kind": "file",
                    "name": child.name,
                    "relative_path": child_rel,
                    "bytes": stat.st_size,
                    "mtime_unix": stat.st_mtime,
                })
        parent_path = "/".join(norm.split("/")[:-1]) if norm else None
        return {
            "root_id": root.root_id,
            "root_label": root.label,
            "path": norm,
            "parent_path": parent_path,
            "entries": [*dirs, *files],
        }

    def resolve_file(self, root_id: str, relative_path: str) -> tuple[str, Path]:
        root = self._get_root(root_id)
        norm, path = self._resolve_within_root(root, relative_path)
        if not norm or not path.is_file():
            raise SourceAccessError(f"源文件不存在或不是常规文件：{relative_path}")
        return norm, path

    def resolve_media_file(self, root_id: str, relative_path: str) -> tuple[str, Path, str, str]:
        norm, path = self.resolve_file(root_id, relative_path)
        media_info = ALLOWED_MEDIA_MIME.get(path.suffix.lower())
        if media_info is None:
            raise SourceAccessError(f"不支持的媒体文件类型：{path.suffix or path.name}")
        kind, mime_type = media_info
        return norm, path, kind, mime_type

    def normalize_host_media_path(self, raw_path: str) -> dict[str, Any]:
        cleaned = clean_local_path_input(raw_path)
        if not cleaned:
            raise SourceAccessError("请提供有效的本机文件路径")
        candidate = Path(cleaned)
        if not candidate.is_absolute():
            raise SourceAccessError("本机文件路径必须为绝对路径")
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as error:
            raise SourceAccessError(f"文件不存在或不可访问：{cleaned}") from error
        if not resolved.is_file():
            raise SourceAccessError(f"目标路径不是常规文件：{cleaned}")
        if resolved.suffix.lower() not in ALLOWED_MEDIA_MIME:
            raise SourceAccessError(f"不支持的媒体文件类型：{resolved.suffix or resolved.name}")
        if not self._roots:
            raise SourceAccessError("尚未配置主机受控数据根目录，请先在数据目录配置中添加该文件所在目录")

        for root in self._roots.values():
            try:
                if not root.path.is_dir():
                    continue
                root_resolved = root.path.resolve()
                if not resolved.is_relative_to(root_resolved):
                    continue
                rel = resolved.relative_to(root_resolved).as_posix()
                norm, verified_path, kind, mime_type = self.resolve_media_file(root.root_id, rel)
                return {
                    "root_id": root.root_id,
                    "relative_path": norm,
                    "name": verified_path.name,
                    "kind": kind,
                    "mime_type": mime_type,
                    "bytes": verified_path.stat().st_size,
                }
            except (OSError, SourceAccessError):
                continue

        raise SourceAccessError("该本机路径不在已授权的数据根目录内，请先在主机数据目录中添加其上级目录")

    def build_source_ref(self, root_id: str, relative_path: str) -> tuple[dict[str, Any], Path]:
        norm, path = self.resolve_file(root_id, relative_path)
        stat = path.stat()
        return {
            "root_id": root_id,
            "relative_path": norm,
            "expected_bytes": stat.st_size,
            "expected_mtime_ns": stat.st_mtime_ns,
        }, path

    def resolve_source_ref(self, ref: dict[str, Any], *, verify_unchanged: bool = False) -> Path:
        root_id = str(ref.get("root_id") or "")
        relative_path = str(ref.get("relative_path") or "")
        _, path = self.resolve_file(root_id, relative_path)
        if verify_unchanged:
            stat = path.stat()
            exp_bytes = ref.get("expected_bytes")
            exp_mtime = ref.get("expected_mtime_ns")
            if (exp_bytes is not None and stat.st_size != exp_bytes) or (
                exp_mtime is not None and stat.st_mtime_ns != exp_mtime
            ):
                raise SourceAccessError(f"外部源文件已变化：{relative_path}，请重新核对并关联")
        return path

    def probe_ply_header(self, root_id: str, relative_path: str) -> dict[str, Any]:
        norm, path = self.resolve_file(root_id, relative_path)
        if path.suffix.lower() != ".ply":
            raise SourceAccessError("仅支持读取 .ply 文件头")
        layout = read_layout(path)
        coords = read_ply_coordinates(path)
        return {
            "root_id": root_id,
            "relative_path": norm,
            "name": path.name,
            "bytes": path.stat().st_size,
            "count": layout.count,
            "sh_degree": sh_degree_from_fields(layout.fields),
            "epsg": coords.get("epsg", ""),
            "offset": coords.get("offset", [None, None, None]),
            "source": coords.get("source", ""),
        }
