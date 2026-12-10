"""Server đấu trường: HTTP, WebSocket đẩy realtime, chặn Origin lạ."""

import asyncio
import base64
import json
import os
import socket
import struct
import threading
import time
import urllib.request

import pytest

from review_room import rules, ui
from review_room.state import StateStore

from conftest import A, C


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path, monkeypatch):
    path = tmp_path / "session.json"
    monkeypatch.setenv("REVIEW_ROOM_FILE", str(path))
    store = StateStore(path)
    port = _free_port()
    loop = asyncio.new_event_loop()
    holder = {}

    def run():
        asyncio.set_event_loop(loop)
        holder["task"] = loop.create_task(ui.serve(store, port))
        try:
            loop.run_until_complete(holder["task"])
        except asyncio.CancelledError:
            pass
        finally:
            loop.close()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            break
        except OSError:
            time.sleep(0.05)
    yield store, port
    loop.call_soon_threadsafe(holder["task"].cancel)
    t.join(5)


def _ws_connect(port, origin=None):
    s = socket.create_connection(("127.0.0.1", port), 5)
    key = base64.b64encode(os.urandom(16)).decode()
    req = f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
    if origin:
        req += f"Origin: {origin}\r\n"
    s.sendall((req + "\r\n").encode())
    head = b""
    while b"\r\n\r\n" not in head:
        head += s.recv(1)
    return s, head.decode(), key


def _recv_exact(s, n):
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            raise ConnectionError
        buf += chunk
    return buf


def _read_text(s):
    while True:
        b1, b2 = _recv_exact(s, 2)
        n = b2 & 0x7F
        if n == 126:
            (n,) = struct.unpack("!H", _recv_exact(s, 2))
        elif n == 127:
            (n,) = struct.unpack("!Q", _recv_exact(s, 8))
        data = _recv_exact(s, n)
        if b1 & 0x0F == 0x1:
            return json.loads(data)


def test_http_routes(server):
    _, port = server
    html = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
    assert "Đấu trường" in html and "WebSocket" in html
    snap = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read())
    assert snap["ok"] and snap["state"] is None


def test_ws_pushes_on_change(server):
    store, port = server
    s, head, key = _ws_connect(port, origin=f"http://127.0.0.1:{port}")
    assert "101" in head.split("\r\n")[0]
    assert ui.ws_accept_key(key) in head
    s.settimeout(5)
    first = _read_text(s)
    assert first["ok"] and first["state"] is None
    # tiến trình khác ghi trạng thái -> server phải tự đẩy
    with store.transaction() as tx:
        tx.state = rules.new_session("Trận thử realtime")
    pushed = _read_text(s)
    assert pushed["state"]["task"] == "Trận thử realtime"
    assert pushed["pending"][A][0]["action"] == "submit_v1"
    with store.transaction() as tx:
        rules.submit_artifact(tx.state, A, "v1", "đầu")
    pushed = _read_text(s)
    assert len(pushed["state"]["versions"]) == 1 and pushed["pending"][C][0]["action"] == "review"
    s.close()


def test_ws_rejects_foreign_origin(server):
    _, port = server
    s, head, _ = _ws_connect(port, origin="https://evil.example")
    assert " 403 " in head.split("\r\n")[0]
    s.close()


def test_ws_frame_roundtrip():
    for n in (0, 5, 200, 70000):
        f = ui.ws_frame(b"x" * n)
        assert f[0] == 0x81 and f.endswith(b"x" * n)


# ---------------------------------------------------------------- chiêu thức

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = Path(__file__).parent / "fixtures" / "ui_demo_state.json"


def _moves() -> set[str]:
    html = (ROOT / "src" / "review_room" / "ui_static" / "index.html").read_text(encoding="utf-8")
    block = re.search(r"const MOVES = \{(.*?)\n  \};", html, re.S)
    assert block, "không tìm thấy hằng MOVES trong index.html"
    return set(re.findall(r"^\s*(\w+):\s*\{ name:", block.group(1), re.M))


def test_fixture_snapshot_loads():
    snap = ui.snapshot(StateStore(FIXTURE))
    assert snap["ok"] and snap["state"]["status"] == "consensus"
    kinds = {e["kind"] for i in snap["state"]["issues"] for e in i["thread"]}
    assert {"raise", "insist", "reopen", "rebut", "clarify", "answer", "accept", "fix",
            "confirm", "withdraw", "defer", "deadlock", "human_decision"} <= kinds
    assert {i["severity"] for i in snap["state"]["issues"]} == {"blocker", "major", "minor", "nit"}


def test_every_event_kind_has_a_move():
    src = (ROOT / "src" / "review_room" / "rules.py").read_text(encoding="utf-8")
    kinds = set(re.findall(r'_entry\([^,]+,\s*"(\w+)"', src))
    kinds |= {"accept", "rebut", "clarify", "withdraw", "insist", "answer", "confirm", "reopen"}  # ghi qua biến action
    kinds |= {"version", "approve"}  # sự kiện do UI dựng từ versions/approvals
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    kinds |= {e["kind"] for i in fixture["issues"] for e in i["thread"]}
    missing = kinds - _moves()
    assert not missing, f"thiếu chiêu cho: {sorted(missing)}"


def test_index_html_has_no_control_chars():
    # Ký tự điều khiển lọt vào regex JS (vd \x00 bị ghi thành byte thật) làm cả trang không chạy,
    # mà node --check không bắt được vì regex chỉ biên dịch lúc chạy.
    html = (ROOT / "src" / "review_room" / "ui_static" / "index.html").read_text(encoding="utf-8")
    bad = [(i, hex(ord(ch))) for i, ch in enumerate(html) if ord(ch) < 32 and ch not in "\n\r\t"]
    assert not bad, f"ký tự điều khiển ở vị trí {bad[:5]}"
