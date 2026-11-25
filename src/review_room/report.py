"""Dựng báo cáo markdown cuối phiên (thuần, không đụng file)."""

from __future__ import annotations

from .metrics import metrics_rows
from .rules import BLOCKING, exchanges

STATUS_VI = {
    "active": "đang làm việc",
    "consensus": "ĐÃ ĐỒNG THUẬN",
    "escalated": "chuyển người dùng quyết (escalated)",
    "aborted": "đã dừng sớm",
}


def _cell(text: str, limit: int = 160) -> str:
    t = " ".join((text or "").split()).replace("|", "\\|")
    return t if len(t) <= limit else t[: limit - 1] + "…"


def resolution(state: dict, issue: dict) -> tuple[str, str]:
    """(cách giải quyết, ai nhường ai)."""
    author, critic = state["roles"]["author"], state["roles"]["critic"]
    kinds = [e["kind"] for e in issue["thread"]]
    st = issue["status"]
    human = [d for d in state["human_decisions"] if d["issue_id"] == issue["id"]]
    if human and (st == "resolved" and issue.get("resolved_by") == "human"):
        d = human[-1]
        return f"Người dùng quyết: {d['decision']}" + (f" ({d['note']})" if d["note"] else ""), "người dùng phân xử"
    if st == "resolved":
        how = f"Author chấp nhận, sửa ở v{issue.get('fixed_in_version', '?')}, critic xác nhận."
        if human:
            how = f"Người dùng quyết '{human[-1]['decision']}', author sửa ở v{issue.get('fixed_in_version', '?')}, critic xác nhận."
        return how, f"author ({author}) nhường critic"
    if st == "withdrawn":
        rebuts = [e for e in issue["thread"] if e["kind"] == "rebut"]
        reason = next((e["content"] for e in reversed(issue["thread"]) if e["kind"] == "withdraw" and e["content"]), "")
        how = "Critic rút lại"
        if rebuts:
            how += f" sau khi author bác bỏ: \"{_cell(rebuts[-1]['content'], 120)}\""
        if reason:
            how += f". Lý do rút: {_cell(reason, 100)}"
        return how, f"critic ({critic}) nhường author"
    if st == "deferred":
        return "Critic duyệt kèm tồn đọng (chưa sửa).", "tồn đọng"
    if st == "deadlocked":
        return f"Deadlock sau {exchanges(issue)} lượt qua lại, chưa có quyết định.", "chưa phân xử"
    return f"Còn treo ở trạng thái '{st}'. Chuỗi: {' → '.join(kinds)}", "chưa xong"


