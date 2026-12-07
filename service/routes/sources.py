"""Routes for browsing controlled read-only host disk source roots."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import string
import time
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from service.auth import current_principal
from service.source_registry import SourceAccessError, SourceRegistry, save_source_roots_to_config

_MEDIA_TICKET_TTL_SECONDS = 1800


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(token: str) -> bytes:
    padding = "=" * (-len(token) % 4)
    return base64.urlsafe_b64decode((token + padding).encode("ascii"))


def _sign_media_ticket(secret_key: bytes, root_id: str, relative_path: str, expires_at: int) -> str:
    payload = json.dumps(
        {"r": root_id, "p": relative_path, "e": expires_at},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    encoded = _b64url_encode(payload)
    sig = hmac.new(secret_key, encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_b64url_encode(sig)}"


def _verify_media_ticket(secret_key: bytes, ticket: str) -> tuple[str, str]:
    parts = ticket.split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise HTTPException(status_code=401, detail="媒体访问凭证无效")
    encoded, provided_sig = parts
    expected_sig = _b64url_encode(
        hmac.new(secret_key, encoded.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise HTTPException(status_code=401, detail="媒体访问凭证签名无效")
    try:
        payload = json.loads(_b64url_decode(encoded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(status_code=401, detail="媒体访问凭证格式损坏") from error
    if not isinstance(payload, dict):
        raise HTTPException(status_code=401, detail="媒体访问凭证格式无效")
    exp = payload.get("e")
    root_id = payload.get("r")
    relative_path = payload.get("p")
    if (
        not isinstance(exp, int)
        or not isinstance(root_id, str)
        or not isinstance(relative_path, str)
        or not root_id
        or not relative_path
    ):
        raise HTTPException(status_code=401, detail="媒体访问凭证字段缺失")
    if time.time() > exp:
        raise HTTPException(status_code=401, detail="媒体访问凭证已过期，请刷新播放")
    return root_id, relative_path


def _load_or_create_media_ticket_secret(runtime_root: Path | None) -> bytes:
    if runtime_root is None:
        return secrets.token_bytes(32)
    secret_path = runtime_root / ".media-ticket-secret"
    try:
        if secret_path.is_file():
            raw = secret_path.read_text(encoding="ascii").strip()
            decoded = bytes.fromhex(raw)
            if len(decoded) == 32:
                return decoded
    except (OSError, ValueError):
        pass
    secret = secrets.token_bytes(32)
    try:
        runtime_root.mkdir(parents=True, exist_ok=True)
        secret_path.write_text(secret.hex(), encoding="ascii")
    except OSError:
        pass
    return secret


def create_source_router(
    registry: SourceRegistry,
    config_dir: Path | None = None,
    runtime_root: Path | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v2/sources", tags=["sources"])
    media_ticket_secret = _load_or_create_media_ticket_secret(runtime_root)

    @router.get("/roots")
    def list_roots() -> dict:
        return {
            "enabled": registry.enabled,
            "roots": registry.list_roots(),
        }

    @router.get("/roots/config")
    def get_roots_config() -> dict:
        if not current_principal().is_admin:
            raise HTTPException(status_code=403, detail="仅管理员可查看或修改主机数据目录配置")
        return {
            "enabled": registry.enabled,
            "editable": config_dir is not None,
            "roots": registry.list_roots_with_paths(),
        }

    @router.put("/roots")
    def update_roots(payload: dict) -> dict:
        if not current_principal().is_admin:
            raise HTTPException(status_code=403, detail="仅管理员可修改主机数据目录配置")
        if config_dir is None:
            raise HTTPException(status_code=501, detail="当前服务未启用配置文件写入")
        raw_roots = payload.get("roots")
        if not isinstance(raw_roots, list):
            raise HTTPException(status_code=422, detail="请提供有效的 roots 列表")
        try:
            updated = save_source_roots_to_config(config_dir, raw_roots)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        registry.replace_roots(updated)
        return {
            "enabled": registry.enabled,
            "roots": registry.list_roots_with_paths(),
        }

    @router.get("/roots/browse-host")
    def browse_host_directories(path: str = Query("")) -> dict:
        if not current_principal().is_admin:
            raise HTTPException(status_code=403, detail="仅管理员可浏览主机目录")
        if config_dir is None:
            raise HTTPException(status_code=501, detail="当前服务未启用本机目录配置")

        raw = path.strip()
        if not raw:
            if os.name == "nt":
                drives = []
                for letter in string.ascii_uppercase:
                    drive_path = f"{letter}:\\"
                    try:
                        if os.path.isdir(drive_path):
                            drives.append({"name": f"{letter} 盘 ({drive_path})", "path": drive_path, "label": f"{letter}盘"})
                    except OSError:
                        continue
                return {"path": "", "parent_path": None, "entries": drives}
            raw = "/"

        target = Path(raw)
        if not target.is_absolute():
            raise HTTPException(status_code=422, detail="目录路径必须为绝对路径")
        try:
            if not target.exists() or not target.is_dir():
                raise HTTPException(status_code=404, detail=f"目录不存在或不可访问：{raw}")
            children = sorted(target.iterdir(), key=lambda p: p.name.lower())
        except HTTPException:
            raise
        except OSError as error:
            raise HTTPException(status_code=403, detail=f"无法读取目录：{error}") from error

        entries = []
        for child in children:
            try:
                if child.is_dir():
                    entries.append({
                        "name": child.name,
                        "path": str(child),
                        "label": child.name,
                    })
            except OSError:
                continue

        parent = target.parent
        if os.name == "nt" and parent == target:
            parent_path: str | None = ""
        elif parent == target:
            parent_path = None
        else:
            parent_path = str(parent)
        return {
            "path": str(target),
            "label": target.name or str(target).rstrip("\\/:") or "数据目录",
            "parent_path": parent_path,
            "entries": entries,
        }

    @router.get("/browse")
    def browse(
        root_id: str = Query(...),
        path: str = Query(""),
        ext: str | None = Query(None),
    ) -> dict:
        extensions = {item.strip() for item in ext.split(",") if item.strip()} if ext else None
        try:
            return registry.browse(root_id, path, extensions=extensions)
        except SourceAccessError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error

    @router.get("/ply-header")
    def ply_header(root_id: str = Query(...), path: str = Query(...)) -> dict:
        try:
            return registry.probe_ply_header(root_id, path)
        except SourceAccessError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.post("/media-ticket")
    def issue_media_ticket(payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise HTTPException(status_code=422, detail="请求体格式无效")
        raw_local_path = payload.get("local_path")
        try:
            if isinstance(raw_local_path, str) and raw_local_path.strip():
                info = registry.normalize_host_media_path(raw_local_path)
            else:
                root_id = str(payload.get("root_id") or "").strip()
                relative_path = str(payload.get("relative_path") or "").strip()
                if not root_id or not relative_path:
                    raise HTTPException(status_code=422, detail="请提供 root_id 与 relative_path，或提供 local_path")
                norm, path, kind, mime_type = registry.resolve_media_file(root_id, relative_path)
                info = {
                    "root_id": root_id,
                    "relative_path": norm,
                    "name": path.name,
                    "kind": kind,
                    "mime_type": mime_type,
                    "bytes": path.stat().st_size,
                }
        except SourceAccessError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        expires_at = int(time.time()) + _MEDIA_TICKET_TTL_SECONDS
        ticket = _sign_media_ticket(media_ticket_secret, info["root_id"], info["relative_path"], expires_at)
        return {
            **info,
            "ticket": ticket,
            "url": f"/api/v2/sources/media/{ticket}",
            "expires_at": expires_at,
        }

    @router.get("/media/{ticket}")
    def stream_media(ticket: str) -> FileResponse:
        root_id, relative_path = _verify_media_ticket(media_ticket_secret, ticket)
        try:
            _, path, _, mime_type = registry.resolve_media_file(root_id, relative_path)
        except SourceAccessError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        return FileResponse(
            path,
            media_type=mime_type,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=300",
            },
        )

    return router
