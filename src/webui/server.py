"""Password protected, same-origin API. No static directory or remote input primitives."""

import asyncio
import hashlib
import hmac
import re
import secrets
import socket
import threading
import time
from collections import deque
from pathlib import Path

import cv2
import numpy as np
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from src.route.shiny_alert import notifications

HERE = Path(__file__).parent
_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def page_labels(translate):
    # The shipped HTML and JS use Chinese gettext ids as text nodes and string literals.
    page = "\n".join((HERE / name).read_text(encoding="utf-8") for name in ("index.html", "app.js"))
    keys = set(re.findall(r'[">]([\u4e00-\u9fff][^"<\n]*)["<]', page))
    return {key: translate(key) for key in keys}


def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = secrets.token_bytes(16) if salt is None else salt
    return salt.hex() + hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000).hex()


def thumbnail(image: Path) -> bytes | None:
    frame = cv2.imdecode(np.frombuffer(image.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        return None
    height, width = frame.shape[:2]
    if width > 400:
        frame = cv2.resize(frame, (400, max(1, round(height * 400 / width))), interpolation=cv2.INTER_AREA)
    ok, content = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 78])
    return content.tobytes() if ok else None


def response(status, data=None):
    return (
        JSONResponse(data, status, headers=_HEADERS)
        if data is not None
        else Response(status_code=status, headers=_HEADERS)
    )


class Dashboard:
    def __init__(self, monitor, digest, labels):
        self.monitor = monitor
        self.digest = digest
        self.labels = labels
        self.tokens = {}
        self.attempts = deque()
        self.app = Starlette(
            routes=[
                Route("/", self.page),
                Route("/app.js", self.page),
                Route("/style.css", self.page),
                Route("/labels", self.page),
                Route("/api/login", self.api, methods=["POST"]),
                Route("/api/action", self.api, methods=["POST"]),
                Route("/api/logout", self.api, methods=["POST"]),
                Route("/api/status", self.api),
                Route("/api/frame", self.api),
                Route("/api/history/{name}", self.api),
                Route("/api/thumb/{name}", self.api),
            ]
        )

    async def page(self, request):
        if request.url.path == "/labels":
            return response(200, self.labels)
        name = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}[request.url.path]
        content_type = {"index.html": "text/html", "app.js": "text/javascript", "style.css": "text/css"}[name]
        return Response((HERE / name).read_bytes(), media_type=content_type, headers=_HEADERS)

    async def login(self, password):
        if not isinstance(password, str) or not 8 <= len(password) <= 128:
            return response(401)
        now = time.monotonic()
        while self.attempts and now - self.attempts[0] > 60:
            self.attempts.popleft()
        if len(self.attempts) >= 8:
            return response(429)
        self.attempts.append(now)
        try:
            digest = await asyncio.to_thread(password_hash, password, bytes.fromhex(self.digest[:32]))
        except UnicodeError:
            return response(400)
        if not hmac.compare_digest(digest, self.digest):
            return response(401)
        token = secrets.token_urlsafe(32)
        if len(self.tokens) >= 16:
            self.tokens.pop(next(iter(self.tokens)))
        self.tokens[token] = now + 12 * 3600
        return response(200, {"token": token})

    async def api(self, request: Request):
        path = request.url.path
        if self.monitor.closed.is_set():
            return response(503)
        origin = request.headers.get("origin")
        if origin is not None and origin != str(request.base_url).rstrip("/"):
            return response(403)
        data = {}
        if request.method == "POST":
            if request.headers.get("content-type") != "application/json":
                return response(415)
            try:
                if not 0 < int(request.headers.get("content-length", "0")) <= 1024:
                    return response(413)
                data = await request.json()
            except (ValueError, RecursionError):
                return response(400)
            if not isinstance(data, dict):
                return response(400)
        if path == "/api/login":
            return await self.login(data.get("password"))
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme != "Bearer" or self.tokens.get(token, 0) <= time.monotonic():
            return response(401)
        if path == "/api/logout":
            self.tokens.pop(token, None)
            return response(204)
        if path == "/api/status":
            return response(200, self.monitor.status())
        if path == "/api/action":
            accepted = self.monitor.act(data.get("action"), data.get("revision"))
            return response(204 if accepted else 409)
        if path == "/api/frame":
            preview = await asyncio.to_thread(self.monitor.frame)
            if preview is None:
                return response(204)
            stamp, content = preview
            headers = {**_HEADERS, "X-Frame-Time": str(int(stamp * 1000))}
            if request.headers.get("x-frame-time") == headers["X-Frame-Time"]:
                return Response(status_code=304, headers=headers)
            return Response(content, media_type="image/jpeg", headers=headers)
        for image in notifications()[:12]:
            if image.name == request.path_params["name"]:
                try:
                    if path.startswith("/api/thumb/"):
                        thumb = await asyncio.to_thread(thumbnail, image)
                        if not thumb:
                            break
                        return Response(thumb, media_type="image/jpeg", headers=_HEADERS)
                    return Response(await asyncio.to_thread(image.read_bytes), media_type="image/png", headers=_HEADERS)
                except OSError:
                    break
        return response(404)


class Server:
    def __init__(self, app, lan, port):
        self.socket = socket.socket()
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self.socket.bind(("0.0.0.0" if lan else "127.0.0.1", port))
            self.server = uvicorn.Server(
                uvicorn.Config(
                    app,
                    log_config=None,
                    access_log=False,
                    server_header=False,
                    proxy_headers=False,
                    lifespan="off",
                    ws="none",
                    http="h11",
                    limit_concurrency=24,
                    timeout_graceful_shutdown=2,
                )
            )
            self.thread = threading.Thread(target=self.serve, name="WebUI", daemon=True)
            self.thread.start()
        except Exception:
            self.socket.close()
            raise

    def serve(self):
        with self.socket:
            self.server.run(sockets=[self.socket])

    def close(self):
        self.server.should_exit = True
        self.thread.join(timeout=3)
