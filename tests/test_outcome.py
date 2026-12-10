"""Tài liệu kết quả trận (render_outcome) và export_report xuất kèm nó."""

import json
from pathlib import Path

import pytest

from review_room import server
from review_room.report import render_outcome

from conftest import A, C, RATIONALE

FIXTURE = Path(__file__).parent / "fixtures" / "ui_demo_state.json"


def _demo():
    d = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return d.get("state", d)


def _section(md: str, head: str) -> str:
    """Nội dung một mục (tới tiêu đề kế tiếp cùng cấp hoặc cao hơn)."""
    start = md.index(head)
    level = len(head) - len(head.lstrip("#"))
    ends = [md.find("\n" + "#" * n + " ", start + len(head)) for n in range(1, level + 1)]
    ends = [e for e in ends if e > 0]
    return md[start: min(ends) if ends else len(md)]


def test_outcome_only_states_what_the_session_records():
    md = render_outcome(_demo())
    assert "**Đồng thuận ở v3**" in md and "kèm 1 điểm tồn đọng" in md
    fixed = _section(md, "### 2.2.")
    assert "**I1** · blocker" in fixed and "sửa ở v3" in fixed and "**I3** · major" in fixed
    assert "I2" not in fixed and "I5" not in fixed  # rút lại / tồn đọng không được tính là "đã sửa"
    assert "**I2**" in _section(md, "### 2.3.")
    assert "**I4**" in _section(md, "### 2.4.")
    assert "**I5**" in _section(md, "## 3.")


def test_outcome_is_honest_about_limits():
    md = render_outcome(_demo())
    trust = _section(md, "## 4.")
    assert "không thay cho kiểm chứng" in trust
    assert "I4 do trọng tài chốt" in trust
    # fixture không có tiêu chí chấp nhận: phải nói rõ, không được ghi "đạt"
    assert "không đặt tiêu chí chấp nhận" in md
    assert "Đạt" not in _section(md, "### 2.5.")


def test_outcome_flags_session_without_issues():
    st = _demo()
    st["issues"], st["human_decisions"] = [], []
    md = render_outcome(st)
    assert "không nêu issue nào" in md and "scripts/bench.py" in md


def test_outcome_criteria_table_uses_approval_checks():
    st = _demo()
    st["acceptance_criteria"] = ["Có retry khi mất mạng", "Có test cho gộp xung đột"]
    st["approvals"]["gemini"]["criteria_checks"] = [
        {"criterion": 1, "passed": True, "evidence": "Mục 4 của v3: hàng đợi cục bộ"},
        {"criterion": 2, "passed": True, "evidence": "test_merge.py dòng 12"},
    ]
    md = render_outcome(st)
    assert "**2/2 đạt**" in md and "test_merge.py dòng 12" in md
    assert "do agent tự ghi" in md and "không xác minh" in md


def test_outcome_non_consensus_does_not_claim_success():
    st = _demo()
    st["status"], st["finished_reason"] = "aborted", "Người dùng dừng"
    md = render_outcome(st)
    assert "Trận đã dừng trước khi đồng thuận" in md and "Đồng thuận ở" not in md


@pytest.fixture
def room(tmp_path, monkeypatch):
    monkeypatch.setenv("REVIEW_ROOM_FILE", str(tmp_path / "session.json"))
    monkeypatch.delenv("REVIEW_ROOM_SPEAKER", raising=False)
    return tmp_path


def call(fn, **kw):
    return json.loads(fn(**kw))


def test_export_report_writes_outcome_and_labels_recommendations(room):
    call(server.start_session, task="Kế hoạch đồng bộ", initial_artifact="nội dung")
    call(server.review_version, speaker=C, version=1, approve=True, rationale=RATIONALE)
    call(server.approve, speaker=A, version=1, rationale=RATIONALE)

    res = call(server.export_report)
    out = Path(res["outcome_path"])
    assert out.name.startswith("outcome-") and out.exists()
    assert "Chưa có. Agent" in out.read_text(encoding="utf-8")

    res = call(server.export_report, recommendations="- Đo độ trễ thật trước khi chọn SQLite.", speaker=A)
    text = Path(res["outcome_path"]).read_text(encoding="utf-8")
    assert "Ý kiến của `claude`, chưa kiểm chứng" in text and "Đo độ trễ thật" in text
    state = call(server.get_state, speaker=A)
    assert res["ok"] and Path(res["path"]).exists() and state  # báo cáo đầy đủ vẫn được ghi
