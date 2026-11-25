"""Thống kê số liệu chẩn đoán qua các phiên đã lưu (chỉ đọc).

    python scripts/metrics.py [--dir ~/.review-room]

Đọc session.json hiện tại và mọi file trong archive/, in mỗi phiên một dòng.
Đây là số liệu mô tả để theo dõi xu hướng, không phải chỉ tiêu.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from review_room.metrics import session_metrics  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", type=Path, default=Path.home() / ".review-room")
    args = ap.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    files = sorted((args.dir / "archive").glob("*.json")) + [args.dir / "session.json"]
    print("| Phiên | Vai (A/C) | Trạng thái | Issue | Mới ở v2+ | Mở lại | Bị bác bỏ | Rút | Nit | Bế tắc | Tồn đọng | Bản | Phút |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for f in files:
        try:
            s = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not s:
            continue
        m = session_metrics(s)
        roles = f"{s['roles']['author']}/{s['roles']['critic']}"
        print(
            f"| {s['session_id'][:8]} | {roles} | {s['status']} | {m['issues']} | {len(m['late_issues'])} | {len(m['reopened'])} "
            f"| {m['rebutted']} | {m['withdrawn']} | {m['nit']} | {m['deadlocked']} | {m['deferred']} | {m['versions']} | {m['minutes']} |"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
