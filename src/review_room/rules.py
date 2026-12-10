"""Luật của phòng phản biện: máy trạng thái issue, luật đồng thuận, pending_actions.

Module này thuần logic: chỉ thao tác trên dict trạng thái (đúng schema JSON lưu
trên đĩa), không biết gì về MCP hay file. Mọi vi phạm luật ném `RuleError` với
thông điệp tiếng Việt nói rõ cần làm gì tiếp; nơi gọi (server) sẽ không lưu thay
đổi khi có lỗi, nên mỗi thao tác là nguyên tử.

Mở rộng nhỏ so với đặc tả (để luồng khép kín):
- Trạng thái `needs_clarification`: author hỏi lại (clarify), critic trả lời
  bằng `reply_to_rebuttal(action="answer")` thì issue về lại `open`.
- Trạng thái `deferred`: khi critic approve lúc còn issue minor/nit chưa đóng,
  các issue đó được đánh dấu "chấp nhận kèm tồn đọng" và không chặn đồng thuận.
- `accepted` (đã nhận nhưng chưa sửa) cũng chặn đồng thuận.
- `human_resolve(..., requires_change=True)` đưa issue về `accepted` để author
  sửa và critic xác nhận lại, thay vì đóng thẳng.
- `human_resolve` chỉ dùng được cho issue `deadlocked`, hoặc issue còn treo khi
  phiên hết số vòng (`max_rounds`), và (mặc định) phải kèm `confirm_code`: mã
  4 số sinh ra khi phiên chuyển `escalated`, chỉ hiện trên đấu trường cho người
  dùng, không có trong get_state. Đây là rào chắn để agent không tự làm trọng
  tài, không phải cơ chế bảo mật: agent có quyền đọc file vẫn đọc được mã.
- Sau mỗi quyết định của người dùng, số lượt qua lại của issue được đếm lại từ 0.
- Profile lĩnh vực (`profiles.py`): bản chụp lưu trong `state["profile"]`, quyết
  định nguyên tắc (`guide` trong get_state), dạng dẫn chứng, kiểu diff và số lượt
  qua lại mặc định. Phiên cũ không có profile được coi là `dev`.
"""

from __future__ import annotations

import difflib
import re
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any

from . import profiles as prof
from .words import count_words, sentence_count, similarity

AGENTS = ("claude", "gemini")
HUMAN = "human"
SEVERITIES = ("blocker", "major", "minor", "nit")
HEAVY = ("blocker", "major")

CLOSED = {"resolved", "withdrawn", "deferred"}
# Trạng thái làm phiên chưa thể đồng thuận.
BLOCKING = {
    "open",
    "accepted",
    "rebutted",
    "insisted",
    "needs_clarification",
    "fixed_pending_confirm",
    "deadlocked",
}
AUTHOR_TURN = {"open", "insisted"}  # author phải accept/rebut/clarify
CRITIC_TURN = {"rebutted", "needs_clarification"}
# Các lượt "qua lại" tính vào max_exchanges_per_issue.
CONTENTIOUS = {"rebut", "insist", "clarify", "answer", "reopen"}

MIN_REASON_WORDS = 8
MIN_RATIONALE_WORDS = 20
MIN_RATIONALE_SENTENCES = 2
INSIST_MAX_SIMILARITY = 0.8
BRIEF_MAX_WORDS = 150
DIFF_MAX_LINES = 250
MAX_CRITERIA = 12


class RuleError(Exception):
    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint


# ---------------------------------------------------------------- tiện ích


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _entry(by: str, kind: str, content: str) -> dict:
    return {"by": by, "kind": kind, "content": content or "", "ts": now()}


def role_of(state: dict, speaker: str) -> str:
    if speaker not in AGENTS:
        raise RuleError(
            f"speaker '{speaker}' không hợp lệ.",
            "Dùng speaker='claude' (Claude Code) hoặc speaker='gemini' (Antigravity).",
        )
    roles = state["roles"]
    if roles["author"] == speaker:
        return "author"
    if roles["critic"] == speaker:
        return "critic"
    raise RuleError(f"'{speaker}' không có vai trò trong phiên này.")


def _require_role(state: dict, speaker: str, role: str, tool: str) -> None:
    actual = role_of(state, speaker)
    if actual != role:
        other = state["roles"][role]
        raise RuleError(
            f"Sai vai: {tool} chỉ dành cho {role.upper()} ({other}), còn bạn ({speaker}) là {actual.upper()}.",
            "Gọi get_state để xem việc đúng vai của bạn.",
        )


def _require_open_session(state: dict | None) -> dict:
    if state is None:
        raise RuleError("Chưa có phiên nào.", "Nhờ người dùng gọi start_session trước.")
    if state["status"] in ("consensus", "aborted"):
        raise RuleError(
            f"Phiên đã kết thúc ({state['status']}: {state.get('finished_reason')}).",
            "Không thể thao tác thêm. Gọi export_report để lấy báo cáo, hoặc start_session để bắt đầu phiên mới.",
        )
    return state


def profile_of(state: dict) -> dict:
    p = state.get("profile")
    return p if p else prof.builtin(prof.LEGACY)


def latest(state: dict) -> dict | None:
    return state["versions"][-1] if state["versions"] else None


def latest_v(state: dict) -> int:
    lv = latest(state)
    return lv["v"] if lv else 0