def render_markdown(state: dict) -> str:
    roles = state["roles"]
    lines: list[str] = []
    a = lines.append
    a(f"# Báo cáo phiên phản biện `{state['session_id']}`")
    a("")
    a(f"- **Trạng thái:** {STATUS_VI.get(state['status'], state['status'])}")
    if state.get("finished_reason"):
        a(f"- **Lý do kết thúc / treo:** {state['finished_reason']}")
    a(f"- **Vai trò:** author = `{roles['author']}`, critic = `{roles['critic']}`")
    a(f"- **Số phiên bản:** {len(state['versions'])} / tối đa {state['settings']['max_review_rounds']}")
    a(f"- **Tạo lúc:** {state.get('created_at', '')}")
    a("")
    a("## Nhiệm vụ")
    a("")
    a(state["task"])
    a("")

    criteria = state.get("acceptance_criteria") or []
    if criteria:
        a("## Tiêu chí chấp nhận")
        a("")
        for n, c in enumerate(criteria, 1):
            a(f"{n}. {c}")
        a("")

    brief = state.get("critic_brief")
    if brief:
        a(f"## Brief độc lập của critic (`{brief['by']}`, nộp trước khi đọc v1)")
        a("")
        a(f"- **Rủi ro trọng yếu:** {brief['key_risks']}")
        a(f"- **Hướng giải tự đề xuất:** {brief['proposed_approach']}")
        a("")

    a("## Duyệt")
    a("")
    for agent, ap in state["approvals"].items():
        if ap:
            extra = f" — chấp nhận kèm tồn đọng: {', '.join(ap['outstanding'])}" if ap.get("outstanding") else ""
            a(f"- **{agent}** duyệt v{ap['v']} lúc {ap['ts']}{extra}")
            # In nguyên văn: lưu ý ở cuối lời duyệt không được bị cắt mất.
            for line in (ap["rationale"] or "").splitlines() or [""]:
                a(f"  > {line}")
            for c in ap.get("criteria_checks", []):
                mark = "đạt" if c["passed"] else "CHƯA ĐẠT"
                a(f"  - Tiêu chí {c['criterion']}: {mark}. {c['evidence']}")
        else:
            a(f"- **{agent}**: chưa duyệt phiên bản mới nhất")
    a("")

    a("## Bảng issue")
    a("")
    a("| ID | Mức | Nêu ở | Trạng thái cuối | Cách giải quyết | Ai nhường | Lượt |")
    a("|---|---|---|---|---|---|---|")
    for i in state["issues"]:
        how, who = resolution(state, i)
        a(f"| {i['id']} | {i['severity']} | v{i['opened_on_version']} | {i['status']} | {_cell(how)} | {who} | {exchanges(i)} |")
    if not state["issues"]:
        a("| — | | | | Không có issue nào | | |")
    a("")

    outstanding = [i for i in state["issues"] if i["status"] == "deferred" or i["status"] in BLOCKING]
    a("## Điểm tồn đọng")
    a("")
    if outstanding:
        for i in outstanding:
            a(f"- **{i['id']}** ({i['severity']}, {i['status']}): {_cell(i['text'], 300)}")
    else:
        a("Không có.")
    a("")

    a("## Quyết định của người dùng")
    a("")
    if state["human_decisions"]:
        for d in state["human_decisions"]:
            change = " (yêu cầu author sửa)" if d.get("requires_change") else ""
            a(f"- **{d['issue_id']}** — {d['decision']}{change}. {d.get('note', '')} _({d['ts']})_")
    else:
        a("Không có.")
    a("")

    a("## Số liệu chẩn đoán phiên")
    a("")
    a("_Chỉ để bạn theo dõi, không phải chỉ tiêu. Đo độ kỹ của critic bằng `scripts/bench.py` (bài kiểm cài lỗi)._")
    a("")
    a("| Chỉ số | Giá trị | Đọc thế nào |")
    a("|---|---|---|")
    for name, val, note in metrics_rows(state):
        a(f"| {name} | {val} | {note} |")
    a("")

    a("## Chi tiết từng issue")
    for i in state["issues"]:
        a("")
        a(f"### {i['id']} · {i['severity']} · {i['status']}")
        a("")
        a(f"**Nội dung:** {i['text']}")
        if i.get("impact"):
            a("")
            a(f"**Hậu quả nếu giữ nguyên:** {i['impact']}")
        if i.get("suggestion"):
            a("")
            a(f"**Gợi ý:** {i['suggestion']}")
        a("")
        for e in i["thread"]:
            a(f"- `{e['ts']}` **{e['by']}** · _{e['kind']}_: {_cell(e['content'], 800)}")
    a("")

    a("## Lịch sử phiên bản")
    a("")
    a("| v | Bởi | Tóm tắt thay đổi | Lúc |")
    a("|---|---|---|---|")
    for v in state["versions"]:
        a(f"| v{v['v']} | {v['by']} | {_cell(v['change_summary'])} | {v['ts']} |")
    a("")

    a("## Phiên bản cuối")
    a("")
    if state["versions"]:
        last = state["versions"][-1]
        fence = "````" if "```" in last["content"] else "```"
        a(f"v{last['v']} (bởi {last['by']}):")
        a("")
        a(fence)
        a(last["content"])
        a(fence)
    else:
        a("Chưa có phiên bản nào.")
    a("")
    return "\n".join(lines)
