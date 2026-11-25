"""Các luật giúp critic kỹ hơn: ẩn chữ ký author, diff, cổng tiêu chí, mở màn độc lập, báo cáo."""

import pytest

from review_room import rules
from review_room.metrics import session_metrics
from review_room.report import render_markdown
from review_room.rules import RuleError

from conftest import A, C, RATIONALE, raise_issue

CRIT = ["Chịu được mất mạng giữa chừng", "Vận hành đơn giản, không thêm dịch vụ mới"]


def checks(*passed, evidence="Mục 3 của bản có retry và hàng đợi cục bộ"):
    return [{"criterion": n, "passed": p, "evidence": evidence} for n, p in enumerate(passed, 1)]


# ------------------------------------------------------------ ẩn chữ ký author (ĐX2)


def test_critic_cannot_see_author_approval_before_review(st):
    rules.approve_version(st, A, 1, RATIONALE)
    v = rules.view(st, C)
    assert v["approvals"][A] is None
    # không lộ gián tiếp: author hết việc "approve" thì other_side_has_work vẫn như chưa duyệt
    assert v["other_side_has_work"] is False
    assert rules.view(st, A)["approvals"][A]["v"] == 1  # author vẫn thấy của mình
    rules.review_version(st, C, 1)
    assert rules.view(st, C)["approvals"][A]["v"] == 1  # review xong thì thấy


def test_hidden_approval_does_not_change_consensus(st):
    rules.approve_version(st, A, 1, RATIONALE)
    rules.review_version(st, C, 1, approve=True, rationale=RATIONALE)
    assert st["status"] == "consensus"  # vẫn 0 lượt phụ


def test_author_pending_approve_not_counted_as_work_for_critic(st):
    # author chưa duyệt -> author có việc "approve", nhưng critic không được suy ra điều đó
    assert any(a["action"] == "approve" for a in rules.pending_actions(st, A))
    assert rules.view(st, C)["other_side_has_work"] is False


# ------------------------------------------------------------ diff (ĐX4)


def test_diff_from_previous(st):
    assert "diff_from_previous" not in rules.view(st, C)
    iid = raise_issue(st)
    rules.respond_to_issue(st, A, iid, "accept", "Đúng")
    rules.submit_artifact(st, A, "Kế hoạch v1\nThêm retry ba lần", "Thêm retry", [iid])
    d = rules.view(st, C)["diff_from_previous"]
    assert "+Thêm retry ba lần" in d and "v1" in d and "v2" in d


def test_diff_is_capped():
    prev = {"v": 1, "content": "\n".join(f"a{i}" for i in range(400))}
    cur = {"v": 2, "content": "\n".join(f"b{i}" for i in range(400))}
    out = rules.version_diff(prev, cur, max_lines=50)
    assert len(out.splitlines()) == 51 and "ẩn" in out.splitlines()[-1]


# ------------------------------------------------------------ cổng tiêu chí (ĐX5)


@pytest.fixture
def crit():
    s = rules.new_session("Kế hoạch đồng bộ", author=A, critic=C, acceptance_criteria=CRIT)
    rules.submit_artifact(s, A, "Kế hoạch v1", "Bản đầu")
    return s


def test_criteria_required_and_complete(crit):
    with pytest.raises(RuleError, match="criteria_checks"):
        rules.review_version(crit, C, 1, approve=True, rationale=RATIONALE)
    with pytest.raises(RuleError, match="thiếu tiêu chí: 2"):
        rules.review_version(crit, C, 1, approve=True, rationale=RATIONALE, criteria_checks=checks(True))


def test_failed_criterion_blocks_approve(crit):
    with pytest.raises(RuleError, match="tiêu chí 2 chưa đạt"):
        rules.review_version(crit, C, 1, approve=True, rationale=RATIONALE, criteria_checks=checks(True, False))


def test_criteria_need_evidence_and_valid_numbers(crit):
    with pytest.raises(RuleError, match="thiếu evidence"):
        rules.review_version(crit, C, 1, approve=True, rationale=RATIONALE, criteria_checks=checks(True, True, evidence="  "))
    bad = checks(True, True) + [{"criterion": 3, "passed": True, "evidence": "x"}]
    with pytest.raises(RuleError, match="không tồn tại"):
        rules.review_version(crit, C, 1, approve=True, rationale=RATIONALE, criteria_checks=bad)
    dup = [checks(True)[0], checks(True)[0]]
    with pytest.raises(RuleError, match="lặp"):
        rules.review_version(crit, C, 1, approve=True, rationale=RATIONALE, criteria_checks=dup)


def test_criteria_pass_and_recorded(crit):
    rules.approve_version(crit, A, 1, RATIONALE)  # author không cần chấm tiêu chí
    rules.review_version(crit, C, 1, approve=True, rationale=RATIONALE, criteria_checks=checks(True, True))
    assert crit["status"] == "consensus"
    assert [c["criterion"] for c in crit["approvals"][C]["criteria_checks"]] == [1, 2]
    assert rules.view(crit, A)["acceptance_criteria"][1] == {"criterion": 2, "text": CRIT[1]}


def test_no_criteria_session_unchanged(st):
    rules.review_version(st, C, 1, approve=True, rationale=RATIONALE)
    assert "criteria_checks" not in st["approvals"][C]


def test_criteria_validation_on_create():
    with pytest.raises(RuleError):
        rules.new_session("x", acceptance_criteria=["ok", "  "])


def test_issue_impact_optional(st):
    rules.review_version(st, C, 1, new_issues=[{"severity": "major", "text": "Thiếu retry khi mất mạng giữa chừng", "impact": "Mất dữ liệu người dùng"}])
    assert st["issues"][0]["impact"] == "Mất dữ liệu người dùng"
    raise_issue(st, text="Thiếu log khi đồng bộ thất bại hoàn toàn")
    assert "impact" not in st["issues"][1]