def get_issue(state: dict, issue_id: str) -> dict:
    for issue in state["issues"]:
        if issue["id"].lower() == str(issue_id).strip().lower():
            return issue
    ids = ", ".join(i["id"] for i in state["issues"]) or "(chưa có)"
    raise RuleError(f"Không có issue '{issue_id}'.", f"Các issue hiện có: {ids}.")


def _check_words(state: dict, label: str, text: str | None) -> None:
    limit = state["settings"]["max_words_per_message"]
    n = count_words(text)
    if n > limit:
        raise RuleError(
            f"{label} dài {n} từ, vượt giới hạn {limit} từ.",
            "Rút gọn, chỉ giữ lập luận chính rồi gọi lại.",
        )


def _require_reason(state: dict, label: str, text: str | None) -> None:
    if count_words(text) < MIN_REASON_WORDS:
        raise RuleError(
            f"{label} cần lý do cụ thể (ít nhất {MIN_REASON_WORDS} từ), hiện có {count_words(text)} từ.",
            "Nêu rõ vì sao, kèm bằng chứng hoặc ví dụ cụ thể.",
        )
    _check_words(state, label, text)


def exchanges(issue: dict) -> int:
    """Số lượt qua lại tính từ quyết định gần nhất của người dùng (nếu có)."""
    thread = issue["thread"]
    start = 0
    for n, e in enumerate(thread):
        if e["kind"] == "human_decision":
            start = n + 1
    return sum(1 for e in thread[start:] if e["kind"] in CONTENTIOUS)


def _maybe_deadlock(state: dict, issue: dict) -> bool:
    if issue["status"] in CLOSED or issue["status"] == "deadlocked":
        return False
    if exchanges(issue) > state["settings"]["max_exchanges_per_issue"]:
        issue["status"] = "deadlocked"
        issue["thread"].append(
            _entry(
                "system",
                "deadlock",
                f"Quá {state['settings']['max_exchanges_per_issue']} lượt qua lại mà chưa thống nhất: chuyển cho người dùng quyết.",
            )
        )
        return True
    return False


def _reset_approvals(state: dict) -> None:
    state["approvals"] = {a: None for a in AGENTS}


def recompute_status(state: dict) -> None:
    if state["status"] in ("consensus", "aborted"):
        return
    if any(i["status"] == "deadlocked" for i in state["issues"]):
        state["status"], state["finished_reason"] = "escalated", "deadlock"
    elif state.get("rounds_exhausted") and any(i["status"] in BLOCKING for i in state["issues"]):
        state["status"], state["finished_reason"] = "escalated", "max_rounds"
    else:
        state["status"], state["finished_reason"] = "active", None
    # Mã xác nhận của trọng tài: sinh khi bắt đầu escalated, bỏ khi phiên chạy lại.
    if state["status"] == "escalated":
        if not state.get("human_code"):
            state["human_code"] = f"{secrets.randbelow(10000):04d}"
    else:
        state.pop("human_code", None)


def _check_consensus(state: dict) -> bool:
    v = latest_v(state)
    if not v:
        return False
    a = state["approvals"]
    both = all(a.get(state["roles"][r]) and a[state["roles"][r]]["v"] == v for r in ("author", "critic"))
    if both and not any(i["status"] in BLOCKING for i in state["issues"]):
        state["status"] = "consensus"
        state["finished_reason"] = f"Hai bên cùng duyệt v{v}."
        return True
    return False


def hanging_issues(state: dict) -> list[dict]:
    return [i for i in state["issues"] if i["status"] in BLOCKING]


# ---------------------------------------------------------------- phiên


def new_session(
    task: str,
    author: str = "claude",
    critic: str = "gemini",
    initial_artifact: str | None = None,
    max_review_rounds: int = 6,
    max_exchanges_per_issue: int | None = None,
    max_words_per_message: int = 400,
    initial_artifact_by: str = "user",
    acceptance_criteria: list[str] | None = None,
    blind_opening: bool = False,
    require_human_code: bool = True,
    profile: dict | None = None,
) -> dict:
    profile = prof.validate(dict(profile)) if profile else prof.builtin(prof.DEFAULT)
    if max_exchanges_per_issue is None:
        max_exchanges_per_issue = profile["max_exchanges_per_issue"]
    if not (task or "").strip():
        raise RuleError("task không được để trống.", "Mô tả việc cần làm và tiêu chí chấp nhận.")
    if author not in AGENTS or critic not in AGENTS or author == critic:
        raise RuleError(
            "Vai trò không hợp lệ.",
            "author và critic phải là hai giá trị khác nhau trong {'claude', 'gemini'}.",
        )
    for name, val, lo in (
        ("max_review_rounds", max_review_rounds, 1),
        ("max_exchanges_per_issue", max_exchanges_per_issue, 1),
        ("max_words_per_message", max_words_per_message, 50),
    ):
        if not isinstance(val, int) or val < lo:
            raise RuleError(f"{name} phải là số nguyên >= {lo}.")
    criteria = [str(c).strip() for c in (acceptance_criteria or [])]
    if any(not c for c in criteria):
        raise RuleError("acceptance_criteria có mục trống.", "Mỗi tiêu chí là một câu đo được, không để trống.")
    if len(criteria) > MAX_CRITERIA:
        raise RuleError(f"Tối đa {MAX_CRITERIA} tiêu chí chấp nhận.", "Gộp các tiêu chí nhỏ; giữ 3–7 tiêu chí quan trọng nhất.")
    state = {
        "session_id": str(uuid.uuid4()),
        "task": task.strip(),
        "status": "active",
        "roles": {"author": author, "critic": critic},
        "settings": {
            "max_review_rounds": max_review_rounds,
            "max_exchanges_per_issue": max_exchanges_per_issue,
            "max_words_per_message": max_words_per_message,
            # Mở màn độc lập: critic nộp brief trước khi được đọc v1 (chống neo vào bản của author).
            "blind_opening": bool(blind_opening),
            # Critic không thấy author đã duyệt cho tới khi critic review xong bản mới nhất.
            "hide_author_approval": True,
            # get_state trả diff giữa hai phiên bản cuối.
            "show_diff": True,
            # human_resolve phải kèm mã xác nhận hiện trên đấu trường.
            "require_human_code": bool(require_human_code),
        },
        "acceptance_criteria": criteria,
        "profile": profile,
        "critic_brief": None,
        "versions": [],
        "approvals": {a: None for a in AGENTS},
        "issues": [],
        "reviews": [],
        "human_decisions": [],
        "rounds_exhausted": False,
        "created_at": now(),
        "finished_reason": None,
    }
    if initial_artifact and initial_artifact.strip():
        state["versions"].append(
            {
                "v": 1,
                "content": initial_artifact,
                "by": initial_artifact_by,
                "change_summary": "Bản khởi đầu được đưa vào khi tạo phiên.",
                "ts": now(),
            }
        )
    return state


