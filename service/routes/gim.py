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

from fastapi import APIRouter, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from service.config import RUNTIME_ROOT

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
