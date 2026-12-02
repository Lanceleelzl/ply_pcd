# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from service.object_storage import ObjectStorageSettings


RUNTIME_ROOT = Path(os.getenv("REGISTRATION_RUNTIME_ROOT", "/data/runtime")).resolve()
WORKER_PATH = os.getenv("REGISTRATION_WORKER_PATH", "/usr/local/bin/registration_worker")
NODE_PATH = os.getenv("REGISTRATION_NODE_PATH", "node")
SPLAT_TRANSFORM_PATH = os.getenv(
    "REGISTRATION_SPLAT_TRANSFORM_PATH",
    str(Path(__file__).resolve().parents[1] / "node_modules" / "@playcanvas" / "splat-transform" / "bin" / "cli.mjs"),
)
WORKER_TIMEOUT_SECONDS = int(os.getenv("REGISTRATION_WORKER_TIMEOUT_SECONDS", "1800"))
MAX_CONCURRENT_JOBS = int(os.getenv("REGISTRATION_MAX_CONCURRENT_JOBS", "1"))
RESULT_RETENTION_HOURS = int(os.getenv("REGISTRATION_RESULT_RETENTION_HOURS", "168"))
CLEANUP_INTERVAL_SECONDS = int(os.getenv("REGISTRATION_CLEANUP_INTERVAL_SECONDS", "3600"))
SOURCE_RETENTION_HOURS = int(os.getenv("REGISTRATION_SOURCE_RETENTION_HOURS", "24"))
UPLOAD_CHUNK_BYTES = 1024 * 1024
SERVICE_VERSION = "1.0.0"
OBJECT_STORAGE_SETTINGS = ObjectStorageSettings(
    backend=os.getenv("REGISTRATION_OBJECT_STORAGE_BACKEND", "local"),
    bucket=os.getenv("REGISTRATION_S3_BUCKET", ""),
    prefix=os.getenv("REGISTRATION_S3_PREFIX", "registration"),
    endpoint_url=os.getenv("REGISTRATION_S3_ENDPOINT_URL") or None,
    region=os.getenv("REGISTRATION_S3_REGION") or None,
    addressing_style=os.getenv("REGISTRATION_S3_ADDRESSING_STYLE", "auto"),
)
AUTH_ENABLED = os.getenv("REGISTRATION_AUTH_ENABLED", "false").lower() in {"1", "true", "yes"}
API_KEY_HASHES = os.getenv("REGISTRATION_API_KEY_HASHES", "")

ALL_MODULES: tuple[str, ...] = ("viewer", "gim", "registration", "streaming", "merge", "editor")


def parse_enabled_modules(raw: str | None) -> frozenset[str]:
    trimmed = (raw or "").strip()
    if not trimmed or trimmed.lower() == "all":
        return frozenset(ALL_MODULES)
    valid = set(ALL_MODULES)
    parsed = [item.strip().lower() for item in trimmed.split(",") if item.strip().lower() in valid]
    return frozenset(parsed) if parsed else frozenset(ALL_MODULES)


ENABLED_MODULES: frozenset[str] = parse_enabled_modules(os.getenv("REGISTRATION_ENABLED_MODULES"))
INSTANCE_ID: str = os.getenv("REGISTRATION_INSTANCE_ID", "").strip()
COPC_PDAL_PATH: str = os.getenv("REGISTRATION_COPC_PDAL_PATH", "").strip()

DEFAULT_WATERMARK_TEXT = "ZKMP·GEOSV"


def resolve_config_dir() -> Path:
    configured = os.getenv("REGISTRATION_CONFIG_PATH", "").strip()
    if configured:
        path = Path(configured)
        return path.parent if path.suffix.lower() == ".json" else path
    return Path(__file__).resolve().parents[1] / "config"


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_ui_config(config_dir: Path | None = None) -> dict[str, Any]:
    directory = config_dir if config_dir is not None else resolve_config_dir()
    local_cfg = _read_json_dict(directory / "local.json")
    versions_cfg = _read_json_dict(directory / "versions.json")

    raw_watermark = local_cfg.get("watermark")
    wm = raw_watermark if isinstance(raw_watermark, dict) else {}

    env_enabled = os.getenv("REGISTRATION_WATERMARK_ENABLED")
    if env_enabled is not None and env_enabled.strip() != "":
        enabled = env_enabled.strip().lower() in {"1", "true", "yes", "on"}
    else:
        enabled = bool(wm.get("enabled", True))

    env_text = os.getenv("REGISTRATION_WATERMARK_TEXT")
    if env_text is not None:
        text = env_text.strip()
    else:
        raw_text = wm.get("text", DEFAULT_WATERMARK_TEXT)
        text = str(raw_text).strip() if raw_text is not None else ""

    show_version = bool(wm.get("show_version", True))

    raw_app_version = versions_cfg.get("app_version")
    app_version = str(raw_app_version).strip() if isinstance(raw_app_version, str) and raw_app_version.strip() else SERVICE_VERSION

    module_versions: dict[str, str] = {}
    raw_modules = versions_cfg.get("modules")
    if isinstance(raw_modules, dict):
        for module_id, info in raw_modules.items():
            if isinstance(info, dict):
                ver = info.get("version")
                if isinstance(ver, str) and ver.strip():
                    module_versions[str(module_id)] = ver.strip()

    return {
        "watermark": {
            "enabled": enabled and bool(text),
            "text": text,
            "show_version": show_version,
            "version": app_version,
            "module_versions": module_versions,
        }
    }