def abort_session(state: dict | None, reason: str) -> dict:
    state = _require_open_session(state)
    if not (reason or "").strip():
        raise RuleError("abort_session cần lý do.")
    state["status"] = "aborted"
    state["finished_reason"] = f"Dừng sớm: {reason.strip()}"
    return {"ok": True, "status": "aborted"}


# ---------------------------------------------------------------- author


def submit_artifact(
    state: dict | None,
    speaker: str,
    content: str,
    change_summary: str,
    addressed_issues: list[str] | None = None,
) -> dict:
    state = _require_open_session(state)
    _require_role(state, speaker, "author", "submit_artifact")
    addressed_issues = list(addressed_issues or [])
    if not (content or "").strip():
        raise RuleError("content trống.", "Nộp toàn văn phiên bản mới (không chỉ phần diff).")
    if not (change_summary or "").strip():
        raise RuleError("change_summary là bắt buộc.", "Tóm tắt đã đổi gì so với bản trước và vì sao.")
    _check_words(state, "change_summary", change_summary)

    waiting = [i["id"] for i in state["issues"] if i["status"] in AUTHOR_TURN]
    if waiting:
        raise RuleError(
            f"Còn issue chưa được bạn phản hồi: {', '.join(waiting)}.",
            "Trả lời từng issue bằng respond_to_issue (accept/rebut/clarify) trước khi nộp phiên bản mới.",
        )
    issues = [get_issue(state, iid) for iid in addressed_issues]
    bad = [i["id"] for i in issues if i["status"] != "accepted"]
    if bad:
        raise RuleError(
            f"addressed_issues chỉ được chứa issue bạn đã accept; các issue sau không ở trạng thái accepted: {', '.join(bad)}.",
            "Gọi respond_to_issue(action='accept') trước, hoặc bỏ chúng khỏi addressed_issues.",
        )

    if state["versions"] and len(state["versions"]) >= state["settings"]["max_review_rounds"]:
        state["rounds_exhausted"] = True
        recompute_status(state)  # còn issue treo -> escalated (max_rounds)
        hanging = [i["id"] for i in hanging_issues(state)]
        return {
            "ok": False,
            "escalated": state["status"] == "escalated",
            "error": (
                f"Đã dùng hết {state['settings']['max_review_rounds']} vòng review (max_review_rounds), "
                "không được nộp phiên bản mới."
            ),
            "hanging_issues": hanging,
            "what_to_do": (
                "Báo người dùng: phiên đã escalated (max_rounds). Người dùng chốt các điểm còn treo bằng human_resolve; "
                "sau đó hai bên approve phiên bản hiện tại."
                if hanging
                else "Không còn điểm treo: hãy approve phiên bản hiện tại."
            ),
        }

    v = latest_v(state) + 1
    state["versions"].append(
        {"v": v, "content": content, "by": speaker, "change_summary": change_summary.strip(), "ts": now()}
    )
    _reset_approvals(state)
    for issue in issues:
        issue["status"] = "fixed_pending_confirm"
        issue["fixed_in_version"] = v
        issue["thread"].append(_entry(speaker, "fix", f"Đã sửa trong v{v}."))
    recompute_status(state)
    return {"ok": True, "version": v, "fixed_pending_confirm": [i["id"] for i in issues]}


def respond_to_issue(state: dict | None, speaker: str, issue_id: str, action: str, content: str = "") -> dict:
    state = _require_open_session(state)
    _require_role(state, speaker, "author", "respond_to_issue")
    issue = get_issue(state, issue_id)
    if issue["status"] not in AUTHOR_TURN:
        raise RuleError(
            f"Issue {issue['id']} đang ở trạng thái '{issue['status']}', không phải lượt author trả lời.",
            _whose_turn_hint(state, issue),
        )
    if action == "accept":
        _check_words(state, "content", content)
        issue["status"] = "accepted"
    elif action == "rebut":
        _require_reason(state, "rebut", content)
        issue["status"] = "rebutted"
    elif action == "clarify":
        _require_reason(state, "clarify", content)
        issue["status"] = "needs_clarification"
    else:
        raise RuleError(f"action '{action}' không hợp lệ.", "Dùng accept, rebut hoặc clarify.")
    issue["thread"].append(_entry(speaker, action, content))
    deadlocked = _maybe_deadlock(state, issue)
    recompute_status(state)
    return {"ok": True, "issue_id": issue["id"], "status": issue["status"], "deadlocked": deadlocked}


