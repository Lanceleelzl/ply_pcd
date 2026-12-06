"""Routes for browsing controlled read-only host disk source roots."""

from __future__ import annotations

import os
from pathlib import Path
import string
from fastapi import APIRouter, HTTPException, Query

from service.auth import current_principal
from service.source_registry import SourceAccessError, SourceRegistry, save_source_roots_to_config


def create_source_router(registry: SourceRegistry, config_dir: Path | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/v2/sources", tags=["sources"])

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

    return router
