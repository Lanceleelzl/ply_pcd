# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from service.background_tasks import BackgroundTasks
from service.auth import ApiKeyAuthenticator, ApiKeyAuthMiddleware
from service.history import history_view, release_source_data, session_task_record, write_history
from service.cleanup import cleanup_completed_jobs, run_cleanup_loop
from service.config import (
    CLEANUP_INTERVAL_SECONDS,
    API_KEY_HASHES,
    AUTH_ENABLED,
    ENABLED_MODULES,
    INSTANCE_ID,
    MAX_CONCURRENT_JOBS,
    NODE_PATH,
    OBJECT_STORAGE_SETTINGS,
    RESULT_RETENTION_HOURS,
    RUNTIME_ROOT,
    SERVICE_VERSION,
    SOURCE_RETENTION_HOURS,
    SPLAT_TRANSFORM_PATH,
    WORKER_PATH,
    WORKER_TIMEOUT_SECONDS,
    load_ui_config,
    resolve_config_dir,
)
from service.source_registry import SourceRegistry, load_source_roots_from_env_and_config
from service.routes.sources import create_source_router
from service.schemas import (
    TransformParameters,
)
from service.routes.gim import router as gim_router
from service.routes.history import create_history_router
from service.routes.jobs import create_job_router
from service.routes.copc import create_copc_router
from service.routes.registrations import create_registration_router
from service.routes.coarse_registrations import create_coarse_registration_router
from service.routes.sessions import create_session_router
from service.routes.streaming import StreamingTasks, create_streaming_resource_router, create_streaming_router
from service.gaussian_sog import probe_sog_capabilities
from service.routes.gaussian_merge import MergeTasks, create_merge_router, create_merge_resource_router
from service.routes.gaussian_editor import EditorTasks, create_editor_router, create_editor_resource_router
from service.routes.web import create_web_router
from service.routes.uploads import create_upload_router
from service.routes.gaussian_resources import create_gaussian_resource_router
from service.preview_tasks import run_preview_task
from service.dataset_preparation import prepare_gaussian_cache, prepare_session_datasets
from service.registration_tasks import run_registration_task
from service.coarse_tasks import run_coarse_registration_task
from service.registration_queue import recover_registration_queue, write_task_descriptor
from service.object_storage import create_object_storage
from service.object_lifecycle import (
    archive_job_result, archive_session_sources, delete_session_objects, restore_job_result,
    restore_session_sources, source_available_locally_or_remotely,
)
from service.session_state import (
    model_compute_path, normalize_task_links, reconcile_gaussian_caches, source_available,
    sync_coarse_session_job, sync_session_job,
)
from service.storage import (
    history_directory as _storage_history_directory,
    history_path as _storage_history_path,
    job_directory as _storage_job_directory,
    read_status as _storage_read_status,
    session_directory as _storage_session_directory,
    status_path as _storage_status_path,
    workspace_id as _storage_workspace_id,
    write_status as _storage_write_status,
)
from service.transform_math import (
    business_transforms as _business_transforms,
    inverse_affine as _inverse_affine,
    matmul as _matmul,
    transform_matrix as _transform_matrix,
)
from service.validation import (
    validate_transform as _validate_transform,
)

app = FastAPI(title="Gaussian PLY / Reference Cloud Registration Service", version=SERVICE_VERSION)
if "gim" in ENABLED_MODULES:
    app.include_router(gim_router)
if "viewer" in ENABLED_MODULES:
    app.include_router(create_copc_router())
app.add_middleware(ApiKeyAuthMiddleware, authenticator=ApiKeyAuthenticator(AUTH_ENABLED, API_KEY_HASHES))
STATIC_ROOT = Path(__file__).parent / "static"
app.mount("/assets", StaticFiles(directory=STATIC_ROOT / "assets", check_dir=False), name="web-assets")
_job_semaphore = asyncio.Semaphore(MAX_CONCURRENT_JOBS)
_gaussian_cache_semaphore = asyncio.Semaphore(1)
_manual_submission_lock = asyncio.Lock()
_background_tasks = BackgroundTasks()
_preview_tasks: dict[str, asyncio.Task[None]] = {}
_running_processes: dict[str, asyncio.subprocess.Process] = {}
_object_storage = create_object_storage(OBJECT_STORAGE_SETTINGS)
_config_dir = resolve_config_dir()
_source_registry = SourceRegistry(load_source_roots_from_env_and_config(_config_dir))
app.include_router(create_source_router(_source_registry, config_dir=_config_dir, runtime_root=RUNTIME_ROOT))
_streaming_tasks = StreamingTasks(RUNTIME_ROOT, [NODE_PATH, SPLAT_TRANSFORM_PATH], WORKER_PATH, SOURCE_RETENTION_HOURS, source_registry=_source_registry)
_merge_tasks = MergeTasks(RUNTIME_ROOT, [NODE_PATH, SPLAT_TRANSFORM_PATH], source_registry=_source_registry)
_editor_tasks = EditorTasks(RUNTIME_ROOT, [NODE_PATH, SPLAT_TRANSFORM_PATH], WORKER_PATH, SOURCE_RETENTION_HOURS, source_registry=_source_registry)