# ---------------------------------------------------------------- critic


def _critic_prior_texts(state: dict, issue: dict) -> list[str]:
    critic = state["roles"]["critic"]
    texts = [issue["text"] + " " + (issue.get("suggestion") or "")]
    texts += [e["content"] for e in issue["thread"] if e["by"] == critic and e["kind"] in ("insist", "answer", "reopen")]
    return texts


def reply_to_rebuttal(state: dict | None, speaker: str, issue_id: str, action: str, content: str = "") -> dict:
    state = _require_open_session(state)
    _require_role(state, speaker, "critic", "reply_to_rebuttal")
    issue = get_issue(state, issue_id)
    st = issue["status"]
    if action == "withdraw":
        if st in CLOSED or st == "deadlocked":
            raise RuleError(f"Issue {issue['id']} đang '{st}', không rút được.", _whose_turn_hint(state, issue))
        _check_words(state, "content", content)
        issue["status"] = "withdrawn"
    elif action == "insist":
        if st != "rebutted":
            raise RuleError(
                f"Chỉ insist được khi author vừa bác bỏ (rebutted); issue {issue['id']} đang '{st}'.",
                _whose_turn_hint(state, issue),
            )
        _require_reason(state, "insist", content)
        for prior in _critic_prior_texts(state, issue):
            if similarity(content, prior) >= INSIST_MAX_SIMILARITY:
                raise RuleError(
                    "Nội dung insist gần như lặp lại phản biện cũ.",
                    "Hãy chỉ ra lỗ hổng cụ thể trong lập luận bác bỏ mới nhất của author (trích ý họ rồi phản bác). "
                    "Nếu không có thông tin mới, cân nhắc withdraw.",
                )
        issue["status"] = "insisted"
    elif action == "answer":
        if st != "needs_clarification":
            raise RuleError(
                f"Chỉ answer được khi author hỏi lại (needs_clarification); issue {issue['id']} đang '{st}'.",
                _whose_turn_hint(state, issue),
            )
        _require_reason(state, "answer", content)
        issue["status"] = "open"
    else:
        raise RuleError(f"action '{action}' không hợp lệ.", "Dùng withdraw, insist, hoặc answer (trả lời câu hỏi clarify).")
    issue["thread"].append(_entry(speaker, action, content))
    deadlocked = _maybe_deadlock(state, issue)
    recompute_status(state)
    return {"ok": True, "issue_id": issue["id"], "status": issue["status"], "deadlocked": deadlocked}


def review_version(
    state: dict | None,
    speaker: str,
    version: int,
    new_issues: list[dict] | None = None,
    confirmations: list[dict] | None = None,
    approve: bool = False,
    rationale: str | None = None,
    criteria_checks: list[dict] | None = None,
) -> dict:
    state = _require_open_session(state)
    _require_role(state, speaker, "critic", "review_version")
    if needs_brief(state, speaker):
        raise RuleError(
            "Phiên bật mở màn độc lập: critic phải nộp submit_critic_brief trước khi review.",
            f"{profile_of(state)['brief_hint']}, nộp key_risks và proposed_approach (ngắn), rồi mới đọc và review v1.",
        )
    lv = latest_v(state)
    if not lv:
        raise RuleError("Chưa có phiên bản nào để review.", "Chờ author nộp v1 (gọi wait_for_turn).")
    if int(version) != lv:
        raise RuleError(f"Chỉ review được phiên bản mới nhất v{lv}, bạn gửi v{version}.", f"Gọi get_state rồi review v{lv}.")

    created = []
    for raw in new_issues or []:
        sev = str(raw.get("severity", "")).strip().lower()
        text = (raw.get("text") or "").strip()
        suggestion = (raw.get("suggestion") or "").strip()
        if sev not in SEVERITIES:
            raise RuleError(f"severity '{sev}' không hợp lệ.", "Dùng blocker, major, minor hoặc nit.")
        if count_words(text) < 4:
            raise RuleError("Issue cần mô tả cụ thể (ít nhất 4 từ).", "Nói rõ chỗ nào sai và vì sao.")
        _check_words(state, "text", text)
        _check_words(state, "suggestion", suggestion)
        impact = (raw.get("impact") or "").strip()
        _check_words(state, "impact", impact)
        iid = f"I{len(state['issues']) + 1}"
        state["issues"].append(
            {
                "id": iid,
                "opened_on_version": lv,
                "raised_by": speaker,
                "severity": sev,
                "text": text,
                "suggestion": suggestion,
                **({"impact": impact} if impact else {}),
                "status": "open",
                "thread": [_entry(speaker, "raise", text + (f"\nGợi ý: {suggestion}" if suggestion else ""))],
            }
        )
        created.append(iid)

    confirmed, reopened = [], []
    for raw in confirmations or []:
        issue = get_issue(state, raw.get("issue_id", ""))
        action = str(raw.get("action", "")).strip().lower()
        content = raw.get("content") or ""
        if action == "confirm":
            if issue["status"] != "fixed_pending_confirm":
                raise RuleError(f"Issue {issue['id']} đang '{issue['status']}', không có gì để confirm.")
            _check_words(state, "content", content)
            issue["status"] = "resolved"
            confirmed.append(issue["id"])
        elif action == "reopen":
            if issue["status"] not in ("fixed_pending_confirm", "deferred", "resolved"):
                raise RuleError(f"Issue {issue['id']} đang '{issue['status']}', không cần reopen.")
            _require_reason(state, "reopen", content)
            issue["status"] = "open"
            reopened.append(issue["id"])
        else:
            raise RuleError(f"confirmation action '{action}' không hợp lệ.", "Dùng confirm hoặc reopen.")
        issue["thread"].append(_entry(speaker, action, content))
        _maybe_deadlock(state, issue)

    state["reviews"].append({"v": lv, "by": speaker, "new_issues": created, "ts": now()})
    if created or reopened:
        _reset_approvals(state)
    recompute_status(state)
    result: dict[str, Any] = {
        "ok": True,
        "version": lv,
        "new_issues": created,
        "confirmed": confirmed,
        "reopened": reopened,
    }
    if approve:
        result["approval"] = approve_version(state, speaker, lv, rationale, criteria_checks)
    return result


