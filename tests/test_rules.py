import json

import pytest

from review_room import rules
from review_room.rules import RuleError
from review_room.words import count_words

from conftest import A, C, RATIONALE, REASON, REASON2, raise_issue


def issue(s, iid):
    return rules.get_issue(s, iid)


# ------------------------------------------------------------ máy trạng thái


def test_accept_fix_confirm_path(st):
    iid = raise_issue(st)
    assert issue(st, iid)["status"] == "open"
    rules.respond_to_issue(st, A, iid, "accept", "Đúng, sẽ sửa")
    assert issue(st, iid)["status"] == "accepted"
    rules.submit_artifact(st, A, "Kế hoạch v2", "Thêm retry", [iid])
    assert issue(st, iid)["status"] == "fixed_pending_confirm"
    rules.review_version(st, C, 2, confirmations=[{"issue_id": iid, "action": "confirm"}])
    assert issue(st, iid)["status"] == "resolved"
    for e in issue(st, iid)["thread"]:
        assert e["by"] and e["ts"]


def test_rebut_then_withdraw(st):
    iid = raise_issue(st)
    rules.respond_to_issue(st, A, iid, "rebut", REASON)
    assert issue(st, iid)["status"] == "rebutted"
    rules.reply_to_rebuttal(st, C, iid, "withdraw", "Hợp lý")
    assert issue(st, iid)["status"] == "withdrawn"


def test_rebut_insist_accept(st):
    iid = raise_issue(st)
    rules.respond_to_issue(st, A, iid, "rebut", REASON)
    rules.reply_to_rebuttal(st, C, iid, "insist", REASON2)
    assert issue(st, iid)["status"] == "insisted"
    rules.respond_to_issue(st, A, iid, "accept")
    assert issue(st, iid)["status"] == "accepted"


def test_clarify_answer_returns_to_open(st):
    iid = raise_issue(st)
    rules.respond_to_issue(st, A, iid, "clarify", "Bạn muốn retry ở tầng nào, client hay server, và bao nhiêu lần?")
    assert issue(st, iid)["status"] == "needs_clarification"
    assert any(a["action"] == "answer" for a in rules.pending_actions(st, C))
    rules.reply_to_rebuttal(st, C, iid, "answer", "Retry ở tầng client, tối đa ba lần với backoff tăng dần mỗi lần.")
    assert issue(st, iid)["status"] == "open"


def test_deadlock_after_max_exchanges(st):
    iid = raise_issue(st)
    rules.respond_to_issue(st, A, iid, "rebut", REASON)  # 1
    rules.reply_to_rebuttal(st, C, iid, "insist", REASON2)  # 2
    rules.respond_to_issue(st, A, iid, "rebut", "Tải cao đã được xử lý bằng khóa file nên không có ghi đè dữ liệu.")  # 3
    assert issue(st, iid)["status"] == "rebutted"
    rules.reply_to_rebuttal(st, C, iid, "insist", "Khóa file không giải quyết độ trễ khi hàng đợi chờ khóa kéo dài nhiều giây.")  # 4 > 3
    assert issue(st, iid)["status"] == "deadlocked"
    assert st["status"] == "escalated" and st["finished_reason"] == "deadlock"
    assert rules.pending_actions(st, A) == [] and rules.pending_actions(st, C) == []
    assert rules.waiting_for_human(st)
    with pytest.raises(RuleError):
        rules.respond_to_issue(st, A, iid, "accept")


def test_reopen(st):
    iid = raise_issue(st)
    rules.respond_to_issue(st, A, iid, "accept")
    rules.submit_artifact(st, A, "v2", "Sửa", [iid])
    rules.review_version(st, C, 2, confirmations=[{"issue_id": iid, "action": "reopen", "content": "Retry vẫn chưa có backoff nên sẽ dội tải lên server khi lỗi."}])
    assert issue(st, iid)["status"] == "open"
    assert rules.pending_actions(st, A)[0]["action"] == "respond"
    rules.respond_to_issue(st, A, iid, "accept")
    rules.submit_artifact(st, A, "v3", "Thêm backoff", [iid])
    with pytest.raises(RuleError, match="lý do"):
        rules.review_version(st, C, 3, confirmations=[{"issue_id": iid, "action": "reopen", "content": "chưa"}])


