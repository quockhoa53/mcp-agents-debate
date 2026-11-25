"""Số liệu chẩn đoán một phiên (thuần, chỉ đọc dict trạng thái).

Đây là số liệu MÔ TẢ cho người dùng xem trong báo cáo và scripts/metrics.py.
Không đặt "vùng mục tiêu" và không bao giờ đưa vào get_state hay prompt của
agent: đặt chỉ tiêu cho số issue hay số lần bác bỏ sẽ khuyến khích bịa phản biện.
Đo "critic có kỹ không" bằng bài kiểm cài lỗi (scripts/bench.py), không bằng các số này.
"""

from __future__ import annotations

from datetime import datetime


def _ts(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def _ratio(n: int, d: int) -> str:
    return f"{n}/{d}" + (f" ({round(100 * n / d)}%)" if d else "")


def session_metrics(state: dict) -> dict:
    issues = state.get("issues", [])
    n = len(issues)
    kinds = lambda i: [e["kind"] for e in i["thread"]]  # noqa: E731
    late = [i["id"] for i in issues if i.get("opened_on_version", 1) >= 2]
    reopened = [i["id"] for i in issues if "reopen" in kinds(i)]
    stamps = [_ts(state.get("created_at"))]
    stamps += [_ts(v["ts"]) for v in state.get("versions", [])]
    stamps += [_ts(e["ts"]) for i in issues for e in i["thread"]]
    stamps += [_ts(a["ts"]) for a in state.get("approvals", {}).values() if a]
    stamps = [t for t in stamps if t]
    minutes = round((max(stamps) - min(stamps)).total_seconds() / 60, 1) if len(stamps) > 1 else 0.0
    return {
        "issues": n,
        "late_issues": late,  # issue mới nêu ở v2 trở đi
        "reopened": reopened,
        "rebutted": sum(1 for i in issues if "rebut" in kinds(i)),
        "withdrawn": sum(1 for i in issues if i["status"] == "withdrawn"),
        "nit": sum(1 for i in issues if i["severity"] == "nit"),
        "deadlocked": sum(1 for i in issues if "deadlock" in kinds(i)),
        "deferred": sum(1 for i in issues if i["status"] == "deferred"),
        "versions": len(state.get("versions", [])),
        "reviews": len(state.get("reviews", [])),
        "minutes": minutes,
    }


def metrics_rows(state: dict) -> list[tuple[str, str, str]]:
    m = session_metrics(state)
    n = m["issues"]
    return [
        ("Lỗi bắt được ở v2 trở đi", f"{len(m['late_issues'])} issue mới, {len(m['reopened'])} lần mở lại",
         "Critic có soi phần vừa sửa không, hay chỉ đối chiếu danh sách cũ"),
        ("Issue bị bác bỏ ít nhất một lần", _ratio(m["rebutted"], n), "Có trao đổi hai chiều hay chỉ một chiều. 0 không phải là xấu nếu issue đều đúng"),
        ("Issue critic rút lại", _ratio(m["withdrawn"], n), "Cao bất thường: critic hay bắt bẻ sai"),
        ("Issue mức nit", _ratio(m["nit"], n), "Cao bất thường: bắt bẻ vụn"),
        ("Issue từng bế tắc", _ratio(m["deadlocked"], n), "Tăng vọt: luật hoặc prompt đang gây cãi cố"),
        ("Issue để tồn đọng", _ratio(m["deferred"], n), "Minor/nit được ghi nhận minh bạch thay vì giấu trong lời duyệt"),
        ("Chi phí", f"{m['versions']} phiên bản, {m['reviews']} lượt review, {m['minutes']} phút", "Theo dõi thời gian và số lượt agy"),
    ]