# ---------------------------------------------------------------- mở màn độc lập


def needs_brief(state: dict, speaker: str) -> bool:
    return (
        bool(state["settings"].get("blind_opening"))
        and state["roles"]["critic"] == speaker
        and not state.get("critic_brief")
    )


def submit_critic_brief(state: dict | None, speaker: str, key_risks: str, proposed_approach: str) -> dict:
    state = _require_open_session(state)
    _require_role(state, speaker, "critic", "submit_critic_brief")
    if not state["settings"].get("blind_opening"):
        raise RuleError("Phiên này không bật mở màn độc lập (blind_opening).", "Gọi get_state và review như bình thường.")
    if state.get("critic_brief"):
        raise RuleError("Bạn đã nộp brief rồi.", "Gọi get_state để đọc v1 và review.")
    key_risks, proposed_approach = (key_risks or "").strip(), (proposed_approach or "").strip()
    if count_words(key_risks) < 4 or count_words(proposed_approach) < 4:
        raise RuleError("Brief cần cả key_risks và proposed_approach, mỗi phần ít nhất một câu cụ thể.")
    total = count_words(key_risks) + count_words(proposed_approach)
    if total > BRIEF_MAX_WORDS:
        raise RuleError(f"Brief dài {total} từ, tối đa {BRIEF_MAX_WORDS}.", "Chỉ giữ các rủi ro trọng yếu và hướng giải chính.")
    state["critic_brief"] = {"by": speaker, "key_risks": key_risks, "proposed_approach": proposed_approach, "ts": now()}
    return {"ok": True, "brief": state["critic_brief"]}


# ---------------------------------------------------------------- approve


def _check_criteria(state: dict, checks: list[dict] | None) -> list[dict]:
    """Bất biến server kiểm được: đủ đúng từng chỉ số 1..k, tất cả đạt, có dẫn chứng."""
    k = len(state.get("acceptance_criteria") or [])
    if not k:
        return []
    if not checks:
        raise RuleError(
            f"Phiên có {k} tiêu chí chấp nhận: critic phải gửi criteria_checks cho từng tiêu chí 1..{k} khi approve.",
            "Mỗi mục: {criterion: số, passed: true/false, evidence: dẫn chứng cụ thể ("
            + profile_of(state)["evidence_hint"]
            + ")}.",
        )
    out, seen = [], set()
    for c in checks:
        try:
            n = int(c.get("criterion"))
        except (TypeError, ValueError):
            raise RuleError("criteria_checks có mục thiếu số tiêu chí hợp lệ.")
        if n < 1 or n > k:
            raise RuleError(f"Tiêu chí {n} không tồn tại (chỉ có 1..{k}).")
        if n in seen:
            raise RuleError(f"Tiêu chí {n} bị lặp trong criteria_checks.")
        seen.add(n)
        evidence = str(c.get("evidence") or "").strip()
        if not evidence:
            raise RuleError(f"Tiêu chí {n} thiếu evidence.", f"Ghi dẫn chứng cụ thể: {profile_of(state)['evidence_hint']}.")
        _check_words(state, f"evidence tiêu chí {n}", evidence)
        out.append({"criterion": n, "passed": bool(c.get("passed")), "evidence": evidence})
    missing = [n for n in range(1, k + 1) if n not in seen]
    if missing:
        raise RuleError(f"criteria_checks thiếu tiêu chí: {', '.join(map(str, missing))}.", "Đánh giá đủ từng tiêu chí rồi gửi lại.")
    failed = [c["criterion"] for c in out if not c["passed"]]
    if failed:
        raise RuleError(
            f"Không approve được: tiêu chí {', '.join(map(str, failed))} chưa đạt.",
            "Mở issue (hoặc reopen) nói rõ phần chưa đạt để author sửa, thay vì duyệt.",
        )
    return sorted(out, key=lambda c: c["criterion"])