def _start_model_preview(session_id: str, command: list[str]) -> asyncio.Task[None]:
    current = _preview_tasks.get(session_id)
    if current is not None and not current.done():
        return current
    task = _background_tasks.start(_run_model_preview_with_caches(session_id, command))
    _preview_tasks[session_id] = task
    task.add_done_callback(lambda completed, key=session_id: _preview_tasks.pop(key, None))
    return task


def _job_directory(job_id: str) -> Path:
    return _storage_job_directory(RUNTIME_ROOT, job_id)


def _manual_session_directory(session_id: str) -> Path:
    return _storage_session_directory(RUNTIME_ROOT, session_id)


def _workspace_id(value: str) -> str:
    return _storage_workspace_id(value)


def _history_directory(workspace_id: str) -> Path:
    return _storage_history_directory(RUNTIME_ROOT, workspace_id)


def _status_path(job_directory: Path) -> Path:
    return _storage_status_path(job_directory)


def _write_status(job_directory: Path, status: dict[str, Any]) -> None:
    _storage_write_status(job_directory, status)


def _read_status(job_directory: Path) -> dict[str, Any]:
    return normalize_task_links(_storage_read_status(job_directory))


def _v2_source_available(session_directory: Path, status: dict[str, Any]) -> bool:
    return source_available_locally_or_remotely(session_directory, status)


def _restore_sources(session_directory: Path, status: dict[str, Any]) -> bool:
    return restore_session_sources(_object_storage, session_directory, status)


def _history_path(workspace_id: str, session_id: str) -> Path:
    return _storage_history_path(RUNTIME_ROOT, workspace_id, session_id)


app.include_router(create_web_router(
    STATIC_ROOT,
    _manual_session_directory,
    _read_status,
    enabled_modules=ENABLED_MODULES,
    instance_id=INSTANCE_ID,
    read_ui_config=load_ui_config,
))
if "registration" in ENABLED_MODULES:
    app.include_router(create_gaussian_resource_router(_manual_session_directory, _read_status))
if "streaming" in ENABLED_MODULES:
    app.include_router(create_streaming_resource_router(_streaming_tasks))
    app.include_router(create_streaming_router(_streaming_tasks))
if "merge" in ENABLED_MODULES:
    app.include_router(create_merge_resource_router(_merge_tasks))
    app.include_router(create_merge_router(_merge_tasks))
if "editor" in ENABLED_MODULES:
    app.include_router(create_editor_resource_router(_editor_tasks))
    app.include_router(create_editor_router(_editor_tasks, resolve_merge_lod=_merge_tasks.resolve_lod_path))


@app.get("/api/v2/sog-capabilities")
async def get_sog_capabilities(refresh: bool = False) -> dict[str, Any]:
    return await asyncio.to_thread(
        probe_sog_capabilities,
        has_fallback_converter=bool(NODE_PATH and SPLAT_TRANSFORM_PATH),
        force_refresh=refresh,
    )


def _write_v2_history(session_directory: Path, session_status: dict[str, Any]) -> dict[str, Any] | None:
    return write_history(session_directory, session_status, _job_directory=_job_directory, _history_path=_history_path, _history_directory=_history_directory, SERVICE_VERSION=SERVICE_VERSION)


def _release_v2_source_data(session_directory: Path, session_status: dict[str, Any]) -> None:
    release_source_data(session_directory, session_status, _job_directory=_job_directory, _read_status=_read_status, _write_status=_write_status, _write_v2_history=_write_v2_history)
    delete_session_objects(_object_storage, session_status)
    _write_status(session_directory, session_status)


