"""Tests for authenticated host media tickets and Range streaming."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from fastapi import FastAPI

from service.auth import ApiKeyAuthMiddleware, ApiKeyAuthenticator
from service.routes.sources import create_source_router
from service.source_registry import SourceRegistry, SourceRoot


async def _asgi_request(
    app,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
) -> tuple[int, dict[str, str], bytes]:
    raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": raw_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8000),
    }
    sent_body = False
    status_code = 500
    resp_headers: dict[str, str] = {}
    chunks: list[bytes] = []

    async def receive():
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
            for k, v in message.get("headers", []):
                resp_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return status_code, resp_headers, b"".join(chunks)


def _build_app(media_root: Path, *, auth_enabled: bool = True, runtime_root: Path | None = None):
    api_key = "test-media-key-123"
    digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    app = FastAPI()
    app.add_middleware(
        ApiKeyAuthMiddleware,
        authenticator=ApiKeyAuthenticator(auth_enabled, f"tester:user:{digest}" if auth_enabled else ""),
    )
    registry = SourceRegistry([SourceRoot("media", "巡检媒体", media_root)])
    app.include_router(create_source_router(registry, runtime_root=runtime_root))
    return app, {"X-API-Key": api_key, "Content-Type": "application/json"}


class SourceMediaStreamingTests(unittest.TestCase):
    def test_media_ticket_requires_auth_and_streams_image_and_video_range(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            img = tmp_path / "tower.png"
            img_bytes = b"\x89PNG\r\n\x1a\n" + b"A" * 32
            img.write_bytes(img_bytes)
            vid = tmp_path / "sub" / "inspect.mp4"
            vid.parent.mkdir(parents=True)
            vid_bytes = bytes(range(256)) * 8
            vid.write_bytes(vid_bytes)

            app, headers = _build_app(tmp_path, auth_enabled=True)

            # Without API key, ticket issuance is rejected
            status, _, _ = asyncio.run(
                _asgi_request(
                    app,
                    "POST",
                    "/api/v2/sources/media-ticket",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"root_id": "media", "relative_path": "tower.png"}).encode(),
                )
            )
            self.assertEqual(status, 401)

            # Issue ticket by root_id + relative_path
            status, _, raw = asyncio.run(
                _asgi_request(
                    app,
                    "POST",
                    "/api/v2/sources/media-ticket",
                    headers=headers,
                    body=json.dumps({"root_id": "media", "relative_path": "tower.png"}).encode(),
                )
            )
            self.assertEqual(status, 200)
            body = json.loads(raw.decode("utf-8"))
            self.assertEqual(body["kind"], "image")
            self.assertEqual(body["mime_type"], "image/png")
            self.assertEqual(body["root_id"], "media")
            self.assertEqual(body["relative_path"], "tower.png")

            # Stream image WITHOUT X-API-Key header (like <img src=...>)
            status, resp_headers, content = asyncio.run(_asgi_request(app, "GET", body["url"]))
            self.assertEqual(status, 200)
            self.assertEqual(resp_headers.get("x-content-type-options"), "nosniff")
            self.assertEqual(content, img_bytes)

            # Issue ticket by local absolute path (including quotes) and test Range 206
            status, _, raw = asyncio.run(
                _asgi_request(
                    app,
                    "POST",
                    "/api/v2/sources/media-ticket",
                    headers=headers,
                    body=json.dumps({"local_path": f'"{vid}"'}).encode(),
                )
            )
            self.assertEqual(status, 200)
            vid_body = json.loads(raw.decode("utf-8"))
            self.assertEqual(vid_body["kind"], "video")
            self.assertEqual(vid_body["root_id"], "media")
            self.assertEqual(vid_body["relative_path"], "sub/inspect.mp4")

            status, resp_headers, content = asyncio.run(
                _asgi_request(app, "GET", vid_body["url"], headers={"Range": "bytes=100-199"})
            )
            self.assertEqual(status, 206)
            self.assertEqual(resp_headers.get("content-range"), f"bytes 100-199/{len(vid_bytes)}")
            self.assertEqual(content, vid_bytes[100:200])

            # Invalid ticket rejected
            status, _, _ = asyncio.run(_asgi_request(app, "GET", "/api/v2/sources/media/tampered.ticket"))
            self.assertEqual(status, 401)

    def test_media_ticket_rejects_outside_root_and_unsupported_extensions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            allowed = tmp_path / "allowed"
            allowed.mkdir()
            outside = tmp_path / "secret.png"
            outside.write_bytes(b"\x89PNG\r\n\x1a\n")
            text_file = allowed / "notes.txt"
            text_file.write_text("secret", encoding="utf-8")

            app, headers = _build_app(allowed, auth_enabled=True)

            status, _, _ = asyncio.run(
                _asgi_request(
                    app,
                    "POST",
                    "/api/v2/sources/media-ticket",
                    headers=headers,
                    body=json.dumps({"local_path": str(outside)}).encode(),
                )
            )
            self.assertEqual(status, 403)

            status, _, _ = asyncio.run(
                _asgi_request(
                    app,
                    "POST",
                    "/api/v2/sources/media-ticket",
                    headers=headers,
                    body=json.dumps({"root_id": "media", "relative_path": "notes.txt"}).encode(),
                )
            )
            self.assertEqual(status, 403)

    def test_media_ticket_survives_router_restart_with_persisted_runtime_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            media_dir = tmp_path / "media"
            runtime_dir = tmp_path / "runtime"
            media_dir.mkdir()
            img = media_dir / "photo.png"
            img_bytes = b"\x89PNG\r\n\x1a\n" + b"Z" * 24
            img.write_bytes(img_bytes)

            app1, headers = _build_app(media_dir, auth_enabled=True, runtime_root=runtime_dir)
            status, _, raw = asyncio.run(
                _asgi_request(
                    app1,
                    "POST",
                    "/api/v2/sources/media-ticket",
                    headers=headers,
                    body=json.dumps({"root_id": "media", "relative_path": "photo.png"}).encode(),
                )
            )
            self.assertEqual(status, 200)
            ticket_url = json.loads(raw.decode("utf-8"))["url"]

            # Simulate backend process restart with the same runtime_root
            app2, _ = _build_app(media_dir, auth_enabled=True, runtime_root=runtime_dir)
            status, _, content = asyncio.run(_asgi_request(app2, "GET", ticket_url))
            self.assertEqual(status, 200)
            self.assertEqual(content, img_bytes)


if __name__ == "__main__":
    unittest.main()
