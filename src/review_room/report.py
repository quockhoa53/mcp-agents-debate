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
    prof = state.get("profile") or {}
    if prof:
        a(f"- **Lĩnh vực:** {prof.get('label', prof.get('name'))} (profile `{prof.get('name')}`)")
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


# ------------------------------------------------------------------ tài liệu kết quả

VERIFY_NEXT = {
    "implementation": "Hiện thực theo bản v{v}, chạy test thật, rồi mở phiên nghiệm thu để critic đọc code thật trong repo (skill /debate mục 5A).",
    "final_check": "Nếu bản v{v} còn là dàn ý/bản nháp: viết bản hoàn chỉnh rồi mở phiên kiểm tra trước khi đăng (skill /debate mục 5B). Nếu v{v} đã là bản cuối thì bỏ qua bước này.",
    "none": "Bản v{v} là sản phẩm cuối của phiên này. Nếu còn phải viết code hay content theo nó, mở phiên mới với profile tương ứng.",
}


def _last(issue: dict, kind: str) -> dict | None:
    return next((e for e in reversed(issue["thread"]) if e["kind"] == kind), None)


def _quote(text: str, limit: int = 260) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= limit else t[: limit - 1] + "…"


def render_outcome(state: dict) -> str:
    """Tài liệu ngắn "trận này đạt được gì", dựng hoàn toàn từ trạng thái phiên.

    Không tự viết thêm nhận định: mọi câu ở phần dữ kiện đều trỏ về issue, phiên bản
    hoặc lời duyệt. Phần "Đề xuất bổ sung" (nếu agent gửi qua export_report) được
    in tách riêng và ghi rõ là ý kiến chưa kiểm chứng.
    """
    roles = state["roles"]
    author, critic = roles["author"], roles["critic"]
    vs = state["versions"]
    lv = len(vs)
    issues = state["issues"]
    status = state["status"]
    criteria = state.get("acceptance_criteria") or []
    approvals = state["approvals"]
    fixed = [i for i in issues if i["status"] == "resolved" and i.get("resolved_by") != "human"]
    held = [i for i in issues if i["status"] == "withdrawn" and i.get("resolved_by") != "human"]
    by_human = [i for i in issues if i.get("resolved_by") == "human"]
    deferred = [i for i in issues if i["status"] == "deferred"]
    hanging = [i for i in issues if i["status"] in BLOCKING]
    approved = [a for a, x in approvals.items() if x and x["v"] == lv]
    not_approved = [a for a in (author, critic) if a not in approved]
    heavy_fixed = [i for i in fixed if i["severity"] in ("blocker", "major")]
    verification = ((state.get("profile") or {}).get("verification") or {}).get("kind", "implementation")

    lines: list[str] = []
    a = lines.append
    title = state["task"].strip().splitlines()[0] if state["task"].strip() else "(không có đề bài)"
    a(f"# Kết quả trận debate: {_quote(title, 120)}")
    a("")
    a(f"Phiên `{state['session_id']}` · author `{author}`, critic `{critic}` · tạo lúc {state.get('created_at', '')}")
    a("")
    a("> Tài liệu này dựng tự động từ trạng thái phiên. Mỗi ý trỏ về issue (I…), phiên bản (v…) hoặc lời duyệt; "
      "không có nhận định nào được thêm vào ngoài dữ liệu đó. Nhật ký đầy đủ nằm trong `report-"
      f"{state['session_id']}.md`.")
    a("")

    # ---- kết luận
    a("## 1. Kết luận")
    a("")
    if status == "consensus":
        msg = f"**Đồng thuận ở v{lv}** sau {lv} phiên bản: cả {author} và {critic} cùng duyệt bản cuối."
        if deferred:
            msg += f" Duyệt **kèm {len(deferred)} điểm tồn đọng** chưa sửa (mục 3)."
        a(msg)
    elif status == "escalated":
        a(f"**Chưa xong, đang chờ người dùng phân xử** {', '.join(i['id'] for i in hanging) or ''}. Bản mới nhất là v{lv}.")
    elif status == "aborted":
        a(f"**Trận đã dừng trước khi đồng thuận.** Lý do: {state.get('finished_reason') or 'không ghi'}. Bản mới nhất là v{lv}.")
    else:
        a(f"**Trận còn đang diễn ra.** Tài liệu này là ảnh chụp giữa chừng, ở v{lv}.")
    a("")
    a(f"- Issue: **{len(issues)}** tổng · {len(fixed)} đã sửa · {len(held)} critic rút lại · {len(by_human)} trọng tài quyết · "
      f"{len(deferred)} tồn đọng · {len(hanging)} còn treo.")
    if heavy_fixed:
        heavy = ", ".join(i["id"] + " (" + i["severity"] + ")" for i in heavy_fixed)
        a(f"- Lỗi nặng (blocker/major) đã sửa: {heavy}.")
    if criteria:
        cap = next((approvals[x] for x in (critic, author) if approvals.get(x) and approvals[x].get("criteria_checks") and approvals[x]["v"] == lv), None)
        if cap:
            ok = sum(1 for c in cap["criteria_checks"] if c["passed"])
            a(f"- Tiêu chí chấp nhận: **{ok}/{len(criteria)} đạt** theo lời duyệt v{lv} (mục 2.5).")
        else:
            a(f"- Tiêu chí chấp nhận: {len(criteria)} tiêu chí, **chưa được đánh giá** ở bản mới nhất.")
    a("")

    # ---- đạt được
    a("## 2. Đạt được gì")
    a("")
    a("### 2.1. Sản phẩm")
    a("")
    if vs:
        last = vs[-1]
        words = len(last["content"].split())
        a(f"- Bản cuối: **v{lv}** của {last['by']} ({words} từ), lúc {last['ts']}. Toàn văn ở báo cáo đầy đủ hoặc tab Phiên bản trên đấu trường.")
        for v in vs[1:]:
            a(f"- v{v['v']}: {_quote(v['change_summary'], 220)}")
    else:
        a("- Chưa có phiên bản nào.")
    a("")
    a("### 2.2. Lỗi được phát hiện và đã sửa")
    a("")
    if fixed:
        for i in fixed:
            fx, cf = _last(i, "fix"), _last(i, "confirm")
            a(f"- **{i['id']}** · {i['severity']} · nêu ở v{i['opened_on_version']}, sửa ở v{i.get('fixed_in_version', '?')}: {_quote(i['text'], 220)}")
            if fx and fx["content"]:
                a(f"  - Đã sửa: {_quote(fx['content'])}")
            if cf and cf["content"]:
                a(f"  - Critic xác nhận: {_quote(cf['content'], 180)}")
    else:
        a("Không có lỗi nào được sửa qua debate.")
    a("")
    a("### 2.3. Lập luận của tác giả được giữ (critic rút lại)")
    a("")
    if held:
        for i in held:
            rb, wd = _last(i, "rebut"), _last(i, "withdraw")
            a(f"- **{i['id']}** · {i['severity']}: {_quote(i['text'], 200)}")
            if rb:
                a(f"  - Tác giả bác bỏ: {_quote(rb['content'], 220)}")
            if wd and wd["content"]:
                a(f"  - Critic rút vì: {_quote(wd['content'], 180)}")
    else:
        a("Không có.")
    a("")
    if by_human or state["human_decisions"]:
        a("### 2.4. Do trọng tài (người dùng) quyết")
        a("")
        for d in state["human_decisions"]:
            a(f"- **{d['issue_id']}**: {d['decision']}" + (f" — {d['note']}" if d.get("note") else "") + (" (yêu cầu tác giả sửa)" if d.get("requires_change") else ""))
        a("")
    a("### 2.5. Tiêu chí chấp nhận")
    a("")
    if not criteria:
        a("Phiên **không đặt tiêu chí chấp nhận**: \"đồng thuận\" ở đây nghĩa là hai bên hết phản đối, không phải đã đạt một chuẩn đo được định trước.")
    else:
        checks: dict[int, dict] = {}
        for who in (author, critic):
            x = approvals.get(who)
            if x and x["v"] == lv:
                for c in x.get("criteria_checks", []):
                    checks.setdefault(c["criterion"], {**c, "by": who})
        a("| # | Tiêu chí | Kết quả | Bằng chứng (do agent tự ghi) |")
        a("|---|---|---|---|")
        for n, c in enumerate(criteria, 1):
            ck = checks.get(n)
            res = ("Đạt" if ck["passed"] else "CHƯA ĐẠT") + f" ({ck['by']})" if ck else "Chưa đánh giá"
            a(f"| {n} | {_cell(c, 140)} | {res} | {_cell(ck['evidence'], 200) if ck else '—'} |")
    a("")

    # ---- chưa đạt
    a("## 3. Chưa đạt / còn lại")
    a("")
    rest = False
    for i in deferred:
        rest = True
        a(f"- **{i['id']}** · {i['severity']} · tồn đọng (duyệt cho qua, chưa sửa): {_quote(i['text'], 220)}")
    for i in hanging:
        rest = True
        a(f"- **{i['id']}** · {i['severity']} · còn treo ({i['status']}): {_quote(i['text'], 220)}")
    if not_approved and status != "consensus" and vs:
        rest = True
        a(f"- Chưa duyệt v{lv}: {', '.join(not_approved)}.")
    if not rest:
        a("Không còn điểm nào treo hay tồn đọng trong phạm vi debate.")
    a("")

    # ---- độ tin cậy
    a("## 4. Độ tin cậy: đọc kết quả này thế nào")
    a("")
    a("- Đồng thuận giữa hai AI là đồng ý **về lập luận trên văn bản**. Nó không thay cho kiểm chứng ngoài đời (chạy code, test, số liệu thật, người có thẩm quyền duyệt).")
    if criteria:
        a("- Bằng chứng ở bảng tiêu chí do agent tự ghi; hệ thống chỉ kiểm có đủ và không rỗng, **không xác minh** nội dung bằng chứng là đúng.")
    if not issues:
        a("- Critic **không nêu issue nào**. Có thể bản đã tốt, cũng có thể critic soi chưa kỹ; phiên này không đủ dữ liệu để phân biệt.")
    else:
        if all(i["severity"] in ("minor", "nit") for i in issues):
            a("- Mọi issue đều ở mức minor/nit: debate không tìm ra lỗi nặng nào.")
        if len(held) * 2 > len(issues):
            a(f"- Critic rút lại {len(held)}/{len(issues)} issue: tỉ lệ bắt bẻ sai cao, nên xem lại các issue còn lại với con mắt hoài nghi tương tự.")
        if by_human:
            a(f"- {', '.join(i['id'] for i in by_human)} do trọng tài chốt, **không phải** hai bên tự thuyết phục được nhau.")
        late = [i["id"] for i in issues if i.get("opened_on_version", 1) >= 2]
        if lv >= 2 and not late:
            a("- Không có issue mới nào được nêu ở v2 trở đi: critic có thể chỉ đối chiếu danh sách cũ thay vì soi phần vừa sửa.")
    if state.get("rounds_exhausted"):
        a(f"- Phiên đã **hết số vòng** ({state['settings']['max_review_rounds']}); có thể còn điểm chưa được bàn tới nơi.")
    if not state.get("critic_brief"):
        a("- Critic không nộp brief độc lập trước khi đọc v1, nên góc nhìn của critic có thể bị bản v1 dẫn dắt.")
    a("")

    # ---- đề xuất suy từ dữ liệu
    a("## 5. Đề xuất bước tiếp (suy ra từ dữ liệu phiên)")
    a("")
    recs: list[str] = []
    for i in hanging:
        recs.append(f"Chốt **{i['id']}** ({i['status']}) trước khi dùng bản này: {_quote(i['text'], 140)}")
    for i in deferred:
        recs.append(f"Lên lịch sửa **{i['id']}** ({i['severity']}, đang tồn đọng): {_quote(i['text'], 140)}")
    if status == "consensus" and vs:
        recs.append(VERIFY_NEXT.get(verification, VERIFY_NEXT["implementation"]).format(v=lv))
    if not criteria:
        recs.append("Lần sau đặt 2–5 tiêu chí chấp nhận đo được ngay khi mở phiên, để \"xong\" có nghĩa cụ thể.")
    if not issues:
        recs.append("Kiểm độ kỹ của critic bằng `scripts/bench.py` (bài kiểm cài lỗi) trước khi tin vào một trận không có issue nào.")
    if by_human:
        recs.append("Ghi lý do các quyết định của trọng tài vào tài liệu dự án, để lần sau không phải cãi lại từ đầu.")
    if status == "aborted":
        recs.append("Nếu vẫn cần kết quả: mở phiên mới từ bản v" + str(lv) + " và nêu rõ phần còn thiếu ở đề bài.")
    for n, r in enumerate(recs, 1):
        a(f"{n}. {r}")
    if not recs:
        a("Không có đề xuất nào suy ra được từ dữ liệu.")
    a("")

    rec = state.get("recommendations")
    a("## 6. Đề xuất bổ sung của agent")
    a("")
    if rec and rec.get("text"):
        a(f"> **Ý kiến của `{rec.get('by', '?')}`, chưa kiểm chứng**, gửi lúc {rec.get('ts', '')}. Phần này không suy ra từ dữ liệu phiên mà là nhận định của agent; cân nhắc trước khi làm theo.")
        a("")
        a(rec["text"].strip())
    else:
        a("Chưa có. Agent có thể gửi qua `export_report(recommendations=...)`.")
    a("")
    return "\n".join(lines)
