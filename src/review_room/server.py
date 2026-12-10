"""MCP server `agents-debate` (stdio).

Tuyệt đối không in gì ra stdout: stdout là kênh giao thức MCP. Log đi ra
stderr và file `server.log` cạnh file trạng thái.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Literal

from filelock import Timeout
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

from . import profiles, rules
from .report import render_markdown, render_outcome
from .rules import RuleError
from .state import StateCorrupt, StateStore

log = logging.getLogger("review_room")

Speaker = Literal["claude", "gemini"]
WAIT_HARD_LIMIT = 55
POLL_INTERVAL = 1.0

mcp = FastMCP(
    "agents-debate",
    instructions=(
        "Phòng phản biện có luật giữa hai agent (author và critic). "
        "Luôn gọi get_state(speaker) trước mỗi hành động và làm đúng pending_actions; "
        "xong thì gọi wait_for_turn(speaker). speaker='claude' nếu bạn chạy trong Claude Code, "
        "'gemini' nếu bạn chạy trong Antigravity."
    ),
)


class NewIssue(BaseModel):
    severity: Literal["blocker", "major", "minor", "nit"]
    text: str = Field(description="Chỗ nào sai và vì sao, cụ thể.")
    suggestion: str = Field("", description="Gợi ý sửa.")
    impact: str = Field("", description="Hậu quả thực tế nếu giữ nguyên (nên điền cho blocker/major).")


class CriterionCheck(BaseModel):
    criterion: int = Field(description="Số thứ tự tiêu chí (1..k) trong acceptance_criteria.")
    passed: bool
    evidence: str = Field(description="Dẫn chứng cụ thể: mục nào của bản, file/dòng nào.")


class Confirmation(BaseModel):
    issue_id: str
    action: Literal["confirm", "reopen"]
    content: str = Field("", description="Bắt buộc có lý do khi reopen.")


def bound_speaker() -> str | None:
    """Danh tính gắn với tiến trình này qua REVIEW_ROOM_SPEAKER (đặt trong cấu hình MCP của từng ứng dụng)."""
    raw = (os.environ.get("REVIEW_ROOM_SPEAKER") or "").strip().lower()
    return raw or None


def _as(speaker: str) -> str:
    """Chặn một bên gọi tool dưới danh nghĩa bên kia khi tiến trình đã gắn danh tính."""
    bound = bound_speaker()
    if bound is None:
        return speaker
    if bound not in rules.AGENTS:
        raise RuleError(
            f"REVIEW_ROOM_SPEAKER='{bound}' không hợp lệ.",
            "Sửa cấu hình MCP: REVIEW_ROOM_SPEAKER phải là 'claude' hoặc 'gemini'.",
        )
    if speaker != bound:
        raise RuleError(
            f"Tiến trình MCP này thuộc '{bound}', không được hành động với speaker='{speaker}'.",
            f"Dùng speaker='{bound}'. Việc của '{speaker}' phải do chính ứng dụng đó làm.",
        )
    return speaker


def profile_dirs() -> list[Path]:
    """Nơi đặt profile tự định nghĩa: <thư mục file trạng thái>/profiles và các thư mục trong REVIEW_ROOM_PROFILES."""
    dirs = [store().dir / "profiles"]
    for raw in (os.environ.get("REVIEW_ROOM_PROFILES") or "").split(os.pathsep):
        if raw.strip():
            dirs.append(Path(raw.strip()).expanduser())
    return dirs


def resolve_profile(name: str) -> dict:
    found, errors = profiles.load_all(profile_dirs())
    key = (name or profiles.DEFAULT).strip().lower()
    if key not in found:
        raise RuleError(
            f"Không có profile '{name}'. Có sẵn: {', '.join(sorted(found))}."
            + (f" (File profile lỗi bị bỏ qua: {'; '.join(errors)})" if errors else ""),
            "Gọi list_profiles để xem mô tả từng profile, hoặc thêm file JSON vào thư mục profiles (xem README).",
        )
    return found[key]


def store() -> StateStore:
    # Tạo mỗi lần gọi để luôn theo REVIEW_ROOM_FILE hiện tại (rẻ).
    return StateStore()


def _dump(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _guard(fn: Callable[[], Any]) -> str:
    try:
        return _dump(fn())
    except RuleError as e:
        return _dump({"ok": False, "error": e.message, "what_to_do": e.hint or "Gọi get_state để xem việc cần làm."})
    except Timeout:
        return _dump(
            {
                "ok": False,
                "error": "Không lấy được khóa file trạng thái sau 15 giây.",
                "what_to_do": "Bên kia có thể đang ghi; thử lại. Nếu kéo dài, xóa file .lock cạnh session.json khi chắc chắn không tiến trình nào đang chạy.",
            }
        )
    except StateCorrupt as e:
        return _dump({"ok": False, "error": str(e), "what_to_do": "Khôi phục từ thư mục archive/ hoặc gọi start_session để tạo phiên mới."})
    except Exception as e:  # không để traceback thô lọt ra agent
        log.exception("Lỗi không mong đợi")
        return _dump({"ok": False, "error": f"Lỗi nội bộ: {type(e).__name__}: {e}", "what_to_do": "Xem server.log cạnh file trạng thái; báo người dùng."})


def _mutate(op: Callable[[dict | None], dict], speaker: str | None = None) -> dict:
    with store().transaction() as tx:
        result = op(tx.state)
        if speaker and tx.state is not None:
            result["pending_actions"] = rules.pending_actions(tx.state, speaker)
            result["instruction"] = rules.instruction(tx.state, speaker)
        elif tx.state is not None:
            result["session_status"] = tx.state["status"]
        return result


# ------------------------------------------------------------------ tools


@mcp.tool()
def start_session(
    task: str,
    author: Speaker = "claude",
    critic: Speaker = "gemini",
    initial_artifact: str | None = None,
    max_review_rounds: int = 6,
    max_exchanges_per_issue: int | None = None,
    max_words_per_message: int = 400,
    acceptance_criteria: list[str] | None = None,
    blind_opening: bool = False,
    require_human_code: bool = True,
    profile: str = "general",
) -> str:
    """Tạo phiên phản biện mới (phiên cũ được chép vào archive/). Nếu có initial_artifact thì nó là v1; không thì author tạo v1.
    acceptance_criteria: danh sách tiêu chí đánh số 1..k; critic phải chấm từng tiêu chí khi approve.
    blind_opening: critic nộp submit_critic_brief trước khi được đọc v1 (nên bật cho bài toán thiết kế mở).
    require_human_code: human_resolve phải kèm mã 4 số chỉ hiện trên đấu trường (mặc định bật).
    profile: lĩnh vực của phiên (dev, content, strategy, general hoặc profile tự định nghĩa; xem list_profiles). Quyết định nguyên tắc
    của hai bên, thang mức độ, kiểu diff và max_exchanges_per_issue mặc định (bỏ trống để dùng mặc định của profile)."""

    def run():
        s = store()
        chosen = resolve_profile(profile)
        with s.transaction() as tx:
            new = rules.new_session(
                task, author, critic, initial_artifact, max_review_rounds, max_exchanges_per_issue, max_words_per_message,
                acceptance_criteria=acceptance_criteria, blind_opening=blind_opening,
                require_human_code=require_human_code, profile=chosen,
            )
            archived = s.archive_current()
            tx.state = new
            return {
                "ok": True,
                "session_id": new["session_id"],
                "state_file": str(s.path),
                "archived_previous": str(archived) if archived else None,
                "roles": new["roles"],
                "profile": chosen["name"],
                "max_exchanges_per_issue": new["settings"]["max_exchanges_per_issue"],
                "next": (
                    f"Mở cửa sổ AUTHOR ({author}) và CRITIC ({critic}), dán prompt mở đầu trong PROMPTS.md. "
                    + ("v1 đã có sẵn: critic review trước." if new["versions"] else "Author tạo v1 trước.")
                ),
            }

    return _guard(run)


@mcp.tool()
def list_profiles() -> str:
    """Liệt kê các profile lĩnh vực (dev, content, strategy, general và profile tự định nghĩa): mô tả, thang mức độ, cách nghiệm thu,
    và mẫu tiêu chí chấp nhận theo loại việc. Gọi trước start_session để chọn profile và rút acceptance_criteria."""

    def run():
        found, errors = profiles.load_all(profile_dirs())
        return {
            "ok": True,
            "default": profiles.DEFAULT,
            "custom_dirs": [str(d) for d in profile_dirs()],
            "profiles": [profiles.summary(p) for p in found.values()],
            "errors": errors,
        }

    return _guard(run)


@mcp.tool()
def get_state(speaker: Speaker) -> str:
    """Xem trạng thái phiên từ góc nhìn của bạn: nhiệm vụ, vai trò, phiên bản mới nhất, issue, pending_actions và instruction."""
    return _guard(lambda: rules.view(store().read(), _as(speaker)))


@mcp.tool()
def submit_artifact(speaker: Speaker, content: str, change_summary: str, addressed_issues: list[str] | None = None) -> str:
    """(AUTHOR) Nộp toàn văn phiên bản mới. change_summary bắt buộc. addressed_issues: các issue đã accept và đã sửa trong bản này."""
    return _guard(lambda: _mutate(lambda st: rules.submit_artifact(st, _as(speaker), content, change_summary, addressed_issues), speaker))


@mcp.tool()
def review_version(
    speaker: Speaker,
    version: int,
    new_issues: list[NewIssue] | None = None,
    confirmations: list[Confirmation] | None = None,
    approve: bool = False,
    rationale: str | None = None,
    criteria_checks: list[CriterionCheck] | None = None,
) -> str:
    """(CRITIC) Review phiên bản mới nhất: nêu issue mới, confirm/reopen bản sửa, và approve nếu đủ điều kiện (cần rationale;
    nếu phiên có acceptance_criteria thì cần criteria_checks cho từng tiêu chí). Lỗi cần sửa phải thành issue, không ghi trong rationale."""
    issues = [i.model_dump() for i in new_issues or []]
    confs = [c.model_dump() for c in confirmations or []]
    checks = [c.model_dump() for c in criteria_checks] if criteria_checks else None
    return _guard(lambda: _mutate(lambda st: rules.review_version(st, _as(speaker), version, issues, confs, approve, rationale, checks), speaker))


@mcp.tool()
def submit_critic_brief(speaker: Speaker, key_risks: str, proposed_approach: str) -> str:
    """(CRITIC, chỉ khi phiên bật blind_opening) Trước khi đọc bản của author: nộp các rủi ro trọng yếu và hướng giải bạn tự nghĩ (tổng ≤150 từ)."""
    return _guard(lambda: _mutate(lambda st: rules.submit_critic_brief(st, _as(speaker), key_risks, proposed_approach), speaker))


@mcp.tool()
def respond_to_issue(speaker: Speaker, issue_id: str, action: Literal["accept", "rebut", "clarify"], content: str = "") -> str:
    """(AUTHOR) Trả lời một issue: accept (sẽ sửa), rebut (bác bỏ, bắt buộc lý do cụ thể), clarify (hỏi lại critic)."""
    return _guard(lambda: _mutate(lambda st: rules.respond_to_issue(st, _as(speaker), issue_id, action, content), speaker))


@mcp.tool()
def reply_to_rebuttal(speaker: Speaker, issue_id: str, action: Literal["withdraw", "insist", "answer"], content: str = "") -> str:
    """(CRITIC) Đáp lại author: withdraw (rút issue), insist (chỉ ra lỗ hổng cụ thể trong lập luận bác bỏ), answer (trả lời câu hỏi clarify)."""
    return _guard(lambda: _mutate(lambda st: rules.reply_to_rebuttal(st, _as(speaker), issue_id, action, content), speaker))


@mcp.tool()
def approve(speaker: Speaker, version: int, rationale: str, criteria_checks: list[CriterionCheck] | None = None) -> str:
    """Duyệt phiên bản mới nhất. rationale bắt buộc: vài câu nói rõ đã kiểm tra những gì. Critic: nếu phiên có acceptance_criteria
    thì gửi criteria_checks cho từng tiêu chí. Đồng thuận khi cả hai bên duyệt cùng phiên bản và không còn issue treo."""
    checks = [c.model_dump() for c in criteria_checks] if criteria_checks else None
    return _guard(lambda: _mutate(lambda st: rules.approve_version(st, _as(speaker), version, rationale, checks), speaker))


@mcp.tool()
async def wait_for_turn(speaker: Speaker, timeout_seconds: int = 45) -> str:
    """Chờ (poll mỗi 1 giây, tối đa 55 giây) đến khi bạn có việc, phiên kết thúc, hoặc cả phòng chờ người dùng. Trả về ready kèm instruction."""
    try:
        _as(speaker)
        return _dump(await wait_impl(store(), speaker, timeout_seconds))
    except Exception as e:
        exc = e
        return _guard(lambda: _raise(exc))


def _raise(exc: BaseException):
    raise exc


async def wait_impl(s: StateStore, speaker: str, timeout_seconds: float, poll: float = POLL_INTERVAL) -> dict:
    timeout = max(0.0, min(float(timeout_seconds), WAIT_HARD_LIMIT))
    start = time.monotonic()
    while True:
        state = await asyncio.to_thread(s.read)
        res = rules.turn_status(state, speaker)
        waited = round(time.monotonic() - start, 1)
        if res["ready"] or waited >= timeout:
            res["waited_seconds"] = waited
            if not res["ready"]:
                res["instruction"] = (
                    f"Hết {timeout:g} giây mà bên kia chưa xong. Gọi lại wait_for_turn (vài lần); "
                    "nếu vẫn không có gì, báo người dùng sang cửa sổ kia nhắc bên kia làm tiếp."
                )
            return res
        await asyncio.sleep(poll)


@mcp.tool()
def human_resolve(issue_id: str, decision: str, note: str = "", requires_change: bool = False, confirm_code: str = "") -> str:
    """(NGƯỜI DÙNG) Chốt một issue deadlocked (hoặc còn treo khi hết số vòng): 'theo author', 'theo critic', hoặc phương án khác.
    requires_change=true nếu author phải sửa theo quyết định. confirm_code: mã 4 số NGƯỜI DÙNG đọc trên đấu trường và đưa cho bạn;
    agent không được tự tìm mã."""
    return _guard(lambda: _mutate(lambda st: rules.human_resolve(st, issue_id, decision, note, requires_change, confirm_code)))


@mcp.tool()
def abort_session(reason: str) -> str:
    """Dừng phiên sớm, kèm lý do."""
    return _guard(lambda: _mutate(lambda st: rules.abort_session(st, reason)))


@mcp.tool()
def export_report(
    format: Literal["markdown"] = "markdown",
    recommendations: str | None = None,
    speaker: Speaker | None = None,
) -> str:
    """Xuất hai file markdown cạnh file trạng thái:
    - report-<session_id>.md: nhật ký đầy đủ (phiên bản cuối, bảng issue, tồn đọng, quyết định người dùng);
    - outcome-<session_id>.md: tài liệu ngắn "trận này đạt được gì", dựng từ dữ liệu phiên (kết luận, đã sửa,
      chưa đạt, độ tin cậy, đề xuất bước tiếp).
    recommendations (tùy chọn): đề xuất bổ sung của agent, in vào mục riêng ghi rõ là ý kiến chưa kiểm chứng.
    Chỉ viết điều rút ra từ trận đấu; không lặp lại phần dữ kiện; mỗi đề xuất kèm lý do. Gửi lại sẽ ghi đè."""

    def run():
        s = store()
        if recommendations is not None and recommendations.strip():
            who = _as(speaker) if speaker else (bound_speaker() or "claude")
            with s.transaction() as tx:
                if tx.state is None:
                    raise RuleError("Chưa có phiên nào để xuất báo cáo.")
                tx.state["recommendations"] = {"by": who, "text": recommendations.strip(), "ts": rules.now()}
        state = s.read()
        if state is None:
            raise RuleError("Chưa có phiên nào để xuất báo cáo.")
        path = s.dir / f"report-{state['session_id']}.md"
        path.write_text(render_markdown(state), encoding="utf-8")
        outcome = s.dir / f"outcome-{state['session_id']}.md"
        outcome.write_text(render_outcome(state), encoding="utf-8")
        return {"ok": True, "path": str(path), "outcome_path": str(outcome), "status": state["status"]}

    return _guard(run)


# ------------------------------------------------------------------ main


def _setup_logging() -> None:
    # Windows mặc định cp1252 cho stderr: log tiếng Việt sẽ lỗi mã hóa.
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(process)d %(levelname)s %(name)s: %(message)s")
    err = logging.StreamHandler(sys.stderr)
    err.setFormatter(fmt)
    root.addHandler(err)
    try:
        fh = logging.FileHandler(store().dir / "server.log", encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass


def main() -> None:
    _setup_logging()
    log.info("agents-debate khởi động, file trạng thái: %s, speaker gắn: %s", store().path, bound_speaker() or "(không)")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