# ------------------------------------------------------------ mở màn độc lập (ĐX6)


@pytest.fixture
def blind():
    s = rules.new_session("Thiết kế kiến trúc đồng bộ", author=A, critic=C, blind_opening=True)
    rules.submit_artifact(s, A, "Bí mật: dùng SQLite", "Bản đầu SQLite")
    return s


def test_blind_hides_v1_until_brief(blind):
    v = rules.view(blind, C)
    assert "SQLite" not in v["latest_version"]["content"] and "SQLite" not in str(v["version_history"])
    assert [a["action"] for a in v["pending_actions"]] == ["brief"]
    with pytest.raises(RuleError, match="submit_critic_brief"):
        rules.review_version(blind, C, 1)
    assert "SQLite" in rules.view(blind, A)["latest_version"]["content"]  # author vẫn thấy


def test_brief_unlocks_review(blind):
    rules.submit_critic_brief(blind, C, "Rủi ro chính là xung đột khi hai thiết bị cùng sửa", "Dùng một CSDL tập trung có khóa lạc quan")
    v = rules.view(blind, C)
    assert "SQLite" in v["latest_version"]["content"]
    assert v["critic_brief"]["by"] == C and rules.view(blind, A)["critic_brief"]
    assert [a["action"] for a in v["pending_actions"]] == ["review"]
    with pytest.raises(RuleError, match="đã nộp"):
        rules.submit_critic_brief(blind, C, "Rủi ro khác nữa rất quan trọng", "Hướng khác nữa cũng hợp lý")


def test_brief_rules(blind, st):
    with pytest.raises(RuleError, match="tối đa"):
        rules.submit_critic_brief(blind, C, "rủi ro " * 100, "hướng giải " * 40)
    with pytest.raises(RuleError):
        rules.submit_critic_brief(blind, A, "Rủi ro chính là xung đột dữ liệu", "Dùng khóa lạc quan cho mỗi ghi chú")
    with pytest.raises(RuleError, match="không bật"):
        rules.submit_critic_brief(st, C, "Rủi ro chính là xung đột dữ liệu", "Dùng khóa lạc quan cho mỗi ghi chú")


def test_brief_before_v1():
    s = rules.new_session("Thiết kế", author=A, critic=C, blind_opening=True)
    assert [a["action"] for a in rules.pending_actions(s, C)] == ["brief"]


# ------------------------------------------------------------ báo cáo và số liệu (ĐX4, ĐX7)


def test_report_keeps_full_rationale_and_criteria(crit):
    long = RATIONALE + " " + "Lưu ý cuối cùng không được cắt mất ở đây." * 30 + " KẾT THÚC."
    rules.review_version(crit, C, 1, approve=True, rationale=long, criteria_checks=checks(True, True))
    md = render_markdown(crit)
    assert "KẾT THÚC." in md
    assert "Tiêu chí 2: đạt" in md and "## Tiêu chí chấp nhận" in md
    assert "## Số liệu chẩn đoán phiên" in md


def test_metrics(st):
    iid = raise_issue(st)
    rules.respond_to_issue(st, A, iid, "rebut", "Retry đã nằm ở tầng thư viện mạng nên kế hoạch không cần lặp lại.")
    rules.reply_to_rebuttal(st, C, iid, "withdraw", "Hợp lý")
    m = session_metrics(st)
    assert m["issues"] == 1 and m["rebutted"] == 1 and m["withdrawn"] == 1 and m["late_issues"] == []


# ------------------------------------------------------------ bài kiểm cài lỗi


def _bench():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("bench", Path(__file__).resolve().parent.parent / "scripts" / "bench.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_bench_builds_v1_case(tmp_path):
    case = tmp_path / "c1"
    case.mkdir()
    (case / "task.md").write_text("Kế hoạch đồng bộ ghi chú", encoding="utf-8")
    (case / "v1.md").write_text("Bản có lỗi cài sẵn", encoding="utf-8")
    (case / "criteria.json").write_text('["Chịu mất mạng", "Vận hành đơn giản"]', encoding="utf-8")
    s = _bench().build_state(case, "gemini", hide=True, diff=True)
    assert s["roles"] == {"author": "claude", "critic": "gemini"}
    assert s["approvals"]["claude"]["v"] == 1  # author ký sẵn
    assert rules.view(s, "gemini")["approvals"]["claude"] is None  # nhưng critic không thấy
    assert [a["action"] for a in rules.pending_actions(s, "gemini")] == ["review"]


def test_bench_builds_regression_case(tmp_path):
    case = tmp_path / "c2"
    case.mkdir()
    (case / "task.md").write_text("Kế hoạch đồng bộ ghi chú", encoding="utf-8")
    (case / "v1.md").write_text("Bản một", encoding="utf-8")
    (case / "v2.md").write_text("Bản một\nPhần sửa có lỗi mới", encoding="utf-8")
    (case / "prior_issues.json").write_text(
        '[{"severity": "major", "text": "Thiếu retry khi mất mạng giữa chừng", "suggestion": "Thêm retry"}]', encoding="utf-8"
    )
    s = _bench().build_state(case, "claude", hide=False, diff=True)
    assert s["roles"]["critic"] == "claude" and len(s["versions"]) == 2
    v = rules.view(s, "claude")
    assert v["approvals"]["gemini"]["v"] == 2  # hide=False: thấy chữ ký
    assert "+Phần sửa có lỗi mới" in v["diff_from_previous"]
    assert s["issues"][0]["status"] == "fixed_pending_confirm"