def test_rebut_requires_reason(st):
    iid = raise_issue(st)
    with pytest.raises(RuleError, match="lý do cụ thể"):
        rules.respond_to_issue(st, A, iid, "rebut", "Không đúng")


def test_insist_cannot_repeat(st):
    iid = raise_issue(st, text="Thiếu xử lý lỗi khi mất kết nối mạng giữa chừng lúc đồng bộ dữ liệu")
    rules.respond_to_issue(st, A, iid, "rebut", REASON)
    with pytest.raises(RuleError, match="lặp lại"):
        rules.reply_to_rebuttal(st, C, iid, "insist", "Thiếu xử lý lỗi khi mất kết nối mạng giữa chừng lúc đồng bộ dữ liệu")


def test_word_limit(st):
    iid = raise_issue(st)
    long = " ".join(["từ"] * 401)
    with pytest.raises(RuleError, match="vượt giới hạn 400"):
        rules.respond_to_issue(st, A, iid, "rebut", long)


def test_vietnamese_word_count():
    assert count_words("Hợp lý — nhưng  chưa\nđủ.") == 5  # "—" không phải từ
    import unicodedata

    assert count_words(unicodedata.normalize("NFD", "tiếng Việt")) == 2


# ------------------------------------------------------------ đồng thuận


def test_critic_cannot_approve_with_blocker(st):
    raise_issue(st, severity="blocker")
    with pytest.raises(RuleError, match="blocker/major"):
        rules.approve_version(st, C, 1, RATIONALE)


def test_critic_approve_with_minor_is_outstanding(st):
    iid = raise_issue(st, severity="minor")
    res = rules.approve_version(st, C, 1, RATIONALE)
    assert res["accepted_with_outstanding"] == [iid]
    assert "tồn đọng" in st["approvals"][C]["note"]
    assert issue(st, iid)["status"] == "deferred"
    res = rules.approve_version(st, A, 1, RATIONALE)
    assert res["consensus"] and st["status"] == "consensus"


def test_full_consensus_and_reset_on_new_version(st):
    rules.review_version(st, C, 1)
    rules.approve_version(st, A, 1, RATIONALE)
    rules.submit_artifact(st, A, "v2", "Sửa câu chữ")
    assert st["approvals"] == {A: None, C: None}
    rules.review_version(st, C, 2, approve=True, rationale=RATIONALE)
    assert st["status"] == "active"
    rules.approve_version(st, A, 2, RATIONALE)
    assert st["status"] == "consensus"
    with pytest.raises(RuleError, match="kết thúc"):
        rules.submit_artifact(st, A, "v3", "x")


def test_approve_requires_rationale_and_latest(st):
    rules.review_version(st, C, 1)
    with pytest.raises(RuleError, match="rationale"):
        rules.approve_version(st, C, 1, "OK")
    rules.submit_artifact(st, A, "v2", "đổi")
    with pytest.raises(RuleError, match="mới nhất"):
        rules.approve_version(st, A, 1, RATIONALE)


def test_critic_must_review_before_approve(st):
    with pytest.raises(RuleError, match="chưa review"):
        rules.approve_version(st, C, 1, RATIONALE)


def test_review_with_failed_approve_is_atomic_at_caller():
    # review_version ném lỗi nếu approve không hợp lệ -> server không lưu gì.
    s = rules.new_session("t")
    rules.submit_artifact(s, A, "v1", "đầu")
    with pytest.raises(RuleError):
        rules.review_version(s, C, 1, new_issues=[{"severity": "blocker", "text": "Sai hoàn toàn phần kiến trúc"}], approve=True, rationale=RATIONALE)