def approve_version(
    state: dict | None, speaker: str, version: int, rationale: str | None, criteria_checks: list[dict] | None = None
) -> dict:
    state = _require_open_session(state)
    role = role_of(state, speaker)
    lv = latest_v(state)
    if not lv:
        raise RuleError("Chưa có phiên bản nào để duyệt.")
    if int(version) != lv:
        raise RuleError(f"Chỉ duyệt được phiên bản mới nhất v{lv}, bạn gửi v{version}.", f"Gọi get_state rồi xem v{lv}.")
    if count_words(rationale) < MIN_RATIONALE_WORDS or sentence_count(rationale) < MIN_RATIONALE_SENTENCES:
        raise RuleError(
            f"rationale phải có ít nhất {MIN_RATIONALE_SENTENCES} câu và {MIN_RATIONALE_WORDS} từ, nói rõ bạn đã kiểm tra những gì.",
            "Liệt kê các tiêu chí của task đã đối chiếu, phần nào đã đọc kỹ, rủi ro nào còn lại.",
        )
    _check_words(state, "rationale", rationale)

    outstanding: list[str] = []
    checks: list[dict] = []
    if role == "author":
        mine = [i["id"] for i in state["issues"] if i["status"] in AUTHOR_TURN | {"accepted"}]
        if mine:
            raise RuleError(
                f"Bạn còn việc với các issue: {', '.join(mine)} (chưa trả lời hoặc đã accept nhưng chưa sửa).",
                "Trả lời/sửa xong rồi mới approve.",
            )
    else:
        if not any(r["v"] == lv and r["by"] == speaker for r in state["reviews"]):
            raise RuleError(f"Bạn chưa review v{lv}.", f"Gọi review_version(version={lv}, approve=true, rationale=...) thay vì approve.")
        heavy = [i["id"] for i in state["issues"] if i["severity"] in HEAVY and i["status"] not in CLOSED]
        if heavy:
            raise RuleError(
                f"Không được approve khi còn issue blocker/major chưa resolved/withdrawn: {', '.join(heavy)}.",
                "Xác nhận (confirm) các bản sửa, rút (withdraw) issue nếu đã thuyết phục, hoặc chờ author xử lý.",
            )
        checks = _check_criteria(state, criteria_checks)
        for issue in state["issues"]:
            if issue["severity"] not in HEAVY and issue["status"] not in CLOSED and issue["status"] != "deadlocked":
                issue["status"] = "deferred"
                issue["thread"].append(_entry(speaker, "defer", "Chấp nhận kèm tồn đọng khi approve."))
                outstanding.append(issue["id"])

    state["approvals"][speaker] = {
        "v": lv,
        "rationale": rationale.strip(),
        "ts": now(),
        "outstanding": outstanding,
        "note": "chấp nhận kèm tồn đọng" if outstanding else "",
        **({"criteria_checks": checks} if checks else {}),
    }
    recompute_status(state)
    consensus = _check_consensus(state)
    return {
        "ok": True,
        "approved_version": lv,
        "accepted_with_outstanding": outstanding,
        "note": "chấp nhận kèm tồn đọng: " + ", ".join(outstanding) if outstanding else "",
        "consensus": consensus,
        "status": state["status"],
    }


# ---------------------------------------------------------------- con người


def human_resolve(
    state: dict | None,
    issue_id: str,
    decision: str,
    note: str = "",
    requires_change: bool = False,
    confirm_code: str | None = None,
) -> dict:
    state = _require_open_session(state)
    issue = get_issue(state, issue_id)
    if issue["status"] in CLOSED:
        raise RuleError(f"Issue {issue['id']} đã đóng ({issue['status']}).")
    eligible = issue["status"] == "deadlocked" or (state.get("rounds_exhausted") and issue["status"] in BLOCKING)
    if not eligible:
        raise RuleError(
            f"Issue {issue['id']} đang '{issue['status']}', chưa cần trọng tài: human_resolve chỉ dành cho issue deadlocked "
            "hoặc issue còn treo khi phiên đã hết số vòng review.",
            _whose_turn_hint(state, issue) + " Hai agent tự xử lý tiếp theo luật.",
        )
    if not (decision or "").strip():
        raise RuleError("decision không được trống.", "Ví dụ: 'theo author', 'theo critic', hoặc mô tả phương án khác.")
    if state["settings"].get("require_human_code", False):
        expected = state.get("human_code")
        if not expected or str(confirm_code or "").strip() != expected:
            raise RuleError(
                "Thiếu hoặc sai confirm_code: chỉ người dùng mới được làm trọng tài.",
                "Hỏi người dùng mã xác nhận 4 số đang hiện trên đấu trường (http://127.0.0.1:8765) rồi gọi lại. "
                "KHÔNG tự đọc file trạng thái hay /api/state để lấy mã.",
            )
    state["human_decisions"].append(
        {"issue_id": issue["id"], "decision": decision.strip(), "note": note or "", "requires_change": requires_change, "ts": now()}
    )
    issue["thread"].append(_entry(HUMAN, "human_decision", f"{decision.strip()}" + (f" — {note}" if note else "")))
    if requires_change:
        issue["status"] = "accepted"
        if state.get("rounds_exhausted"):
            state["settings"]["max_review_rounds"] += 1
            state["rounds_exhausted"] = False
    else:
        issue["status"] = "resolved"
        issue["resolved_by"] = HUMAN
    _reset_approvals(state)
    recompute_status(state)
    return {"ok": True, "issue_id": issue["id"], "status": issue["status"], "session_status": state["status"]}


# ---------------------------------------------------------------- lượt


def _whose_turn_hint(state: dict, issue: dict) -> str:
    st = issue["status"]
    if st in AUTHOR_TURN:
        return f"Đang chờ AUTHOR ({state['roles']['author']}) trả lời issue này."
    if st == "accepted":
        return f"Đang chờ AUTHOR ({state['roles']['author']}) sửa trong phiên bản mới."
    if st in CRITIC_TURN or st == "fixed_pending_confirm":
        return f"Đang chờ CRITIC ({state['roles']['critic']}) xử lý issue này."
    if st == "deadlocked":
        return "Issue đã deadlock: chờ người dùng quyết bằng human_resolve."
    return "Issue đã đóng."


