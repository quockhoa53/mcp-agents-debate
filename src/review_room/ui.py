"""Đấu trường: màn hình theo dõi trận debate theo thời gian thực (chạy local, chỉ đọc).

    python -m review_room.ui [--port 8765] [--open] [--state ĐƯỜNG_DẪN/session.json]

- GET /           trang đấu trường
- GET /api/state  ảnh chụp trạng thái (JSON), dùng làm dự phòng
- GET /ws         WebSocket: gửi ảnh chụp ngay khi kết nối và mỗi khi file trạng thái đổi

WebSocket được viết tay bằng asyncio (RFC 6455, chỉ phần cần thiết) để không thêm
phụ thuộc. Server chỉ nghe trên 127.0.0.1, chỉ chấp nhận WebSocket từ chính trang
của nó (kiểm tra Origin), và không bao giờ ghi vào file trạng thái.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import logging
import os
import socket
import struct
import sys
import webbrowser
from pathlib import Path

from filelock import Timeout

from . import rules
from .report import render_outcome
from .state import StateCorrupt, StateStore

log = logging.getLogger("review_room.ui")
STATIC = Path(__file__).parent / "ui_static"
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WATCH_INTERVAL = 0.25
PING_INTERVAL = 25
MAX_HEADER = 16 * 1024
MAX_FRAME = 1 << 20


# ------------------------------------------------------------------ dữ liệu


def snapshot(store: StateStore) -> dict:
    try:
        state = store.read()
    except Timeout:
        return {"ok": False, "error": "File trạng thái đang bị khóa, thử lại."}
    except StateCorrupt as e:
        return {"ok": False, "error": str(e)}
    out: dict = {"ok": True, "state_file": str(store.path), "state": state}
    if state:
        out["pending"] = {a: rules.pending_actions(state, a) for a in rules.AGENTS}
        out["waiting_for_human"] = rules.waiting_for_human(state)
        try:  # tài liệu kết quả: lỗi dựng không được làm hỏng cả ảnh chụp
            out["outcome"] = render_outcome(state)
        except Exception:
            log.exception("Không dựng được tài liệu kết quả")
    return out


def _file_sig(path: Path):
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


# ------------------------------------------------------------------ WebSocket


def ws_accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()


def ws_frame(data: bytes, opcode: int = 0x1) -> bytes:
    n = len(data)
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([n])
    elif n < 65536:
        head += bytes([126]) + struct.pack("!H", n)
    else:
        head += bytes([127]) + struct.pack("!Q", n)
    return head + data


async def ws_read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    b1, b2 = await reader.readexactly(2)
    opcode, masked, n = b1 & 0x0F, b2 & 0x80, b2 & 0x7F
    if n == 126:
        (n,) = struct.unpack("!H", await reader.readexactly(2))
    elif n == 127:
        (n,) = struct.unpack("!Q", await reader.readexactly(8))
    if n > MAX_FRAME:
        raise ValueError("frame quá lớn")
    mask = await reader.readexactly(4) if masked else b"\0\0\0\0"
    payload = await reader.readexactly(n)
    return opcode, bytes(c ^ mask[i % 4] for i, c in enumerate(payload))


class Hub:
    """Theo dõi file trạng thái và đẩy ảnh chụp mới cho mọi client WebSocket."""

    def __init__(self, store: StateStore):
        self.store = store
        self.clients: set[asyncio.StreamWriter] = set()
        self.payload: bytes | None = None
        self._sig = object()
        self._lock = asyncio.Lock()

    async def refresh(self) -> bool:
        async with self._lock:  # bước chào client và vòng theo dõi không refresh song song
            return await self._refresh()

    async def _refresh(self) -> bool:
        sig = _file_sig(self.store.path)
        if sig == self._sig:
            return False
        snap = await asyncio.to_thread(snapshot, self.store)
        if not snap["ok"]:
            return False  # giữ _sig cũ để lần sau thử lại
        self._sig = sig
        self.payload = json.dumps(snap, ensure_ascii=False).encode("utf-8")
        return True

    async def watch(self) -> None:
        while True:
            try:
                if await self.refresh():
                    await self.broadcast(self.payload)
            except Exception:  # không để vòng theo dõi chết
                log.exception("watch")
            await asyncio.sleep(WATCH_INTERVAL)

    async def send(self, w: asyncio.StreamWriter, data: bytes, opcode: int = 0x1) -> bool:
        if opcode == 0x1:
            # Lúc client vừa kết nối, gói đầu tiên có thể được gửi từ hai nơi
            # (bước chào và vòng theo dõi). Bỏ qua gói trùng với gói vừa gửi.
            if getattr(w, "_last_sent", None) == data:
                return True
            w._last_sent = data  # type: ignore[attr-defined]
        try:
            w.write(ws_frame(data, opcode))
            await asyncio.wait_for(w.drain(), 5)
            return True
        except Exception:
            self.clients.discard(w)
            return False

    async def broadcast(self, data: bytes) -> None:
        await asyncio.gather(*(self.send(w, data) for w in list(self.clients)))


# ------------------------------------------------------------------ HTTP


class App:
    def __init__(self, store: StateStore, port: int):
        self.hub = Hub(store)
        self.port = port

    def allowed_origin(self, origin: str | None) -> bool:
        if not origin:
            return True  # client không phải trình duyệt (test, curl)
        return origin in {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"}

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
        except Exception:
            writer.close()
            return
        if len(raw) > MAX_HEADER:
            writer.close()
            return
        lines = raw.decode("latin-1").split("\r\n")
        try:
            method, target, _ = lines[0].split(" ", 2)
        except ValueError:
            writer.close()
            return
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        path = target.split("?", 1)[0]
        try:
            if method != "GET":
                await self.respond(writer, 405, b"method not allowed", "text/plain")
            elif path == "/ws" and headers.get("upgrade", "").lower() == "websocket":
                await self.websocket(reader, writer, headers)
                return
            elif path in ("/", "/index.html"):
                await self.respond(writer, 200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/state":
                body = json.dumps(await asyncio.to_thread(snapshot, self.hub.store), ensure_ascii=False).encode("utf-8")
                await self.respond(writer, 200, body, "application/json; charset=utf-8")
            else:
                await self.respond(writer, 404, b"not found", "text/plain")
        except Exception:
            log.exception("http")
        finally:
            if not writer.is_closing():
                writer.close()

    async def respond(self, writer, code: int, body: bytes, ctype: str) -> None:
        reason = {200: "OK", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed"}.get(code, "OK")
        head = (
            f"HTTP/1.1 {code} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n"
        )
        writer.write(head.encode("latin-1") + body)
        await writer.drain()

    async def websocket(self, reader, writer, headers: dict) -> None:
        key = headers.get("sec-websocket-key")
        if not key or not self.allowed_origin(headers.get("origin")):
            await self.respond(writer, 403, b"forbidden", "text/plain")
            writer.close()
            return
        writer.write(
            (
                "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {ws_accept_key(key)}\r\n\r\n"
            ).encode("latin-1")
        )
        await writer.drain()
        hub = self.hub
        hub.clients.add(writer)
        await hub.refresh()
        if hub.payload:
            await hub.send(writer, hub.payload)

        async def pinger():
            while writer in hub.clients:
                await asyncio.sleep(PING_INTERVAL)
                if not await hub.send(writer, b"", 0x9):
                    return

        ping_task = asyncio.create_task(pinger())
        try:
            while True:
                opcode, data = await ws_read_frame(reader)
                if opcode == 0x8:  # close
                    await hub.send(writer, data[:2], 0x8)
                    break
                if opcode == 0x9:  # ping
                    await hub.send(writer, data, 0xA)
                elif opcode == 0x1 and data == b"refresh" and hub.payload:
                    await hub.send(writer, hub.payload)
        except (asyncio.IncompleteReadError, ConnectionError, ValueError, OSError):
            pass
        finally:
            ping_task.cancel()
            hub.clients.discard(writer)
            if not writer.is_closing():
                writer.close()


def _free_port(start: int) -> int:
    for port in range(start, start + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise SystemExit("Không tìm được cổng trống.")


async def serve(store: StateStore, port: int, ready: "asyncio.Future | None" = None) -> None:
    app = App(store, port)
    server = await asyncio.start_server(app.handle, "127.0.0.1", port)
    watch = asyncio.create_task(app.hub.watch())
    if ready is not None and not ready.done():
        ready.set_result(app)
    try:
        async with server:
            await server.serve_forever()
    finally:
        watch.cancel()


def main() -> None:
    ap = argparse.ArgumentParser(description="Đấu trường agents-debate (realtime)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--open", action="store_true", help="tự mở trình duyệt")
    ap.add_argument("--state", type=Path, help="mặc định theo REVIEW_ROOM_FILE")
    args = ap.parse_args()
    if args.state:
        os.environ["REVIEW_ROOM_FILE"] = str(args.state)
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    store = StateStore()
    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    print(f"agents-debate UI: {url}  (file: {store.path})", file=sys.stderr, flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        asyncio.run(serve(store, port))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
