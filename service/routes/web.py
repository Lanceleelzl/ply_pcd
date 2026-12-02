# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response


StatusReader = Callable[[Path], dict[str, Any]]
SessionDirectory = Callable[[str], Path]
UiConfigReader = Callable[[], dict[str, Any]]


def create_web_router(
    static_root: Path,
    session_directory: SessionDirectory,
    read_status: StatusReader,
    enabled_modules: frozenset[str] | None = None,
    instance_id: str = "",
    read_ui_config: UiConfigReader | None = None,
) -> APIRouter:
    router = APIRouter()
    active_modules = enabled_modules if enabled_modules is not None else frozenset(
        {"viewer", "gim", "registration", "streaming", "merge", "editor"}
    )

    def web_index() -> Response:
        built_index = static_root / "index.html"
        if built_index.is_file():
            return FileResponse(built_index)
        return HTMLResponse((static_root.parent / "index.html").read_text(encoding="utf-8"))

    @router.get("/health")
    async def health() -> dict[str, Any]:
        payload: dict[str, Any] = {"status": "ok"}
        if instance_id:
            payload["instance_id"] = instance_id
        return payload

    @router.get("/api/ui-config")
    async def ui_config() -> dict[str, Any]:
        if read_ui_config is not None:
            return read_ui_config()
        from service.config import load_ui_config
        return load_ui_config()

    @router.get("/")
    async def index() -> Response:
        return web_index()

    if "viewer" in active_modules:
        @router.get("/viewer")
        async def viewer_home() -> Response:
            return web_index()

    if "gim" in active_modules:
        @router.get("/gim")
        async def gim_home() -> Response:
            return web_index()

    if "registration" in active_modules:
        @router.get("/registration")
        async def registration_home() -> Response:
            return web_index()

        @router.get("/registration/{session_id}")
        async def model_registration_page(session_id: str) -> Response:
            status = read_status(session_directory(session_id))
            if status.get("api_version") != "v2":
                raise HTTPException(status_code=404, detail="V2 registration session not found")
            return web_index()

    if "streaming" in active_modules:
        @router.get("/streaming")
        async def streaming_home() -> Response:
            return web_index()

        @router.get("/streaming/{task_id}")
        async def streaming_task_page(task_id: str) -> Response:
            return web_index()

    if "merge" in active_modules:
        @router.get("/merge")
        async def merge_home() -> Response:
            return web_index()

        @router.get("/merge/{task_id}")
        async def merge_task_page(task_id: str) -> Response:
            return web_index()

    if "editor" in active_modules:
        @router.get("/editor")
        async def editor_home() -> Response:
            return web_index()

        @router.get("/editor/{task_id}")
        async def editor_task_page(task_id: str) -> Response:
            return web_index()

    return router
