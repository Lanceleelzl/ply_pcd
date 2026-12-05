"""Read GIMPKGS without writing archive member paths to the filesystem."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from collections import Counter
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from service.config import RUNTIME_ROOT
from service.gim_semantic import extract_semantic_entities
from service.gim_semantic_tasks import (
    get_ply_uploads_root,
    semantic_task_manager,
    validate_matrix_4x4,
)

router = APIRouter()
SIGNATURE = b"7z\xbc\xaf\x27\x1c"
LIMIT = 256 * 1024**2
CACHE_VERSION = "v1"
CACHE_MAX_ENTRIES = 6
DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def get_cache_dir() -> Path:
    path = RUNTIME_ROOT / "gim-cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cache_path_for(digest: str) -> Path:
    if not DIGEST_PATTERN.fullmatch(digest):
        raise ValueError("无效的文件指纹")
    return get_cache_dir() / f"{CACHE_VERSION}-{digest}.zip"


def sha256_file(source) -> str:
    source.seek(0)
    hasher = hashlib.sha256()
    while chunk := source.read(1024 * 1024):
        hasher.update(chunk)
    source.seek(0)
    return hasher.hexdigest()


def prune_cache(cache_dir: Path) -> None:
    entries = sorted(
        cache_dir.glob(f"{CACHE_VERSION}-*.zip"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )
    for stale in entries[CACHE_MAX_ENTRIES:]:
        stale.unlink(missing_ok=True)


def store_cache(digest: str, built_zip: Path) -> Path:
    target = cache_path_for(digest)
    staging = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    shutil.copy2(built_zip, staging)
    os.replace(staging, target)
    prune_cache(target.parent)
    return target


def properties(text):
    group = ""
    rows = []
    for line in text.splitlines():
        if line.startswith("[") and line.endswith("]"):
            group = line[1:-1]
        else:
            parts = line.split("=", 2)
            if len(parts) >= 2:
                rows.append([group, parts[0], parts[-1]])
    return rows


def build_package(source, folder):
    header = source.read(65536)
    start = header.find(SIGNATURE)
    if not header.startswith(b"GIMPKGS") or start < 8:
        raise ValueError("未识别 GIMPKGS 或内嵌 7z 归档")
    source.seek(0, 2)
    if source.tell() > LIMIT:
        raise ValueError("当前支持最大 256 MiB 的 GIM 文件")
    source.seek(start)
    archive = folder / "source.7z"
    with archive.open("wb") as out:
        shutil.copyfileobj(source, out)
    tar = shutil.which("bsdtar") or (shutil.which("tar") if os.name == "nt" else None)
    if not tar:
        raise RuntimeError("本机缺少支持 7z 的 bsdtar")
    objects, attrs, counts = {}, {}, Counter()
    result = folder / "scene.zip"
    with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as package:
        with subprocess.Popen([tar, "-cf", "-", "@" + str(archive)], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            try:
                total = 0
                with tarfile.open(fileobj=proc.stdout, mode="r|", errors="replace") as records:
                    for member in records:
                        if not member.isfile():
                            continue
                        total += member.size
                        if member.size > LIMIT or total > 2 * 1024**3 or sum(counts.values()) >= 150000:
                            raise ValueError("模型解包超出支持范围")
                        key = member.name.lower()
                        ext = key.rsplit(".", 1)[-1]
                        counts[ext] += 1
                        if ext not in {"cbm","dev","phm","prop","fam","mod","stl","ifc"}:
                            continue
                        data = records.extractfile(member).read()
                        if ext in {"mod","stl","ifc"}:
                            package.writestr(key, data)
                        elif ext in {"prop","fam"}:
                            if data:
                                attrs[key] = properties(data.decode("utf-8-sig"))
                        else:
                            obj = dict(line.split("=", 1) for line in data.decode("utf-8-sig").splitlines() if "=" in line)
                            objects[key] = obj
                if proc.wait():
                    raise ValueError("GIM 内嵌归档损坏或无法解压")
            finally:
                if proc.poll() is None:
                    proc.kill()
        project = objects.get("cbm/project.cbm", {})
        if not project.get("SUBSYSTEM"):
            raise ValueError("缺少工程装配树入口")
        package.writestr("index.json", json.dumps(dict(objects=objects, attrs=attrs, counts=counts),
                         ensure_ascii=False, separators=(",", ":")))
    return result


@router.get("/api/v2/gim/cache/{digest}")
def get_cached_gim(digest: str):
    try:
        cached = cache_path_for(digest)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not cached.is_file():
        raise HTTPException(404, "未命中解析缓存")
    os.utime(cached, None)
    return FileResponse(cached, media_type="application/zip")


@router.post("/api/v2/gim/parse")
def parse_gim(file: UploadFile):
    digest = sha256_file(file.file)
    cached = cache_path_for(digest)
    if cached.is_file():
        os.utime(cached, None)
        return FileResponse(cached, media_type="application/zip")
    folder = tempfile.TemporaryDirectory(prefix="gim-")
    try:
        result = build_package(file.file, Path(folder.name))
        try:
            persisted = store_cache(digest, result)
            folder.cleanup()
            return FileResponse(persisted, media_type="application/zip")
        except OSError:
            return FileResponse(result, media_type="application/zip", background=BackgroundTask(folder.cleanup))
    except (ValueError, UnicodeError, tarfile.TarError) as exc:
        folder.cleanup()
        raise HTTPException(422, str(exc)) from exc
    except Exception:
        folder.cleanup()
        raise


@router.post("/api/v2/gim/semantic/{digest}")
def extract_gim_semantic_boxes(digest: str, payload: dict | None = Body(default=None)):
    try:
        cached = cache_path_for(digest)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not cached.is_file():
        raise HTTPException(404, "未命中解析缓存")
    body = payload or {}
    origin_raw = body.get("origin_offset") or [0.0, 0.0, 0.0]
    if not isinstance(origin_raw, list) or len(origin_raw) != 3:
        raise HTTPException(400, "origin_offset 必须为长度 3 的数值数组")
    device_types_raw = body.get("device_types")
    device_types_filter = {str(item) for item in device_types_raw} if device_types_raw else None
    try:
        result = extract_semantic_entities(
            cached,
            layer_transform=body.get("layer_transform"),
            gim_scale=float(body.get("gim_scale", 0.001)),
            gim_azimuth_deg=float(body.get("gim_azimuth_deg", 0.0)),
            origin_offset=(float(origin_raw[0]), float(origin_raw[1]), float(origin_raw[2])),
            bay_filter=body.get("bay_filter"),
            device_types_filter=device_types_filter,
            manual_overrides=body.get("manual_overrides"),
            explicit_matrix_row_major=body.get("explicit_matrix_row_major"),
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "algorithm_version": result["algorithm_version"],
        "coordinate_transform": result["coordinate_transform"],
        "ifc_files": result["ifc_files"],
        "entity_count": len(result["entities"]),
        "entities": [
            {
                "label_id": ent.label_id,
                "entity_id": ent.entity_id,
                "level": ent.level,
                "area_name": ent.area_name,
                "bay_name": ent.bay_name,
                "main_device_name": ent.main_device_name,
                "component_name": ent.component_name,
                "device_type": ent.device_type,
                "device_type_name": ent.device_type_name,
                "priority": ent.priority,
                "padding_m": ent.padding_m,
                "max_dist_m": ent.max_dist_m,
                "mapping_basis": ent.mapping_basis,
                "status": ent.status,
                "source_nodes": ent.source_nodes,
                "obbs": ent.obbs,
                "virtual_inspection_points": ent.virtual_inspection_points,
            }
            for ent in result["entities"]
        ],
    }


@router.post("/api/v2/gim/semantic-tasks/upload-ply")
def upload_semantic_source_ply(file: UploadFile):
    filename = Path(file.filename or "source.ply").name
    if not filename.lower().endswith(".ply"):
        raise HTTPException(400, "仅支持上传 .ply 原始高斯文件")
    upload_id = hashlib.sha256(f"{filename}:{os.getpid()}:{os.urandom(8).hex()}".encode("utf-8")).hexdigest()[:16]
    dest = get_ply_uploads_root() / f"{upload_id}.ply"
    staging = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    total = 0
    try:
        with staging.open("wb") as out:
            while chunk := file.file.read(4 * 1024 * 1024):
                out.write(chunk)
                total += len(chunk)
        os.replace(staging, dest)
    except Exception:
        staging.unlink(missing_ok=True)
        dest.unlink(missing_ok=True)
        raise
    return {"upload_id": upload_id, "filename": filename, "size_bytes": total}


@router.post("/api/v2/gim/semantic-tasks")
async def create_gim_semantic_task(payload: dict = Body(...)):
    digest = str(payload.get("gim_digest") or "").strip()
    try:
        cached = cache_path_for(digest)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not cached.is_file():
        raise HTTPException(404, "未命中 GIM 解析缓存，请先加载或上传 GIM 模型")
    try:
        matrix = validate_matrix_4x4(payload.get("explicit_matrix_row_major"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    ply_path: Path | None = None
    upload_id = str(payload.get("gaussian_upload_id") or "").strip()
    raw_ply_path = str(payload.get("gaussian_ply_path") or "").strip()
    if upload_id:
        if not re.fullmatch(r"[0-9a-f]{16}", upload_id):
            raise HTTPException(400, "无效的 gaussian_upload_id")
        candidate = get_ply_uploads_root() / f"{upload_id}.ply"
        if not candidate.is_file():
            raise HTTPException(404, "未找到已上传的原始 PLY 文件")
        ply_path = candidate
    elif raw_ply_path:
        candidate = Path(raw_ply_path)
        if not candidate.is_file() or candidate.suffix.lower() != ".ply":
            raise HTTPException(400, "指定的服务端原始 PLY 路径不存在或不是 .ply 文件")
        ply_path = candidate

    bay_filter = str(payload.get("bay_filter") or "").strip() or None
    dt_raw = payload.get("device_types")
    device_types = [str(item) for item in dt_raw] if isinstance(dt_raw, list) and dt_raw else None

    record = semantic_task_manager.submit(
        scene_zip=cached,
        gim_digest=digest,
        matrix=matrix,
        bay_filter=bay_filter,
        device_types=device_types,
        ply_path=ply_path,
    )
    return record.to_public_dict()


@router.get("/api/v2/gim/semantic-tasks/{task_id}")
def get_gim_semantic_task(task_id: str):
    rec = semantic_task_manager.get(task_id)
    if not rec:
        raise HTTPException(404, "语义化任务不存在或已过期")
    return rec.to_public_dict()


@router.get("/api/v2/gim/semantic-tasks/{task_id}/result")
def get_gim_semantic_task_result(task_id: str):
    rec = semantic_task_manager.get(task_id)
    if not rec:
        raise HTTPException(404, "语义化任务不存在或已过期")
    if rec.status != "completed" or not rec.result_json_path or not rec.result_json_path.is_file():
        raise HTTPException(409, f"任务当前状态为 {rec.status}，尚无可用成果")
    return FileResponse(rec.result_json_path, media_type="application/json")


@router.post("/api/v2/gim/semantic-tasks/{task_id}/export-ply")
def export_gim_semantic_ply(task_id: str, payload: dict = Body(...)):
    raw_ids = payload.get("label_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(400, "请提供非空的 label_ids 数组")
    try:
        label_ids = {int(v) for v in raw_ids}
        out_path = semantic_task_manager.export_single_ply(task_id, label_ids)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return FileResponse(out_path, media_type="application/octet-stream", filename=out_path.name)


@router.delete("/api/v2/gim/semantic-tasks/{task_id}")
def cancel_gim_semantic_task(task_id: str):
    rec = semantic_task_manager.cancel(task_id)
    if not rec:
        raise HTTPException(404, "语义化任务不存在")
    return rec.to_public_dict()