def test_deadlocked_issue_blocks_consensus_until_human(st):
    iid = raise_issue(st, severity="minor")
    rules.respond_to_issue(st, A, iid, "rebut", REASON)
    rules.reply_to_rebuttal(st, C, iid, "insist", REASON2)
    rules.respond_to_issue(st, A, iid, "rebut", "Tải cao đã được xử lý bằng khóa file nên không có ghi đè dữ liệu.")
    rules.reply_to_rebuttal(st, C, iid, "insist", "Khóa file không giải quyết độ trễ khi hàng đợi chờ khóa kéo dài nhiều giây.")
    rules.approve_version(st, C, 1, RATIONALE)  # minor: được approve
    rules.approve_version(st, A, 1, RATIONALE)
    assert st["status"] == "escalated"  # deadlock chặn đồng thuận
    rules.human_resolve(st, iid, "theo author", "Khóa file là đủ cho quy mô này", confirm_code=st["human_code"])
    assert issue(st, iid)["status"] == "resolved"
    assert "human_code" not in st  # phiên chạy lại: mã bị bỏ
    assert st["status"] == "active"
    assert st["approvals"] == {A: None, C: None}  # hai bên phải xác nhận lại
    assert [a["action"] for a in rules.pending_actions(st, A)] == ["approve"]
    rules.approve_version(st, A, 1, RATIONALE)
    rules.approve_version(st, C, 1, RATIONALE)
    assert st["status"] == "consensus"
    assert st["human_decisions"][0]["issue_id"] == iid


def deadlock(s, iid):
    rules.respond_to_issue(s, A, iid, "rebut", REASON)
    rules.reply_to_rebuttal(s, C, iid, "insist", REASON2)
    rules.respond_to_issue(s, A, iid, "rebut", "Tải cao đã được xử lý bằng khóa file nên không có ghi đè dữ liệu.")
    rules.reply_to_rebuttal(s, C, iid, "insist", "Khóa file không giải quyết độ trễ khi hàng đợi chờ khóa kéo dài nhiều giây.")
    assert issue(s, iid)["status"] == "deadlocked"


def test_human_resolve_requires_change(st):
    iid = raise_issue(st)
    deadlock(st, iid)
    rules.human_resolve(st, iid, "theo critic", requires_change=True, confirm_code=st["human_code"])
    assert issue(st, iid)["status"] == "accepted"
    assert rules.pending_actions(st, A)[0]["action"] == "submit"


def test_human_resolve_only_for_deadlock(st):
    iid = raise_issue(st)
    with pytest.raises(RuleError, match="chưa cần trọng tài"):
        rules.human_resolve(st, iid, "theo author")
    assert issue(st, iid)["status"] == "open" and not st["human_decisions"]


def test_human_resolve_needs_code(st):
    iid = raise_issue(st)
    deadlock(st, iid)
    code = st["human_code"]
    assert len(code) == 4 and code.isdigit()
    for bad in (None, "", "xxxx"):
        with pytest.raises(RuleError, match="confirm_code"):
            rules.human_resolve(st, iid, "theo author", confirm_code=bad)
    # mã không lộ qua get_state / wait_for_turn
    for who in (A, C):
        assert code not in json.dumps(rules.view(st, who), ensure_ascii=False)
        assert code not in json.dumps(rules.turn_status(st, who), ensure_ascii=False)
    rules.human_resolve(st, iid, "theo author", confirm_code=code)
    assert issue(st, iid)["status"] == "resolved"


def test_human_code_can_be_disabled():
    s = rules.new_session("t", max_exchanges_per_issue=1, require_human_code=False)
    rules.submit_artifact(s, A, "v1", "đầu")
    iid = raise_issue(s)
    rules.respond_to_issue(s, A, iid, "rebut", REASON)
    rules.reply_to_rebuttal(s, C, iid, "insist", REASON2)
    assert issue(s, iid)["status"] == "deadlocked"
    rules.human_resolve(s, iid, "theo author")
    assert issue(s, iid)["status"] == "resolved"