def _act(action: str, tool: str, text: str, **extra) -> dict:
    return {"action": action, "tool": tool, "text": text, **extra}


def pending_actions(state: dict | None, speaker: str) -> list[dict]:
    if state is None or state["status"] in ("consensus", "aborted"):
        return []
    role = role_of(state, speaker)
    lv = latest_v(state)
    issues = state["issues"]
    out: list[dict] = []
    approved = (state["approvals"].get(speaker) or {}).get("v") == lv
    any_deadlock = any(i["status"] == "deadlocked" for i in issues)

    if role == "author":
        if not lv:
            return [_act("submit_v1", "submit_artifact", "Tạo phiên bản v1 đầu tiên bằng submit_artifact.")]
        for i in issues:
            if i["status"] == "open":
                out.append(_act("respond", "respond_to_issue", f"Trả lời issue {i['id']} ({i['severity']}): accept/rebut/clarify.", issue_id=i["id"]))
            elif i["status"] == "insisted":
                out.append(_act("respond", "respond_to_issue", f"Critic giữ ý kiến ở issue {i['id']} ({i['severity']}): accept/rebut/clarify.", issue_id=i["id"]))
        fixes = [i["id"] for i in issues if i["status"] == "accepted"]
        if fixes and not state.get("rounds_exhausted"):
            out.append(
                _act(
                    "submit",
                    "submit_artifact",
                    f"Sửa các issue đã accept ({', '.join(fixes)}) và nộp phiên bản mới với addressed_issues={fixes}.",
                    issue_ids=fixes,
                )
            )
        if not out and not fixes and not approved and not any_deadlock:
            out.append(_act("approve", "approve", f"Nếu hài lòng giữ nguyên v{lv} thì approve(version={lv}); muốn sửa thêm thì submit_artifact.", version=lv))
        return out

    # critic
    if needs_brief(state, speaker):
        return [
            _act(
                "brief",
                "submit_critic_brief",
                f"Mở màn độc lập: TRƯỚC khi đọc bản của author, {profile_of(state)['brief_hint'].lower()} rồi nộp "
                "submit_critic_brief(key_risks, proposed_approach), ngắn gọn. Sau đó get_state sẽ hiện v1 để review.",
            )
        ]
    if not lv:
        return []
    reviewed = any(r["v"] == lv and r["by"] == speaker for r in state["reviews"])
    pending_fix = [i["id"] for i in issues if i["status"] == "fixed_pending_confirm"]
    if not reviewed:
        text = f"Review phiên bản v{lv} bằng review_version(version={lv}, ...)."
        if pending_fix:
            text += f" Kèm confirm/reopen cho: {', '.join(pending_fix)}."
        out.append(_act("review", "review_version", text, version=lv, issue_ids=pending_fix))
    elif pending_fix:
        out.append(
            _act("confirm", "review_version", f"Xác nhận hoặc mở lại các bản sửa trong v{lv}: {', '.join(pending_fix)} (dùng confirmations).", version=lv, issue_ids=pending_fix)
        )
    for i in issues:
        if i["status"] == "rebutted":
            out.append(_act("reply", "reply_to_rebuttal", f"Author bác bỏ issue {i['id']}: withdraw nếu thuyết phục, insist nếu chỉ ra được lỗ hổng cụ thể.", issue_id=i["id"]))
        elif i["status"] == "needs_clarification":
            out.append(_act("answer", "reply_to_rebuttal", f"Author hỏi lại về issue {i['id']}: trả lời (action='answer') hoặc withdraw.", issue_id=i["id"]))
    if not out and not approved and not any(i["status"] in BLOCKING for i in issues):
        out.append(_act("approve", "approve", f"Mọi issue đã đóng: approve(version={lv}) nếu v{lv} đạt yêu cầu, hoặc review_version để nêu issue mới.", version=lv))
    return out


def other_agent(state: dict, speaker: str) -> str:
    return next(a for a in AGENTS if a != speaker)


def waiting_for_human(state: dict) -> bool:
    return state["status"] == "escalated" and not any(pending_actions(state, a) for a in AGENTS)


def instruction(state: dict | None, speaker: str) -> str:
    if state is None:
        return "Chưa có phiên. Hãy nhờ người dùng gọi start_session (xem PROMPTS.md)."
    if state["status"] in ("consensus", "aborted"):
        return f"Phiên đã kết thúc: {state.get('finished_reason') or state['status']}. Gọi export_report để xuất báo cáo, rồi báo người dùng."
    role = role_of(state, speaker)
    acts = pending_actions(state, speaker)
    head = f"Bạn là {role.upper()} ({speaker}). Phiên bản mới nhất: v{latest_v(state)}."
    if acts:
        steps = " ".join(f"{n}) {a['text']}" for n, a in enumerate(acts, 1))
        tail = " Sau khi làm xong, gọi wait_for_turn để chờ lượt tiếp theo."
        if state["status"] == "escalated":
            tail += " (Có điểm deadlock đang chờ người dùng quyết; bạn vẫn xử lý các điểm còn lại.)"
        return f"{head} Việc cần làm ngay: {steps}{tail}"
    if waiting_for_human(state):
        dl = [i["id"] for i in hanging_issues(state)]
        why = "deadlock" if state["finished_reason"] == "deadlock" else "hết số vòng review"
        return (
            f"{head} Đang chờ NGƯỜI DÙNG ({why}). Hãy báo người dùng quyết các điểm {', '.join(dl)} "
            "bằng human_resolve(issue_id, decision, note"
            + (", confirm_code=<mã 4 số người dùng đọc trên đấu trường>" if state["settings"].get("require_human_code") else "")
            + "); sau đó gọi lại get_state."
        )
    other = other_agent(state, speaker)
    return (
        f"{head} Không có việc cho bạn: hãy báo người dùng chuyển sang cửa sổ kia ({other}), "
        "hoặc gọi wait_for_turn để chờ."
    )


