"""Khóa file, ghi đồng thời từ nhiều tiến trình, wait_for_turn và lớp server."""

import asyncio
import json
import multiprocessing as mp
import threading
import time

import pytest

from review_room import rules, server
from review_room.report import render_markdown
from review_room.state import StateStore

from conftest import A, C, RATIONALE


def _worker(path: str, who: str, n: int) -> None:
    s = StateStore(path)
    for k in range(n):
        with s.transaction() as tx:
            tx.state.setdefault("log", []).append(f"{who}-{k}")


def test_concurrent_writes_from_two_processes(tmp_path):
    path = tmp_path / "session.json"
    s = StateStore(path)
    with s.transaction() as tx:
        tx.state = {"log": []}
    n = 60
    ctx = mp.get_context("spawn")
    procs = [ctx.Process(target=_worker, args=(str(path), w, n)) for w in ("claude", "gemini")]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
        assert p.exitcode == 0
    log = json.loads(path.read_text(encoding="utf-8"))["log"]
    assert len(log) == 2 * n
    assert len(set(log)) == 2 * n


def test_transaction_rolls_back_on_error(tmp_path):
    s = StateStore(tmp_path / "s.json")
    with s.transaction() as tx:
        tx.state = {"x": 1}
    with pytest.raises(ValueError):
        with s.transaction() as tx:
            tx.state["x"] = 2
            raise ValueError
    assert s.read() == {"x": 1}


@pytest.fixture
def room(tmp_path, monkeypatch):
    monkeypatch.setenv("REVIEW_ROOM_FILE", str(tmp_path / "session.json"))
    return tmp_path


def call(fn, **kw):
    return json.loads(fn(**kw))


def test_wait_for_turn_times_out_then_wakes(room):
    call(server.start_session, task="t")
    s = StateStore()
    # critic chưa có việc (chưa có v1)
    t0 = time.monotonic()
    res = asyncio.run(server.wait_impl(s, C, 1.5, poll=0.2))
    assert res["ready"] is False and time.monotonic() - t0 >= 1.4

    def later():
        time.sleep(0.6)
        call(server.submit_artifact, speaker=A, content="v1", change_summary="đầu")

    threading.Thread(target=later).start()
    res = asyncio.run(server.wait_impl(s, C, 10, poll=0.2))
    assert res["ready"] and res["reason"] == "your_turn"
    assert res["pending_actions"][0]["action"] == "review"


def test_wait_hard_limit(room):
    call(server.start_session, task="t")
    t0 = time.monotonic()
    res = asyncio.run(server.wait_impl(StateStore(), C, 0, poll=0.1))
    assert not res["ready"] and time.monotonic() - t0 < 2
    assert server.WAIT_HARD_LIMIT == 55


def test_server_errors_are_helpful_not_tracebacks(room):
    res = call(server.get_state, speaker=A)
    assert res["session"] is None and "start_session" in res["instruction"]
    call(server.start_session, task="t")
    res = call(server.submit_artifact, speaker=C, content="x", change_summary="y")
    assert res["ok"] is False and "Sai vai" in res["error"] and res["what_to_do"]
    call(server.submit_artifact, speaker=A, content="v1", change_summary="đầu")
    res = call(server.review_version, speaker=C, version=1, new_issues=[server.NewIssue(severity="blocker", text="Sai kiến trúc ở tầng lưu trữ")], approve=True, rationale=RATIONALE)
    assert res["ok"] is False and "blocker" in res["error"]
    # review lỗi không được lưu nửa chừng
    assert call(server.get_state, speaker=C)["issues"] == []


def test_start_session_archives_previous(room):
    call(server.start_session, task="một")
    res = call(server.start_session, task="hai", author="gemini", critic="claude")
    assert res["archived_previous"] and (room / "archive").exists()
    st = call(server.get_state, speaker="gemini")
    assert st["your_role"] == "author" and st["task"] == "hai"


def test_export_report(room):
    call(server.start_session, task="t", initial_artifact="nội dung")
    call(server.review_version, speaker=C, version=1, approve=True, rationale=RATIONALE)
    call(server.approve, speaker=A, version=1, rationale=RATIONALE)
    res = call(server.export_report)
    text = open(res["path"], encoding="utf-8").read()
    assert "ĐÃ ĐỒNG THUẬN" in text and "nội dung" in text
    assert res["path"].endswith(".md") and "report-" in res["path"]


def test_report_renders_all_outcomes():
    s = rules.new_session("t")
    rules.submit_artifact(s, A, "v1", "đầu")
    rules.review_version(s, C, 1, new_issues=[{"severity": "major", "text": "Thiếu kiểm tra đầu vào"}])
    md = render_markdown(s)
    assert "| I1 | major |" in md


def test_ui_snapshot(room):
    from review_room.ui import snapshot

    assert snapshot(StateStore())["state"] is None
    call(server.start_session, task="t")
    snap = snapshot(StateStore())
    assert snap["ok"] and snap["state"]["task"] == "t"
    assert snap["pending"]["claude"][0]["action"] == "submit_v1"
    assert snap["pending"]["gemini"] == [] and snap["waiting_for_human"] is False


def test_bound_speaker_blocks_impersonation(room, monkeypatch):
    call(server.start_session, task="t")
    call(server.submit_artifact, speaker=A, content="v1", change_summary="đầu")
    monkeypatch.setenv("REVIEW_ROOM_SPEAKER", A)  # tiến trình này là của claude (author)
    for fn, kw in (
        (server.get_state, {"speaker": C}),
        (server.review_version, {"speaker": C, "version": 1}),
        (server.approve, {"speaker": C, "version": 1, "rationale": RATIONALE}),
    ):
        res = call(fn, **kw)
        assert res["ok"] is False and "thuộc 'claude'" in res["error"]
    res = json.loads(asyncio.run(server.wait_for_turn(speaker=C, timeout_seconds=0)))
    assert res["ok"] is False
    assert call(server.get_state, speaker=A)["your_role"] == "author"
    monkeypatch.setenv("REVIEW_ROOM_SPEAKER", "bob")
    assert "không hợp lệ" in call(server.get_state, speaker=A)["error"]


def test_human_resolve_tool_requires_code(room):
    call(server.start_session, task="t", max_exchanges_per_issue=1)
    call(server.submit_artifact, speaker=A, content="v1", change_summary="đầu")
    iid = call(server.review_version, speaker=C, version=1,
               new_issues=[server.NewIssue(severity="major", text="Thiếu xử lý lỗi khi mất mạng")])["new_issues"][0]
    call(server.respond_to_issue, speaker=A, issue_id=iid, action="rebut",
         content="Lý do cụ thể: thay đổi này làm hỏng tương thích ngược với client cũ đang chạy.")
    call(server.reply_to_rebuttal, speaker=C, issue_id=iid, action="insist",
         content="Lập luận của author bỏ sót trường hợp tải cao khi hai tiến trình cùng ghi vào một file.")
    assert call(server.human_resolve, issue_id=iid, decision="theo author")["ok"] is False
    code = StateStore().read()["human_code"]
    res = call(server.human_resolve, issue_id=iid, decision="theo author", confirm_code=code)
    assert res["ok"] and res["status"] == "resolved"
