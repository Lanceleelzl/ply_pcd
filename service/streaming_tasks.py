# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

from service.dataset_formats import DatasetFormatError, probe_dataset, validate_streamed_sog_directory
from service.dataset_preparation import (
    _convert_to_ply,
    _convert_to_streamed_sog,
    _generate_streamed_sog,
    _safe_extract,
    is_standard_binary_le_gaussian_ply,
)
from service.gaussian_sog import encode_streamed_sog
from service.ply_coordinates import read_model_coordinates, write_streamed_origin


GAUSSIAN_FORMATS = {"gaussian_ply", "compressed_ply", "spz", "sog", "streamed_sog", "lcc", "lcc2"}


def preserve_streaming_cache(directory: Path, entrypoint: Path) -> str:
    """Keep reused encoded files independent from releasable source directories."""
    validate_streamed_sog_directory(entrypoint)
    output = directory / "output"
    if entrypoint.parent.resolve() != output.resolve():
        shutil.copytree(entrypoint.parent, output, dirs_exist_ok=True)
    destination = output / entrypoint.name
    validate_streamed_sog_directory(destination)
    return destination.relative_to(directory).as_posix()


def prepare_streaming_task(directory: Path, status: dict[str, Any], converter: list[str], worker: str,
                           stage: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Prepare one model for preview without creating a registration session."""
    if stage:
        stage("检查数据集")
    if status["input_kind"] == "lod_group":
        entrypoint = directory / status["lods"][-1]["path"]
        format_name = status["lods"][-1]["format"]
    else:
        source = directory / status["source_path"]
        probe = probe_dataset(source)
        format_name = probe.format
        if format_name not in GAUSSIAN_FORMATS:
            raise DatasetFormatError("Only supported Gaussian datasets can be streamed")
        if probe.container == "zip":
            if stage:
                stage("提取数据集")
            workspace = directory / "datasets" / "source"
            _safe_extract(source, workspace)
            entrypoint = workspace / probe.entrypoint
        else:
            entrypoint = source
        status["dataset_entrypoint"] = entrypoint.relative_to(directory).as_posix()
    if not entrypoint.is_file():
        raise DatasetFormatError("Gaussian dataset entrypoint is missing")

    if status.get("viewer"):
        if format_name == "lcc":
            if stage:
                stage("转换 LCC 流式层级")
            destination = directory / "datasets" / "viewer-cache" / "lod-meta.json"
            error = _convert_to_streamed_sog(entrypoint, destination, converter, subprocess.run,
                                             input_options=["--filter-nan"])
            if error:
                raise DatasetFormatError(error)
            validate_streamed_sog_directory(destination)
            write_streamed_origin(destination, [read_model_coordinates(entrypoint)])
            entrypoint = destination
        elif format_name == "spz":
            if stage:
                stage("解码 SPZ")
            destination = directory / "datasets" / "viewer-cache" / "model.ply"
            _convert_to_ply(entrypoint, destination, converter, subprocess.run)
            entrypoint = destination
        status.update(gaussian_path=entrypoint.relative_to(directory).as_posix(),
                      gaussian_filename=entrypoint.name, status="ready")
        return status

    preview_input = entrypoint
    if stage:
        stage("读取坐标与层级")
    status["coordinate_metadata"] = read_model_coordinates(entrypoint)
    if format_name != "gaussian_ply":
        if stage:
            stage("转换预览层")
        preview_input = directory / "computed" / "preview-model.ply"
        options: list[str] = []
        if format_name in {"streamed_sog", "lcc", "lcc2"}:
            metadata = json.loads(entrypoint.read_text(encoding="utf-8-sig"))
            key = {"streamed_sog": "lodLevels", "lcc": "totalLevel", "lcc2": "totalLevels"}[format_name]
            levels = metadata.get(key)
            if not isinstance(levels, int) or levels < 1:
                raise DatasetFormatError("Dataset LOD count is invalid")
            options = ["--select-lod", str(levels - 1)]
        _convert_to_ply(entrypoint, preview_input, converter, subprocess.run, options)

    if stage:
        stage("生成点云预览")
    preview_directory = directory / "preview"
    result = subprocess.run(
        [worker, "prepare-single-model-preview", "--model", str(preview_input),
         "--output-dir", str(preview_directory), "--point-limit", "300000"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800, check=False,
    )
    metadata_path = preview_directory / "metadata.json"
    if result.returncode != 0 or not metadata_path.is_file():
        raise DatasetFormatError(result.stderr.strip() or "Single-model preview generation failed")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    status.update(
        metadata=metadata["model"],
        preview_url=f"/api/v2/streaming-tasks/{status['task_id']}/preview",
        gaussian_path=entrypoint.relative_to(directory).as_posix(),
        gaussian_filename=entrypoint.name,
        status="ready",
    )
    return status


def generate_streaming_cache(
    directory: Path,
    status: dict[str, Any],
    converter: list[str],
    *,
    destination: Path | None = None,
    backend: str | None = None,
    quality: str | None = None,
    lod_levels: int | None = None,
    progress_callback=None,
    result_info: dict[str, Any] | None = None,
) -> str:
    """Use supplied LODs as-is; derive LODs only for a single-layer source."""
    import uuid as _uuid

    entrypoint = directory / status["dataset_entrypoint"] if status["input_kind"] != "lod_group" else None
    if entrypoint is not None and status["format"] == "streamed_sog":
        if destination is None:
            if result_info is not None:
                result_info["backend"] = "reuse"
            return preserve_streaming_cache(directory, entrypoint)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(entrypoint.parent, destination.parent, dirs_exist_ok=True)
        validate_streamed_sog_directory(destination)
        if result_info is not None:
            result_info["backend"] = "reuse"
        return destination.relative_to(directory).as_posix() if destination.is_relative_to(directory) else str(destination)

    if destination is None:
        destination = directory / "output" / _uuid.uuid4().hex / "lod-meta.json"
    destination.parent.mkdir(parents=True, exist_ok=True)

    target_lod_levels = lod_levels if lod_levels is not None else 4
    if status["input_kind"] == "lod_group":
        lod_paths = [directory / item["path"] for item in status["lods"]]
        if len(lod_paths) == 1 and target_lod_levels >= 2:
            error = _generate_streamed_sog(
                lod_paths[0],
                destination,
                converter,
                subprocess.run,
                lod_levels=target_lod_levels,
                backend=backend,
                quality=quality,
                progress_callback=progress_callback,
                result_info=result_info,
                build_root=directory,
            )
            if error:
                raise DatasetFormatError(error)
        else:
            effective_backend = backend
            if not all(is_standard_binary_le_gaussian_ply(p) for p in lod_paths):
                if effective_backend in {None, "auto"}:
                    effective_backend = "js-gpu"
                elif effective_backend in {"cpp", "cpp-cuda", "cpp-cpu"}:
                    raise DatasetFormatError(
                        "当前多 LOD 输入包含非标准二进制小端高斯 PLY（如压缩 PLY），原生 C++ 编码器暂不支持，请改选「自动推荐」或「splat-transform WebGPU」"
                    )
            try:
                used_backend = encode_streamed_sog(
                    lod_paths,
                    destination,
                    fallback_converter=converter,
                    progress_callback=progress_callback,
                    backend=effective_backend,
                    quality=quality,
                    timeout=7200,
                )
            except ValueError as error:
                raise DatasetFormatError(str(error)) from error
            if result_info is not None:
                result_info["backend"] = used_backend
                result_info["lod_levels"] = len(lod_paths)
    elif status["format"] in {"lcc", "lcc2"}:
        error = _convert_to_streamed_sog(entrypoint, destination, converter, subprocess.run)
        if error:
            raise DatasetFormatError(error)
        if result_info is not None:
            result_info["backend"] = "lcc-convert"
    else:
        source = entrypoint
        if status["format"] != "gaussian_ply":
            source = directory / "computed" / "full-gaussian.ply"
            source.parent.mkdir(parents=True, exist_ok=True)
            _convert_to_ply(entrypoint, source, converter, subprocess.run)
        error = _generate_streamed_sog(
            source,
            destination,
            converter,
            subprocess.run,
            lod_levels=target_lod_levels,
            backend=backend,
            quality=quality,
            progress_callback=progress_callback,
            result_info=result_info,
            build_root=directory,
        )
        if error:
            raise DatasetFormatError(error)

    validate_streamed_sog_directory(destination)
    sources = ([directory / item["path"] for item in status["lods"]]
               if entrypoint is None else [entrypoint])
    origins = [read_model_coordinates(path) for path in sources]
    write_streamed_origin(destination, origins)
    if result_info is not None and "lod_levels" not in result_info:
        meta = json.loads(destination.read_text(encoding="utf-8"))
        if isinstance(meta.get("lodLevels"), int):
            result_info["lod_levels"] = meta["lodLevels"]
    return destination.relative_to(directory).as_posix() if destination.is_relative_to(directory) else str(destination)