def test_exchanges_reset_after_human_decision(st):
    iid = raise_issue(st)
    deadlock(st, iid)
    rules.human_resolve(st, iid, "theo critic", requires_change=True, confirm_code=st["human_code"])
    assert rules.exchanges(issue(st, iid)) == 0
    rules.submit_artifact(st, A, "v2", "sửa theo trọng tài", [iid])
    rules.review_version(st, C, 2, confirmations=[{"issue_id": iid, "action": "reopen", "content": REASON2}])
    # trước đây: reopen làm deadlock ngay vì bộ đếm cũ vẫn vượt mức
    assert issue(st, iid)["status"] == "open"
    assert st["status"] == "active"


# ------------------------------------------------------------ vai & quyền


@pytest.mark.parametrize(
    "call",
    [
        lambda s: rules.submit_artifact(s, C, "x", "y"),
        lambda s: rules.review_version(s, A, 1),
        lambda s: rules.respond_to_issue(s, C, "I1", "accept"),
        lambda s: rules.reply_to_rebuttal(s, A, "I1", "withdraw"),
    ],
)
def test_role_enforcement(st, call):
    raise_issue(st)
    with pytest.raises(RuleError, match="Sai vai"):
        call(st)


def test_invalid_speaker(st):
    with pytest.raises(RuleError, match="không hợp lệ"):
        rules.view(st, "gpt")


def test_wrong_turn_messages(st):
    iid = raise_issue(st)
    with pytest.raises(RuleError) as e:
        rules.reply_to_rebuttal(st, C, iid, "insist", REASON2)
    assert "AUTHOR" in e.value.hint


def test_cannot_submit_with_unanswered_issue(st):
    raise_issue(st)
    with pytest.raises(RuleError, match="chưa được bạn phản hồi"):
        rules.submit_artifact(st, A, "v2", "sửa")


def test_addressed_must_be_accepted(st):
    iid = raise_issue(st)
    rules.respond_to_issue(st, A, iid, "rebut", REASON)
    with pytest.raises(RuleError, match="accept"):
        rules.submit_artifact(st, A, "v2", "sửa", [iid])


def test_swapped_roles():
    s = rules.new_session("t", author=C, critic=A)
    assert rules.pending_actions(s, C)[0]["action"] == "submit_v1"
    assert rules.pending_actions(s, A) == []
    with pytest.raises(RuleError):
        rules.new_session("t", author=A, critic=A)


def test_initial_artifact_goes_to_critic_first():
    s = rules.new_session("t", initial_artifact="bản có sẵn")
    assert s["versions"][0]["v"] == 1
    assert rules.pending_actions(s, C)[0]["action"] == "review"


# ------------------------------------------------------------ giới hạn vòng


def test_max_rounds_escalates(st):
    # max_review_rounds=4 trong fixture
    for v in range(2, 5):
        rules.submit_artifact(st, A, f"v{v}", "đổi")
    iid = raise_issue(st)
    rules.respond_to_issue(st, A, iid, "accept")
    res = rules.submit_artifact(st, A, "v5", "sửa", [iid])
    assert res["ok"] is False and res["escalated"]
    assert st["status"] == "escalated" and st["finished_reason"] == "max_rounds"
    assert res["hanging_issues"] == [iid]
    assert len(st["versions"]) == 4
    assert rules.waiting_for_human(st)
    rules.human_resolve(st, iid, "chấp nhận như hiện tại", confirm_code=st["human_code"])
    assert st["status"] == "active"


def test_abort(st):
    rules.abort_session(st, "người dùng đổi ý")
    assert st["status"] == "aborted"
    assert rules.pending_actions(st, A) == []
    assert "kết thúc" in rules.instruction(st, A)


def test_instruction_when_idle(st):
    rules.review_version(st, C, 1)
    rules.approve_version(st, C, 1, RATIONALE)
    rules.approve_version(st, A, 1, RATIONALE)
    s2 = rules.new_session("t")
    rules.submit_artifact(s2, A, "v1", "đầu")
    rules.approve_version(s2, A, 1, RATIONALE)
    assert "cửa sổ kia" in rules.instruction(s2, A)