def _history_view(record: dict[str, Any]) -> dict[str, Any]:
    return history_view(record, _manual_session_directory=_manual_session_directory, _read_status=_read_status, _v2_source_available=_v2_source_available)


if "registration" in ENABLED_MODULES:
    app.include_router(create_history_router(
        _history_directory,
        _history_path,
        _history_view,
        _workspace_id,
        _manual_session_directory,
        lambda: RUNTIME_ROOT / "manual-sessions",
        _read_status,
        session_task_record,
    ))
    app.include_router(create_session_router(
        _manual_session_directory,
        _job_directory,
        _read_status,
        _write_status,
        _v2_source_available,
        _workspace_id,
        _validate_transform,
        _write_v2_history,
        _release_v2_source_data,
        SOURCE_RETENTION_HOURS,
        WORKER_PATH,
        _restore_sources,
        _start_model_preview,
        lambda session_id, model: _background_tasks.start(_run_gaussian_cache(session_id, model)),
    ))


def _sync_manual_session_job(job_status: dict[str, Any]) -> None:
    sync_session_job(
        job_status,
        resolve_session_directory=_manual_session_directory,
        read_status=_read_status,
        write_status=_write_status,
        write_history=_write_v2_history,
    )


def _sync_coarse_job(job_status: dict[str, Any]) -> None:
    sync_coarse_session_job(
        job_status,
        resolve_session_directory=_manual_session_directory,
        read_status=_read_status,
        write_status=_write_status,
    )


def _sync_any_job(job_status: dict[str, Any]) -> None:
    if job_status.get("job_type") == "coarse_registration":
        _sync_coarse_job(job_status)
    else:
        _sync_manual_session_job(job_status)


if "registration" in ENABLED_MODULES:
    app.include_router(create_job_router(
        _job_directory, _read_status, _write_status, _sync_manual_session_job, _running_processes,
        lambda job_id, filename, destination: restore_job_result(_object_storage, job_id, filename, destination),
    ))


    app.include_router(create_registration_router(
        _manual_session_directory, _job_directory, _read_status, _write_status,
        _v2_source_available, _manual_submission_lock, WORKER_PATH, _restore_sources, write_task_descriptor,
        lambda job_id, command: _background_tasks.start(_run_worker(job_id, command)),
    ))

    app.include_router(create_coarse_registration_router(
        _manual_session_directory, _job_directory, _read_status, _write_status,
        _v2_source_available, _restore_sources, _manual_submission_lock, WORKER_PATH,
        write_task_descriptor,
        lambda job_id, command: _background_tasks.start(_run_worker(job_id, command)),
        _sync_coarse_job, _running_processes,
    ))


    app.include_router(create_upload_router(
        _manual_session_directory, _write_status, WORKER_PATH, SOURCE_RETENTION_HOURS,
        lambda directory, status: archive_session_sources(_object_storage, directory, status),
        _start_model_preview,
        source_registry=_source_registry,
    ))


async def _run_worker(job_id: str, command: list[str]) -> None:
    if _read_status(_job_directory(job_id)).get("job_type") == "coarse_registration":
        await run_coarse_registration_task(
            job_id, command,
            resolve_job_directory=_job_directory,
            read_status=_read_status,
            write_status=_write_status,
            sync_session_job=_sync_coarse_job,
            semaphore=_job_semaphore,
            running_processes=_running_processes,
            timeout_seconds=WORKER_TIMEOUT_SECONDS,
        )
        return
    await run_registration_task(
        job_id, command,
        resolve_job_directory=_job_directory,
        session_directory=_manual_session_directory,
        read_status=_read_status,
        write_status=_write_status,
        sync_session_job=_sync_manual_session_job,
        semaphore=_job_semaphore,
        running_processes=_running_processes,
        timeout_seconds=WORKER_TIMEOUT_SECONDS,
        archive_result=lambda current_job_id, directory: archive_job_result(
            _object_storage, current_job_id, directory
        ),
    )


async def _run_model_preview(session_id: str, command: list[str]) -> None:
    await run_preview_task(
        session_id, command, _manual_session_directory, _read_status, _write_status,
        _job_semaphore, WORKER_TIMEOUT_SECONDS,
        lambda directory, status, progress: prepare_session_datasets(
            directory, status, [NODE_PATH, SPLAT_TRANSFORM_PATH], progress
        ),
    )


