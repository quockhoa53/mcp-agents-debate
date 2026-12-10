"""Profile lĩnh vực: dữ liệu có sẵn, profile tự định nghĩa, cách luật dùng profile."""

import json
from pathlib import Path

import pytest

from review_room import profiles, rules, server
from review_room.rules import RuleError

from conftest import A, C, RATIONALE

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("name", list(profiles.BUILTIN))
def test_builtins_valid_and_principles_complete(name):
    p = profiles.validate(profiles.builtin(name))
    critic, author = profiles.principles(p, "critic"), profiles.principles(p, "author")
    assert "criteria_checks" in critic and "withdraw" in critic
    assert "submit_artifact" in author and "addressed_issues" in author
    for sev in profiles.SEVERITY_KEYS:
        assert p["severity"][sev] in critic
    assert p["label"] in critic and p["evidence_hint"] in critic


def test_content_profile_guards_against_bland_consensus():
    p = profiles.builtin("content")
    assert p["diff"] == "sentence" and p["max_exchanges_per_issue"] == 2
    critic = profiles.principles(p, "critic")
    assert "gu" in critic and "phương án viết lại" in critic and "claim" in critic


def _write(d: Path, name: str, data: dict) -> None:
    (d / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_custom_profiles_extend_and_errors_are_isolated(tmp_path):
    _write(tmp_path, "brand", {"extends": "content", "label": "Content thương hiệu X", "severity": {"nit": "lệch bảng từ ngữ của X"}})
    _write(tmp_path, "dev", {"extends": "dev", "max_exchanges_per_issue": 4})  # chỉnh profile có sẵn: được phép
    _write(tmp_path, "content2", {"name": "content", "label": "x"})  # trùng tên mà không extends: lỗi
    _write(tmp_path, "broken", {"label": "thiếu gần hết trường"})
    (tmp_path / "bad.json").write_text("{không phải json", encoding="utf-8")
    found, errors = profiles.load_all([tmp_path, tmp_path / "không-tồn-tại"])
    brand = found["brand"]
    assert brand["label"] == "Content thương hiệu X"
    assert brand["severity"]["nit"] == "lệch bảng từ ngữ của X"
    assert brand["severity"]["blocker"] == profiles.BUILTIN["content"]["severity"]["blocker"]  # gộp, không thay cả khối
    assert brand["diff"] == "sentence" and brand["extends"] == "content"
    assert found["dev"]["max_exchanges_per_issue"] == 4
    assert found["content"]["label"] == profiles.BUILTIN["content"]["label"]
    assert "broken" not in found
    assert len(errors) == 3


def test_example_profile_loads():
    p = profiles.load_file(ROOT / "examples" / "profiles" / "research.json")
    assert p["name"] == "research" and p["extends"] == "general"
    assert "nhân quả" in p["severity"]["major"]


def test_session_uses_profile_defaults_and_guide():
    s = rules.new_session("Viết kịch bản TikTok", profile=profiles.builtin("content"))
    assert s["settings"]["max_exchanges_per_issue"] == 2
    assert rules.new_session("t", profile=profiles.builtin("content"), max_exchanges_per_issue=5)["settings"]["max_exchanges_per_issue"] == 5
    rules.submit_artifact(s, A, "v1", "đầu")
    g = rules.view(s, C)["guide"]
    assert g["profile"] == "content" and "CRITIC" in g["principles"] and g["verification"] == "final_check"
    assert "AUTHOR" in rules.view(s, A)["guide"]["principles"]


def test_legacy_state_without_profile_is_dev(st):
    st.pop("profile")
    assert rules.view(st, C)["guide"]["profile"] == "dev"


def test_default_profile_is_general():
    assert rules.new_session("t")["profile"]["name"] == "general"


def test_evidence_hint_follows_profile():
    s = rules.new_session("t", profile=profiles.builtin("content"), acceptance_criteria=["Có CTA"])
    rules.submit_artifact(s, A, "v1", "đầu")
    rules.review_version(s, C, 1)
    with pytest.raises(RuleError) as e:
        rules.approve_version(s, C, 1, RATIONALE, [{"criterion": 1, "passed": True, "evidence": ""}])
    assert "brief" in e.value.hint


def test_sentence_diff_isolates_changed_sentence():
    para = "Câu một nói về sản phẩm. Câu hai nêu lợi ích chính! Câu ba kêu gọi hành động?"
    prev = {"v": 1, "content": "# Tiêu đề\n\n" + para + "\n```\ncode. giữ nguyên dòng\n```"}
    cur = {"v": 2, "content": prev["content"].replace("lợi ích chính", "lợi ích lớn nhất")}
    by_sentence = rules.version_diff(prev, cur, granularity="sentence")
    changed = [l for l in by_sentence.splitlines() if l[:1] in "+-" and not l.startswith(("+++", "---"))]
    assert changed == ["-Câu hai nêu lợi ích chính!", "+Câu hai nêu lợi ích lớn nhất!"]
    by_line = rules.version_diff(prev, cur)
    assert "-" + para in by_line  # theo dòng thì cả đoạn bị coi là đổi
    assert rules.diff_units("```\na. b\n```", "sentence") == ["```", "a. b", "```"]


# ------------------------------------------------------------ qua server


@pytest.fixture
def room(tmp_path, monkeypatch):
    monkeypatch.setenv("REVIEW_ROOM_FILE", str(tmp_path / "session.json"))
    monkeypatch.delenv("REVIEW_ROOM_PROFILES", raising=False)
    monkeypatch.delenv("REVIEW_ROOM_SPEAKER", raising=False)
    return tmp_path


def call(fn, **kw):
    return json.loads(fn(**kw))


def test_server_start_with_profile_and_list(room, monkeypatch):
    res = call(server.start_session, task="Viết email", profile="content")
    assert res["ok"] and res["profile"] == "content" and res["max_exchanges_per_issue"] == 2
    bad = call(server.start_session, task="t", profile="khong-co")
    assert bad["ok"] is False and "content" in bad["error"]

    extra = room / "more"
    extra.mkdir()
    _write(extra, "legal", {"extends": "general", "label": "Pháp lý"})
    monkeypatch.setenv("REVIEW_ROOM_PROFILES", str(extra))
    listed = call(server.list_profiles)
    names = {p["name"] for p in listed["profiles"]}
    assert {"dev", "content", "strategy", "general", "legal"} <= names
    assert call(server.start_session, task="Rà hợp đồng", profile="legal")["profile"] == "legal"
    assert call(server.get_state, speaker=C)["guide"]["label"] == "Pháp lý"


def test_turn_prompt_uses_session_profile(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("claude_turn", ROOT / "scripts" / "claude_turn.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    prompt = mod.build_prompt("critic", tmp_path, profile=profiles.builtin("content"))
    assert "khán giả mục tiêu" in prompt and "Content / marketing" in prompt
    assert "file:dòng" in mod.build_prompt("author", tmp_path, profile=profiles.builtin("dev"))
