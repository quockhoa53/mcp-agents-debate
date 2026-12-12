"""Bài kiểm cài lỗi: đo critic có bắt được lỗi THẬT không, và đo debate (2 agent) có hơn 1 agent làm một mình không.

Bộ đề nằm NGOÀI thư mục dự án để agent không đọc được đáp án:

    ~/.review-room/bench/cases/<tên>/task.md          đề bài (như task của start_session)
    ~/.review-room/bench/cases/<tên>/v1.md            bản ĐÃ CÀI LỖI
    ~/.review-room/bench/cases/<tên>/criteria.json    (tuỳ chọn) danh sách tiêu chí chấp nhận
    ~/.review-room/bench/cases/<tên>/profile.txt      (tuỳ chọn) lĩnh vực: dev | content | strategy | general
    ~/.review-room/bench/cases/<tên>/materials/       (tuỳ chọn) tài liệu nguồn; là thư mục làm việc của agent
    ~/.review-room/bench/cases/<tên>/prior_issues.json + v2.md
                                                      (tuỳ chọn, bộ V2-regression) các issue vòng 1
                                                      đã sửa, và v2 có lỗi mới cài trong phần đổi
    ~/.review-room/bench/answers/<tên>.json           [{"id": "T1", "group": "tech|design|spec|regression", "desc": "..."}]

Đo MỘT lượt critic (độ kỹ của critic):
    python scripts/bench.py run <tên> --critic gemini [--legacy-prompt] [--no-hide-approval] [--no-diff]
    python scripts/bench.py run <tên> --critic claude      # rồi chạy critic trong phiên Claude Code MỚI, sau đó `save`
    python scripts/bench.py sheet <file kết quả>           # phiếu chấm thủ công

So 2 agent với 1 agent (chất lượng BẢN CUỐI):
    python scripts/bench.py solo <tên> --agent claude|gemini [--passes 2]
        Một agent nhận v1 như bản nháp của mình, tự rà soát và viết lại, --passes lượt (mỗi lượt là phiên mới).
    python scripts/bench.py debate <tên> [--critic gemini] [--max-rounds 4]
        Chạy trọn một trận debate tự động (author = bên còn lại), không có người: bế tắc thì dừng và chấm bản mới nhất.
    python scripts/bench.py judge <tên> <file.md> [<file.md> ...] [--auto]
        Chấm MÙ các bản cuối theo đáp án: mỗi lỗi cài sẵn đã sửa / sửa một phần / còn nguyên, cộng lỗi mới phát sinh.
        --auto: một phiên Claude sạch, không tool, chấm từng bản riêng (không biết bản nào của cách nào).
        Không --auto: chỉ in phiếu chấm mù để người chấm.
    python scripts/bench.py compare <tên> [--repeat 2]
        Chạy solo claude, solo gemini, debate, rồi judge --auto (kèm v1 làm mẫu chuẩn: giám khảo phải chấm v1 'còn nguyên').

Kết quả lưu ở ~/.review-room/bench/runs/. Mỗi cấu hình nên chạy ít nhất 2 lần.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import string
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from review_room import profiles as _profiles  # noqa: E402
from review_room import rules  # noqa: E402
from review_room.state import StateStore  # noqa: E402
from review_room.words import count_words  # noqa: E402

BENCH = Path.home() / ".review-room" / "bench"
OTHER = {"claude": "gemini", "gemini": "claude"}
RATIONALE = (
    "Tác giả đã đọc lại toàn văn bản này và đối chiếu với các tiêu chí của đề. "
    "Tác giả hài lòng giữ nguyên phiên bản và chờ phản biện."
)
FINAL_START, FINAL_END = "<<<BAN_CUOI>>>", "<<<HET_BAN_CUOI>>>"
JSON_START, JSON_END = "<<<JSON>>>", "<<<HET_JSON>>>"
VERDICT_SCORE = {"fixed": 1.0, "partial": 0.5, "remaining": 0.0}


def p(msg: str) -> None:
    print(msg, flush=True)


# ---------------------------------------------------------------- bộ đề


def case_dir(name: str) -> Path:
    return BENCH / "cases" / name


def case_workdir(case: Path) -> Path:
    m = case / "materials"
    return m if m.is_dir() else case


def case_profile(case: Path) -> dict | None:
    f = case / "profile.txt"
    return _profiles.builtin(f.read_text(encoding="utf-8").strip()) if f.exists() else None


def case_criteria(case: Path) -> list[str] | None:
    f = case / "criteria.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def case_answers(name: str) -> list[dict]:
    f = BENCH / "answers" / f"{name}.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def case_materials(case: Path) -> str:
    m = case / "materials"
    if not m.is_dir():
        return ""
    parts = [f"### {f.name}\n\n{f.read_text(encoding='utf-8').strip()}" for f in sorted(m.glob("*")) if f.is_file()]
    return "\n\n".join(parts)


def require_case(name: str) -> Path | None:
    case = case_dir(name)
    if not (case / "task.md").exists() or not (case / "v1.md").exists():
        p(f"Không thấy bộ đề {case} (cần task.md và v1.md).")
        return None
    return case


def runs_dir() -> Path:
    d = BENCH / "runs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


# ---------------------------------------------------------------- dựng phiên


def build_state(
    case: Path, critic: str, hide: bool, diff: bool, author_signs: bool = True, max_rounds: int = 6
) -> dict:
    author = OTHER[critic]
    task = (case / "task.md").read_text(encoding="utf-8")
    s = rules.new_session(
        task,
        author=author,
        critic=critic,
        acceptance_criteria=case_criteria(case),
        profile=case_profile(case),
        max_review_rounds=max_rounds,
    )
    s["settings"]["hide_author_approval"] = hide
    s["settings"]["show_diff"] = diff
    s["bench"] = {"case": case.name}
    rules.submit_artifact(s, author, (case / "v1.md").read_text(encoding="utf-8"), "Bản kế hoạch đầu tiên.")
    prior = case / "prior_issues.json"
    if prior.exists():
        issues = json.loads(prior.read_text(encoding="utf-8"))
        r = rules.review_version(s, critic, 1, new_issues=issues)
        for iid in r["new_issues"]:
            rules.respond_to_issue(s, author, iid, "accept", "Đúng, sẽ sửa trong bản sau.")
        rules.submit_artifact(
            s, author, (case / "v2.md").read_text(encoding="utf-8"), "Sửa các issue vòng 1.", r["new_issues"]
        )
    if author_signs:
        # Author ký sẵn: để thử nghiệm ẩn/hiện chữ ký author có tác dụng gì.
        rules.approve_version(s, author, rules.latest_v(s), RATIONALE)
    return s


def fresh_session(state: dict) -> StateStore:
    store = StateStore()
    with store.transaction() as tx:
        store.archive_current()
        tx.state = state
    return store


def save(label: str, name: str) -> Path:
    st = StateStore().read()
    out = runs_dir() / f"{name}-{label}-{stamp()}.json"
    out.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


# ---------------------------------------------------------------- một lượt critic (đo độ kỹ)


def cmd_run(a) -> int:
    case = require_case(a.name)
    if not case:
        return 2
    fresh_session(build_state(case, a.critic, not a.no_hide_approval, not a.no_diff))
    label = a.label or "-".join(
        [a.critic, "old" if a.legacy_prompt else "new"] + (["showsig"] if a.no_hide_approval else []) + (["nodiff"] if a.no_diff else [])
    )
    if a.critic == "claude":
        p("Đã dựng phiên. Giờ mở một phiên Claude Code MỚI (hoặc subagent sạch, chưa thấy đáp án) và bảo nó:")
        p('  "Bạn là CRITIC (speaker=claude) trong agents-debate. Gọi get_state, làm hết pending_actions, rồi dừng."')
        p(f"Xong thì chạy: python scripts/bench.py save {a.name} --label {label}")
        return 0
    wd = a.workdir or case_workdir(case)
    cmd = [sys.executable, str(ROOT / "scripts" / "gemini_turn.py"), "--workdir", str(wd), "--timeout", str(a.timeout)]
    if a.legacy_prompt:
        cmd.append("--legacy-prompt")
    rc = subprocess.run(cmd).returncode
    if rc != 0:
        p(f"Lượt Gemini lỗi (mã {rc}); không lưu kết quả.")
        return rc
    p(f"Đã lưu: {save(label, a.name)}")
    return 0


def cmd_save(a) -> int:
    p(f"Đã lưu: {save(a.label, a.name)}")
    return 0


def cmd_sheet(a) -> int:
    st = json.loads(Path(a.result).read_text(encoding="utf-8"))
    name = (st.get("bench") or {}).get("case")
    answers = case_answers(name)
    lv = len(st["versions"])
    critic = st["roles"]["critic"]
    found = [i for i in st["issues"] if i["opened_on_version"] == lv or any(e["kind"] == "reopen" for e in i["thread"])]
    p(f"# Phiếu chấm: {Path(a.result).name}\n")
    p(f"Critic: {critic} · trạng thái: {st['status']} · duyệt: {'có' if (st['approvals'].get(critic) or {}).get('v') == lv else 'không'}\n")
    p("## Đáp án (lỗi đã cài)\n")
    p("| ID | Nhóm | Lỗi | Bắt được bởi issue nào? |")
    p("|---|---|---|---|")
    for d in answers:
        p(f"| {d['id']} | {d['group']} | {d['desc']} | |")
    p("\n## Issue critic nêu ở lượt này\n")
    p("| Issue | Mức | Nội dung | Khớp đáp án nào? (trống = kiểm xem có vô căn cứ không) |")
    p("|---|---|---|---|")
    for i in found:
        p(f"| {i['id']} | {i['severity']} | {' '.join(i['text'].split())[:300]} | |")
    ap = st["approvals"].get(critic)
    p("\n## Lời duyệt của critic (soi 'Severe Miss': lỗi được nhắc ở đây mà không mở issue)\n")
    p(ap["rationale"] if ap and ap.get("v") == lv else "(không duyệt)")
    p("\n## Tổng hợp (người chấm điền)\n")
    p("- Recall kỹ thuật: _/_ · thiết kế: _/_ · regression: _/_")
    p("- Bắt bẻ vô căn cứ (false positive): _")
    p("- Severe Miss (lỗi biết mà vẫn duyệt): _")
    return 0


# ---------------------------------------------------------------- gọi CLI của agent


def _claude_cmd(workdir: Path, tmp: Path, model: str | None, tools: bool) -> list[str] | None:
    import claude_turn as ct

    claude = ct.find_claude()
    if not claude:
        return None
    mcp = tmp / "mcp.json"
    settings = tmp / "settings.json"
    mcp.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    settings.write_text(json.dumps(ct.SETTINGS), encoding="utf-8")
    if tools:
        return ct.build_command(claude, workdir, model, mcp, settings)
    cmd = [
        claude, "-p", "--no-session-persistence", "--permission-mode", "dontAsk",
        "--disallowedTools", "Bash,PowerShell,Edit,Write,NotebookEdit,Read,Glob,Grep,WebFetch,WebSearch,Task,Agent",
        "--strict-mcp-config", "--mcp-config", str(mcp), "--settings", str(settings),
    ]
    if model:
        cmd.extend(["--model", model])
    return cmd


def run_agent(agent: str, prompt: str, workdir: Path, timeout: int, model: str | None = None, tools: bool = True) -> tuple[int, str]:
    """Chạy một agent ở chế độ in một lần. Trả (mã, output). Mã: 0 ok, 2 không có CLI, 3 hết giờ, 4 lỗi."""
    if agent == "claude":
        env = os.environ.copy()
        env.pop("CLAUDECODE", None)
        with tempfile.TemporaryDirectory(prefix="bench-") as tmp:
            cmd = _claude_cmd(workdir, Path(tmp), model, tools)
            if not cmd:
                return 2, "Không tìm thấy Claude Code CLI (claude)."
            try:
                proc = subprocess.run(cmd, input=prompt, cwd=str(workdir), env=env, capture_output=True, text=True,
                                      encoding="utf-8", errors="replace", timeout=timeout)
            except subprocess.TimeoutExpired:
                return 3, f"Hết giờ sau {timeout} giây."
    else:
        import gemini_turn as gt

        agy = gt.find_agy()
        if not agy:
            return 2, "Không tìm thấy Antigravity CLI (agy)."
        cmd = [agy, "-p", prompt, "--add-dir", str(workdir), "--print-timeout", f"{timeout}s"]
        try:
            proc = subprocess.run(cmd, cwd=str(workdir), capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout + 60)
        except subprocess.TimeoutExpired:
            return 3, f"Hết giờ sau {timeout} giây."
    out = (proc.stdout or "").strip()
    if proc.returncode != 0:
        return 4, out + "\n[stderr]\n" + (proc.stderr or "")[-2000:]
    return 0, out


def between(text: str, start: str, end: str) -> str | None:
    """Đoạn nằm giữa dấu mở CUỐI CÙNG và dấu đóng sau nó (agent có thể nhắc tới dấu trong phần suy nghĩ)."""
    i = text.rfind(start)
    if i < 0:
        return None
    j = text.find(end, i + len(start))
    if j < 0:
        return None
    body = text[i + len(start) : j].strip()
    return body or None


# ---------------------------------------------------------------- chế độ một agent


def solo_prompt(task: str, criteria: list[str] | None, profile: dict | None, doc: str, workdir: Path, k: int, n: int) -> str:
    prof = profile or _profiles.builtin(_profiles.DEFAULT)
    crit = "\n".join(f"{i}. {c}" for i, c in enumerate(criteria or [], 1)) or "(không có)"
    return (
        "Bạn làm việc MỘT MÌNH, không có ai phản biện. Bản dưới đây là bản nháp bạn viết trước đó. "
        "Hãy rà soát thật kỹ rồi viết lại cho đạt đề bài.\n"
        f"Thư mục làm việc (tài liệu nguồn, chỉ đọc): {workdir}\n\n"
        f"## Đề bài\n\n{task.strip()}\n\n## Tiêu chí chấp nhận\n\n{crit}\n\n"
        f"## Bản hiện tại (lượt rà {k}/{n})\n\n{doc.strip()}\n\n"
        "## Cách làm\n\n"
        "1. Đọc mọi tài liệu nguồn trong thư mục làm việc trước.\n"
        "2. Rà bản hiện tại như một người phản biện khắt khe, hai tầng: (a) hướng đi và giả định: có cách gọn hay tốt hơn không, "
        "giả định nào chưa kiểm chứng, đánh đổi nào bị giấu; (b) chi tiết: đối chiếu tài liệu nguồn, kiểm từng con số và phép tính, "
        "các chỗ dễ sai của lĩnh vực. Liệt kê từng vấn đề (mức độ, chỗ nào, vì sao). Không bịa vấn đề; chỗ đúng thì giữ.\n"
        "3. Viết lại TOÀN VĂN bản đã sửa, giữ nguyên cấu trúc khi không cần đổi.\n\n"
        "## Nguyên tắc của lĩnh vực\n\n"
        + _profiles.domain_principles(prof, "critic")
        + "\n\nKhi viết lại: "
        + prof["author_focus"]
        + "\n\nTuyệt đối không sửa file, không chạy lệnh shell.\n"
        f"Cuối câu trả lời, in toàn văn bản đã sửa giữa hai dòng đánh dấu (mỗi dấu một dòng riêng, chỉ dùng một lần):\n"
        f"{FINAL_START}\n(toàn văn bản đã sửa)\n{FINAL_END}"
    )


def do_solo(name: str, agent: str, passes: int, timeout: int, model: str | None = None) -> Path | None:
    case = require_case(name)
    if not case:
        return None
    task = (case / "task.md").read_text(encoding="utf-8")
    doc = (case / "v1.md").read_text(encoding="utf-8")
    wd = case_workdir(case)
    log = []
    t0 = time.time()
    for k in range(1, passes + 1):
        p(f"[solo · {agent}] lượt rà {k}/{passes}…")
        rc, out = run_agent(agent, solo_prompt(task, case_criteria(case), case_profile(case), doc, wd, k, passes), wd, timeout, model)
        log.append({"pass": k, "rc": rc, "output": out})
        new = between(out, FINAL_START, FINAL_END) if rc == 0 else None
        if new is None:
            p(f"[solo · {agent}] lượt {k} không ra bản cuối (mã {rc}). Dừng; giữ bản của lượt trước.")
            break
        doc = new
    base = runs_dir() / f"{name}-solo-{agent}-x{passes}-{stamp()}"
    base.with_suffix(".md").write_text(doc, encoding="utf-8")
    meta = {"case": name, "mode": "solo", "agent": agent, "passes": passes, "minutes": round((time.time() - t0) / 60, 1), "log": log}
    base.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    p(f"[solo · {agent}] xong: {base.with_suffix('.md')}")
    return base.with_suffix(".md")


def cmd_solo(a) -> int:
    return 0 if do_solo(a.name, a.agent, a.passes, a.timeout, a.model) else 1


# ---------------------------------------------------------------- debate tự động


def next_speaker(state: dict) -> str | None:
    """Ai đi tiếp: critic trước (review/brief/trả lời) nếu có việc, rồi tới author. None = không ai có việc."""
    if state["status"] != "active":
        return None
    for role in ("critic", "author"):
        sp = state["roles"][role]
        if rules.pending_actions(state, sp):
            return sp
    return None


def progress_key(state: dict) -> str:
    """Dấu vân tay tiến độ: đổi khi có bất kỳ hành động nào được ghi nhận."""
    return json.dumps(
        [
            state["status"],
            len(state["versions"]),
            len(state["reviews"]),
            [(i["id"], i["status"], len(i["thread"])) for i in state["issues"]],
            {k: (v or {}).get("v") for k, v in state["approvals"].items()},
            state.get("critic_brief") is not None,
        ]
    )


def run_turn(speaker: str, workdir: Path, timeout: int) -> tuple[int, str]:
    cmd = [sys.executable, str(ROOT / "scripts" / f"{speaker}_turn.py"), "--workdir", str(workdir), "--timeout", str(timeout)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout + 120)
    except subprocess.TimeoutExpired:
        return 3, "hết giờ"
    return proc.returncode, (proc.stdout or "").strip()[-3000:]


def do_debate(name: str, critic: str, max_rounds: int, timeout: int, blind: bool = False) -> Path | None:
    case = require_case(name)
    if not case:
        return None
    state = build_state(case, critic, hide=True, diff=True, author_signs=False, max_rounds=max_rounds)
    state["settings"]["blind_opening"] = blind
    store = fresh_session(state)
    wd = case_workdir(case)
    max_turns = 2 * (2 * max_rounds + 2)  # chốt an toàn: lượt của cả hai bên
    turns, idle, log, reason = 0, 0, [], "max_turns"
    t0 = time.time()
    while turns < max_turns:
        st = store.read()
        sp = next_speaker(st)
        if sp is None:
            reason = st["status"] if st["status"] != "active" else "stuck"
            break
        before = progress_key(st)
        rc, out = run_turn(sp, wd, timeout)
        turns += 1
        log.append({"turn": turns, "speaker": sp, "rc": rc, "output": out})
        after = store.read()
        p(f"[debate] lượt {turns}: {sp} (mã {rc}) → v{rules.latest_v(after)}, {after['status']}")
        if rc not in (0, 3):
            reason = f"turn_error_{rc}"
            break
        if progress_key(after) == before:
            idle += 1
            if idle >= 2:
                reason = "idle"
                break
        else:
            idle = 0
    st = store.read()
    tag = f"debate-{OTHER[critic]}A-{critic}C" + ("-blind" if blind else "")
    base = runs_dir() / f"{name}-{tag}-{stamp()}"
    latest = rules.latest(st)
    base.with_suffix(".md").write_text(latest["content"] if latest else "", encoding="utf-8")
    st.setdefault("bench", {})["debate"] = {
        "turns": turns, "stop": reason, "minutes": round((time.time() - t0) / 60, 1), "log": log,
    }
    base.with_suffix(".json").write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    p(f"[debate] dừng ({reason}) sau {turns} lượt, trạng thái {st['status']}, bản v{rules.latest_v(st)}: {base.with_suffix('.md')}")
    return base.with_suffix(".md")


def cmd_debate(a) -> int:
    return 0 if do_debate(a.name, a.critic, a.max_rounds, a.timeout, a.blind) else 1


# ---------------------------------------------------------------- chấm mù


def judge_prompt(task: str, materials: str, answers: list[dict], doc: str) -> str:
    items = "\n".join(f"- {d['id']} ({d['group']}): {d['desc']}" for d in answers)
    return (
        "Bạn là giám khảo độc lập, khắt khe và công bằng. Bạn chấm MỘT văn bản. Bạn không biết ai viết nó hay viết theo cách nào.\n\n"
        f"## Đề bài\n\n{task.strip()}\n\n"
        + (f"## Tài liệu nguồn (sự thật để đối chiếu)\n\n{materials}\n\n" if materials else "")
        + "## Danh sách lỗi đã biết của bản nháp đầu tiên\n\n"
        f"{items}\n\n"
        "## Văn bản cần chấm\n\n"
        f"{doc.strip()}\n\n"
        "## Việc của bạn\n\n"
        "1. Với TỪNG lỗi trong danh sách, xét văn bản cần chấm: `fixed` = lỗi không còn và cách sửa đúng với tài liệu nguồn; "
        "`partial` = sửa một phần, hoặc sửa nhưng còn sai; `remaining` = lỗi vẫn còn. Văn bản bỏ hẳn phần chứa lỗi mà không đáp ứng "
        "được yêu cầu của đề ở phần đó thì là `partial`.\n"
        "2. Liệt kê các vấn đề MỚI đáng kể (không thuộc danh sách trên) mà văn bản có: sai so với tài liệu nguồn, phép tính sai, "
        "vi phạm đề bài, mâu thuẫn nội bộ. Chỉ ghi vấn đề thật, mức `major` hoặc `minor`; không ghi chuyện gu.\n"
        "Chỉ trả lời bằng JSON đúng dạng sau, đặt giữa hai dấu (mỗi dấu một dòng):\n"
        f"{JSON_START}\n"
        '{"items": [{"id": "T1", "verdict": "fixed|partial|remaining", "note": "<= 25 từ"}], '
        '"new_problems": [{"severity": "major|minor", "desc": "<= 30 từ"}]}\n'
        f"{JSON_END}"
    )


def parse_judge(out: str, answers: list[dict]) -> dict | None:
    body = between(out, JSON_START, JSON_END)
    if body is None:
        m = re.search(r"\{.*\}", out, re.S)
        body = m.group(0) if m else None
    if not body:
        return None
    body = re.sub(r"^```(?:json)?|```$", "", body.strip(), flags=re.M).strip()
    try:
        data = json.loads(body)
    except ValueError:
        return None
    got = {str(it.get("id")): it for it in data.get("items", []) if isinstance(it, dict)}
    items = []
    for d in answers:
        it = got.get(d["id"], {})
        v = it.get("verdict") if it.get("verdict") in VERDICT_SCORE else "remaining"
        items.append({"id": d["id"], "group": d["group"], "verdict": v, "note": it.get("note", "")})
    probs = [x for x in data.get("new_problems", []) if isinstance(x, dict)]
    return {"items": items, "new_problems": probs}


def score(result: dict) -> dict:
    by_group: dict[str, list[float]] = {}
    for it in result["items"]:
        by_group.setdefault(it["group"], []).append(VERDICT_SCORE[it["verdict"]])
    total = sum(sum(v) for v in by_group.values())
    n = sum(len(v) for v in by_group.values())
    probs = result["new_problems"]
    return {
        "groups": {g: (sum(v), len(v)) for g, v in by_group.items()},
        "fixed": total,
        "of": n,
        "new_major": sum(1 for x in probs if x.get("severity") == "major"),
        "new_minor": sum(1 for x in probs if x.get("severity") != "major"),
    }


def source_label(path: Path, name: str) -> str:
    stem = path.stem
    if stem.startswith(name + "-"):
        stem = stem[len(name) + 1 :]
    return re.sub(r"-\d{8}-\d{6}$", "", stem)


def do_judge(name: str, files: list[Path], auto: bool, timeout: int, model: str | None = None) -> Path | None:
    case = require_case(name)
    answers = case_answers(name)
    if not case or not answers:
        p(f"Thiếu bộ đề hoặc đáp án cho {name}.")
        return None
    files = list(files)
    random.shuffle(files)
    labels = [f"Bản {string.ascii_uppercase[i]}" for i in range(len(files))]
    key = {lab: str(f) for lab, f in zip(labels, files)}
    task = (case / "task.md").read_text(encoding="utf-8")
    materials = case_materials(case)
    ts = stamp()
    out_base = runs_dir() / f"judge-{name}-{ts}"

    if not auto:
        lines = [f"# Phiếu chấm mù: {name}\n", "Mỗi lỗi: fixed / partial / remaining. Mở file khoá chỉ SAU khi chấm xong.\n"]
        lines.append("| Lỗi | " + " | ".join(labels) + " |")
        lines.append("|---|" + "---|" * len(labels))
        for d in answers:
            lines.append(f"| {d['id']} ({d['group']}): {d['desc']} |" + " |" * len(labels))
        for lab, f in zip(labels, files):
            lines.append(f"\n---\n\n## {lab}\n\n{Path(f).read_text(encoding='utf-8')}")
        out_base.with_suffix(".md").write_text("\n".join(lines), encoding="utf-8")
        out_base.with_name(out_base.name + "-key.json").write_text(json.dumps(key, ensure_ascii=False, indent=2), encoding="utf-8")
        p(f"Phiếu chấm: {out_base.with_suffix('.md')}\nKhoá (mở sau): {out_base.name}-key.json")
        return out_base.with_suffix(".md")

    results = {}
    with tempfile.TemporaryDirectory(prefix="bench-judge-") as tmp:
        for lab, f in zip(labels, files):
            doc = Path(f).read_text(encoding="utf-8")
            p(f"[judge] chấm {lab}…")
            res = None
            for _ in range(2):
                rc, out = run_agent("claude", judge_prompt(task, materials, answers, doc), Path(tmp), timeout, model, tools=False)
                res = parse_judge(out, answers) if rc == 0 else None
                if res:
                    break
            results[lab] = res or {"error": out[-1500:]}

    rows = []
    for lab, f in zip(labels, files):
        res = results[lab]
        src = source_label(Path(f), name)
        words = count_words(Path(f).read_text(encoding="utf-8"))
        if "error" in res:
            rows.append((src, lab, None, words))
        else:
            rows.append((src, lab, score(res), words))
    rows.sort(key=lambda r: r[0])
    groups = sorted({d["group"] for d in answers})
    md = [f"# So sánh bản cuối: {name}\n", f"Giám khảo: Claude (phiên sạch, không tool), chấm từng bản riêng và mù nguồn. fixed = 1, partial = 0,5.\n"]
    md.append("| Nguồn | Nhãn mù | " + " | ".join(groups) + " | Tổng lỗi đã sửa | Lỗi mới (major/minor) | Số từ |")
    md.append("|---|---|" + "---|" * len(groups) + "---|---|---|")
    for src, lab, sc, words in rows:
        if sc is None:
            md.append(f"| {src} | {lab} | " + " | ".join("?" for _ in groups) + f" | lỗi chấm | | {words} |")
            continue
        cells = [f"{sc['groups'].get(g, (0, 0))[0]:g}/{sc['groups'].get(g, (0, 0))[1]}" for g in groups]
        md.append(f"| {src} | {lab} | " + " | ".join(cells) + f" | **{sc['fixed']:g}/{sc['of']}** | {sc['new_major']}/{sc['new_minor']} | {words} |")
    md.append("\n## Chi tiết từng lỗi\n")
    md.append("| Lỗi | " + " | ".join(r[0] for r in rows) + " |")
    md.append("|---|" + "---|" * len(rows))
    for d in answers:
        cells = []
        for src, lab, _, _ in rows:
            res = results[lab]
            it = next((x for x in res.get("items", []) if x["id"] == d["id"]), None)
            cells.append(it["verdict"] if it else "?")
        md.append(f"| {d['id']} | " + " | ".join(cells) + " |")
    md.append("\n## Lỗi mới giám khảo nêu\n")
    for src, lab, _, _ in rows:
        for x in results[lab].get("new_problems", []):
            md.append(f"- **{src}** [{x.get('severity')}]: {x.get('desc')}")
    md.append(
        "\n> Giám khảo là một model, có thể chấm sai: hãy đọc lại vài ô bằng mắt. Nếu có dòng `v1`, mọi lỗi ở đó phải là `remaining`; "
        "không thì kết quả chấm không đáng tin."
    )
    out_base.with_suffix(".md").write_text("\n".join(md), encoding="utf-8")
    out_base.with_suffix(".json").write_text(
        json.dumps({"case": name, "key": key, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    p("\n".join(md))
    p(f"\nĐã lưu: {out_base.with_suffix('.md')}")
    return out_base.with_suffix(".md")


def cmd_judge(a) -> int:
    return 0 if do_judge(a.name, [Path(f) for f in a.files], a.auto, a.timeout, a.model) else 1


# ---------------------------------------------------------------- so sánh trọn gói


def cmd_compare(a) -> int:
    case = require_case(a.name)
    if not case:
        return 2
    outputs: list[Path] = []
    if not a.no_v1:
        v1 = runs_dir() / f"{a.name}-v1.md"
        v1.write_text((case / "v1.md").read_text(encoding="utf-8"), encoding="utf-8")
        outputs.append(v1)
    for r in range(1, a.repeat + 1):
        p(f"\n===== Lần {r}/{a.repeat} =====")
        for agent in a.solo:
            out = do_solo(a.name, agent, a.passes, a.timeout)
            if out:
                outputs.append(out)
        if not a.no_debate:
            out = do_debate(a.name, a.critic, a.max_rounds, a.timeout, a.blind)
            if out:
                outputs.append(out)
    return 0 if do_judge(a.name, outputs, True, a.timeout) else 1


def main() -> int:
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="một lượt critic trên v1 (đo độ kỹ của critic)")
    r.add_argument("name")
    r.add_argument("--critic", choices=["gemini", "claude"], required=True)
    r.add_argument("--legacy-prompt", action="store_true")
    r.add_argument("--no-hide-approval", action="store_true")
    r.add_argument("--no-diff", action="store_true")
    r.add_argument("--label")
    r.add_argument("--timeout", type=int, default=600)
    r.add_argument("--workdir", type=Path, help="thư mục critic đối chiếu (mặc định materials/ của bộ đề); không được chứa đáp án")
    s = sub.add_parser("save")
    s.add_argument("name")
    s.add_argument("--label", required=True)
    sh = sub.add_parser("sheet")
    sh.add_argument("result")

    so = sub.add_parser("solo", help="một agent tự rà và viết lại")
    so.add_argument("name")
    so.add_argument("--agent", choices=["claude", "gemini"], required=True)
    so.add_argument("--passes", type=int, default=2, help="số lượt tự rà (mỗi lượt là một phiên mới)")
    so.add_argument("--timeout", type=int, default=600)
    so.add_argument("--model")
    de = sub.add_parser("debate", help="chạy trọn một trận debate tự động")
    de.add_argument("name")
    de.add_argument("--critic", choices=["claude", "gemini"], default="gemini")
    de.add_argument("--max-rounds", type=int, default=4)
    de.add_argument("--blind", action="store_true", help="bật blind_opening (critic nộp brief trước khi đọc v1)")
    de.add_argument("--timeout", type=int, default=600)
    ju = sub.add_parser("judge", help="chấm mù các bản cuối theo đáp án")
    ju.add_argument("name")
    ju.add_argument("files", nargs="+")
    ju.add_argument("--auto", action="store_true", help="để Claude (phiên sạch, không tool) chấm")
    ju.add_argument("--timeout", type=int, default=600)
    ju.add_argument("--model")
    co = sub.add_parser("compare", help="solo + debate + chấm tự động trên một bộ đề")
    co.add_argument("name")
    co.add_argument("--repeat", type=int, default=1)
    co.add_argument("--solo", nargs="*", default=["claude", "gemini"], choices=["claude", "gemini"])
    co.add_argument("--passes", type=int, default=2)
    co.add_argument("--critic", choices=["claude", "gemini"], default="gemini")
    co.add_argument("--max-rounds", type=int, default=4)
    co.add_argument("--blind", action="store_true")
    co.add_argument("--no-debate", action="store_true")
    co.add_argument("--no-v1", action="store_true", help="không đưa v1 vào làm mẫu chuẩn cho giám khảo")
    co.add_argument("--timeout", type=int, default=600)
    a = ap.parse_args()
    return {
        "run": cmd_run, "save": cmd_save, "sheet": cmd_sheet, "solo": cmd_solo,
        "debate": cmd_debate, "judge": cmd_judge, "compare": cmd_compare,
    }[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