def turn_status(state: dict | None, speaker: str) -> dict:
    """Kết quả cho wait_for_turn: ready=True khi speaker có việc, phiên kết thúc,
    chưa có phiên, hoặc cả phòng đang chờ người dùng."""
    if state is None:
        return {"ready": True, "reason": "no_session", "instruction": instruction(None, speaker)}
    acts = pending_actions(state, speaker)
    if acts:
        return {"ready": True, "reason": "your_turn", "pending_actions": acts, "instruction": instruction(state, speaker)}
    if state["status"] in ("consensus", "aborted"):
        return {"ready": True, "reason": "finished", "status": state["status"], "instruction": instruction(state, speaker)}
    if waiting_for_human(state):
        return {"ready": True, "reason": "waiting_for_human", "instruction": instruction(state, speaker)}
    return {"ready": False, "reason": "other_side", "instruction": instruction(state, speaker)}


def view(state: dict | None, speaker: str) -> dict:
    if state is None:
        return {"session": None, "pending_actions": [], "instruction": instruction(None, speaker)}
    role = role_of(state, speaker)
    lv = latest(state)
    lvn = latest_v(state)
    approvals = dict(state["approvals"])
    other_acts = pending_actions(state, other_agent(state, speaker))
    hide = (
        role == "critic"
        and state["settings"].get("hide_author_approval", True)
        and not any(r["v"] == lvn and r["by"] == speaker for r in state["reviews"])
    )
    if hide:
        # Critic chưa review bản mới nhất: không cho biết author đã ký hay chưa, kể cả gián tiếp
        # qua việc author còn hay hết việc "approve".
        approvals[state["roles"]["author"]] = None
        other_acts = [a for a in other_acts if a["action"] != "approve"]
    history = [{k: v[k] for k in ("v", "by", "change_summary", "ts")} for v in state["versions"]]
    blind = needs_brief(state, speaker)
    if blind and lv:
        lv = {"v": lv["v"], "by": lv["by"], "ts": lv["ts"], "content": "(Ẩn cho tới khi bạn nộp submit_critic_brief.)", "change_summary": "(ẩn)"}
        history = [dict(h, change_summary="(ẩn)") for h in history]
    p = profile_of(state)
    out = {
        "session_id": state["session_id"],
        "task": state["task"],
        "guide": {
            "profile": p["name"],
            "label": p["label"],
            "principles": prof.principles(p, role),
            "evidence_hint": p["evidence_hint"],
            "verification": p["verification"]["kind"],
        },
        "you": speaker,
        "your_role": role,
        "roles": state["roles"],
        "status": state["status"],
        "finished_reason": state["finished_reason"],
        "round": f"{len(state['versions'])}/{state['settings']['max_review_rounds']}",
        "settings": state["settings"],
        "latest_version": lv,
        "version_history": history,
        "acceptance_criteria": [{"criterion": n, "text": t} for n, t in enumerate(state.get("acceptance_criteria") or [], 1)],
        "critic_brief": state.get("critic_brief"),
        "approvals": approvals,
        "issues": [dict(i, exchanges=exchanges(i)) for i in state["issues"]],
        "human_decisions": state["human_decisions"],
        "pending_actions": pending_actions(state, speaker),
        "other_side_has_work": bool(other_acts),
        "instruction": instruction(state, speaker),
    }
    if not blind and len(state["versions"]) >= 2 and state["settings"].get("show_diff", True):
        out["diff_from_previous"] = version_diff(state["versions"][-2], state["versions"][-1], granularity=p["diff"])
    return out


_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+(?=\S)")


def diff_units(text: str, granularity: str = "line") -> list[str]:
    """Tách văn bản thành đơn vị so sánh. 'sentence': mỗi câu một dòng (khối code giữ nguyên theo dòng),
    để sửa một chữ trong đoạn văn dài chỉ hiện đúng câu đó thay vì cả đoạn."""
    lines = text.splitlines()
    if granularity != "sentence":
        return lines
    out: list[str] = []
    in_code = False
    for line in lines:
        if line.lstrip().startswith("```"):
            in_code = not in_code
            out.append(line)
        elif in_code or not line.strip():
            out.append(line)
        else:
            out.extend(_SENTENCE_END.split(line))
    return out


def version_diff(prev: dict, cur: dict, max_lines: int = DIFF_MAX_LINES, granularity: str = "line") -> str:
    lines = list(
        difflib.unified_diff(
            diff_units(prev["content"], granularity),
            diff_units(cur["content"], granularity),
            f"v{prev['v']}",
            f"v{cur['v']}",
            n=1,
            lineterm="",
        )
    )
    if len(lines) > max_lines:
        hidden = len(lines) - max_lines
        lines = lines[:max_lines] + [f"... (ẩn {hidden} dòng diff; đọc toàn văn trong latest_version)"]
    return "\n".join(lines) or "(không có thay đổi nội dung)"
