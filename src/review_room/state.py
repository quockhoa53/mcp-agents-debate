"""Lưu trạng thái phiên vào một file JSON dùng chung, có khóa file.

Hai ứng dụng (Claude Code, Antigravity) mỗi bên spawn một tiến trình server
riêng, nên mọi thao tác đọc-sửa-ghi đều đi qua `filelock` và ghi nguyên tử
(ghi file tạm cùng thư mục, rồi `os.replace`).
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from filelock import FileLock

DEFAULT_PATH = Path.home() / ".review-room" / "session.json"
LOCK_TIMEOUT = 15


class StateCorrupt(Exception):
    pass


def state_path() -> Path:
    raw = os.environ.get("REVIEW_ROOM_FILE")
    p = Path(raw).expanduser() if raw else DEFAULT_PATH
    return p.resolve()


class Tx:
    def __init__(self, state: dict | None):
        self.state = state


class StateStore:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path).expanduser().resolve() if path else state_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = FileLock(str(self.path) + ".lock", timeout=LOCK_TIMEOUT)

    @property
    def dir(self) -> Path:
        return self.path.parent

    def _load(self) -> dict | None:
        if not self.path.exists():
            return None
        text = self.path.read_text(encoding="utf-8")
        if not text.strip():
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise StateCorrupt(f"File trạng thái {self.path} hỏng JSON: {e}") from e

    def _write(self, state: dict) -> None:
        data = json.dumps(state, ensure_ascii=False, indent=2)
        fd, tmp = tempfile.mkstemp(prefix=".session-", suffix=".tmp", dir=str(self.dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            # Windows: os.replace có thể lỗi tạm thời nếu tiến trình khác
            # (antivirus, trình đọc) đang mở file đích. Thử lại vài lần.
            for attempt in range(20):
                try:
                    os.replace(tmp, self.path)
                    break
                except PermissionError:
                    if attempt == 19:
                        raise
                    time.sleep(0.05)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def read(self) -> dict | None:
        with self.lock:
            return self._load()

    @contextmanager
    def transaction(self) -> Iterator[Tx]:
        """Đọc-sửa-ghi dưới khóa. Có exception thì không ghi gì."""
        with self.lock:
            tx = Tx(self._load())
            before = json.dumps(tx.state, sort_keys=True, ensure_ascii=False)
            yield tx
            if tx.state is not None and json.dumps(tx.state, sort_keys=True, ensure_ascii=False) != before:
                self._write(tx.state)

    def archive_current(self) -> Path | None:
        """Chép phiên hiện tại vào archive/ (gọi khi đang giữ khóa)."""
        if not self.path.exists():
            return None
        current = self._load()
        sid = (current or {}).get("session_id", "unknown")
        arch = self.dir / "archive"
        arch.mkdir(exist_ok=True)
        dest = arch / f"session-{time.strftime('%Y%m%d-%H%M%S')}-{sid[:8]}.json"
        shutil.copy2(self.path, dest)
        return dest