async def _run_model_preview_with_caches(session_id: str, command: list[str]) -> None:
    await _run_model_preview(session_id, command)
    directory = _manual_session_directory(session_id)
    status = _read_status(directory)
    if status.get("status") != "ready":
        return
    for model in ("a", "b"):
        dataset = status.get("inputs", {}).get(f"model_{model}_dataset", {})
        if not dataset.get("gaussian_cache_requested"):
            continue
        cache_changed = reconcile_gaussian_caches(directory, status)
        if cache_changed:
            _write_status(directory, status)
        if dataset.get("gaussian_cache_status") == "ready":
            continue
        dataset.update(gaussian_cache_status="queued", gaussian_cache_progress=0)
        _write_status(directory, status)
        await _run_gaussian_cache(session_id, model)


async def _run_gaussian_cache(session_id: str, model: str) -> None:
    async with _gaussian_cache_semaphore:
        directory = _manual_session_directory(session_id)
        status = _read_status(directory)
        if reconcile_gaussian_caches(directory, status):
            _write_status(directory, status)
        dataset = status.get("inputs", {}).get(f"model_{model}_dataset", {})
        if dataset.get("gaussian_cache_status") == "ready":
            return
        persist = lambda: _write_status(directory, status)
        try:
            await asyncio.to_thread(
                prepare_gaussian_cache, directory, status,
                [NODE_PATH, SPLAT_TRANSFORM_PATH], model, persist,
            )
        except Exception as error:
            dataset = status.get("inputs", {}).get(f"model_{model}_dataset", {})
            dataset.update(gaussian_cache_status="failed", gaussian_cache_error=str(error))
        _write_status(directory, status)


def _cleanup_completed_jobs() -> None:
    if "registration" in ENABLED_MODULES:
        cleanup_completed_jobs(
            RUNTIME_ROOT, RESULT_RETENTION_HOURS, _job_directory, _read_status,
            _v2_source_available, _release_v2_source_data,
            preserve_job_status=_object_storage.enabled,
        )
    if "streaming" in ENABLED_MODULES:
        _streaming_tasks.cleanup_expired()


async def _cleanup_loop() -> None:
    await run_cleanup_loop(_cleanup_completed_jobs, CLEANUP_INTERVAL_SECONDS)


@app.on_event("startup")
async def start_cleanup() -> None:
    if "streaming" in ENABLED_MODULES:
        _streaming_tasks.recover()
    if "merge" in ENABLED_MODULES:
        _merge_tasks.recover()
    if "editor" in ENABLED_MODULES:
        _editor_tasks.recover()
    if "registration" in ENABLED_MODULES:
        recover_registration_queue(
            RUNTIME_ROOT,
            read_status=_read_status,
            write_status=_write_status,
            sync_session_job=_sync_any_job,
            start_registration=lambda job_id, command: _background_tasks.start(_run_worker(job_id, command)),
        )
        sessions_root = RUNTIME_ROOT / "manual-sessions"
        if sessions_root.is_dir():
            for directory in sessions_root.iterdir():
                try:
                    status = _read_status(directory)
                except (OSError, ValueError):
                    continue
                cache_changed = reconcile_gaussian_caches(directory, status)
                if cache_changed:
                    _write_status(directory, status)
                if status.get("api_version") == "v2" and status.get("status") == "ready":
                    for model in ("a", "b"):
                        dataset = status.get("inputs", {}).get(f"model_{model}_dataset", {})
                        if (dataset.get("gaussian_cache_requested")
                                and dataset.get("gaussian_cache_status") in {"queued", "converting"}):
                            dataset.update(gaussian_cache_status="queued", gaussian_cache_progress=0)
                            _write_status(directory, status)
                            _background_tasks.start(_run_gaussian_cache(status["session_id"], model))
                if status.get("api_version") != "v2" or status.get("status") not in {"queued", "preparing"}:
                    continue
                preview_directory = directory / "preview"
                preview_directory.mkdir(parents=True, exist_ok=True)
                command = [
                    WORKER_PATH, "prepare-model-preview",
                    "--model-a", str(model_compute_path(directory, status, "a")),
                    "--model-b", str(model_compute_path(directory, status, "b")),
                    "--output-dir", str(preview_directory),
                    "--model-a-limit", "300000", "--model-b-limit", "300000",
                ]
                _start_model_preview(status["session_id"], command)
    _background_tasks.start(_cleanup_loop())
