"""Kiểm tra scripts/claude_turn.py: dựng lệnh, prompt, ẩn chữ ký author, tìm claude CLI."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_claude_turn():
    spec = importlib.util.spec_from_file_location("claude_turn", ROOT / "scripts" / "claude_turn.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_build_command_flags(tmp_path):
    mod = _load_claude_turn()
    cmd = mod.build_command("/usr/bin/claude", tmp_path)
    assert cmd[0] == "/usr/bin/claude"
    assert "-p" in cmd
    assert "--no-session-persistence" in cmd
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    allowed = cmd[cmd.index("--allowedTools") + 1]
    assert "mcp__agents-debate__*" in allowed and "ToolSearch" in allowed and "Read" in allowed
    disallowed = cmd[cmd.index("--disallowedTools") + 1]
    for dangerous in ("Bash", "PowerShell", "Edit", "Write"):
        assert dangerous in disallowed
    assert cmd[cmd.index("--add-dir") + 1] == str(tmp_path)
    assert "--model" not in cmd

    cmd_model = mod.build_command("/usr/bin/claude", tmp_path, model="sonnet")
    assert cmd_model[cmd_model.index("--model") + 1] == "sonnet"


def test_build_prompt_roles_and_legacy(tmp_path):
    mod = _load_claude_turn()
    p_critic = mod.build_prompt("critic", tmp_path)
    assert 'speaker của bạn là "claude"' in p_critic
    assert "CRITIC" in p_critic
    assert "ToolSearch" in p_critic
    assert "criteria_checks" in p_critic

    p_legacy = mod.build_prompt("critic", tmp_path, legacy=True)
    assert "criteria_checks" not in p_legacy

    p_author = mod.build_prompt("author", tmp_path)
    assert "AUTHOR" in p_author
    assert "submit_artifact" in p_author


def test_neutral_status_hides_approval(tmp_path):
    mod = _load_claude_turn()
    sf = tmp_path / "session.json"
    sf.write_text(
        json.dumps(
            {
                "versions": [{"v": 1, "content": "x"}],
                "issues": [
                    {"id": "I1", "status": "fixed_pending_confirm"},
                    {"id": "I2", "status": "resolved"},
                ],
                "approvals": {"claude": {"v": 1, "rationale": "Đã duyệt bản này rồi"}},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    msg = mod.neutral_status(sf, "author")
    assert "v1" in msg and "1 issue" in msg
    assert "duyệt" not in msg.lower() and "approve" not in msg.lower()


def test_find_claude_uses_env_var(tmp_path, monkeypatch):
    mod = _load_claude_turn()
    fake = tmp_path / "claude.exe"
    fake.write_text("", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PATH", str(fake))
    assert mod.find_claude() == str(fake)


def test_isolated_mcp_and_hooks(tmp_path):
    mod = _load_claude_turn()
    state = tmp_path / "session.json"
    mcp_file, settings_file = mod.write_run_files(tmp_path, state)
    cfg = json.loads(mcp_file.read_text(encoding="utf-8"))
    assert list(cfg["mcpServers"]) == ["agents-debate"]
    srv = cfg["mcpServers"]["agents-debate"]
    assert srv["env"] == {"REVIEW_ROOM_FILE": str(state), "REVIEW_ROOM_SPEAKER": "claude"}
    assert srv["command"]
    assert json.loads(settings_file.read_text(encoding="utf-8")) == {"disableAllHooks": True}

    cmd = mod.build_command("/usr/bin/claude", tmp_path, mcp_config_file=mcp_file, settings_file=settings_file)
    assert "--strict-mcp-config" in cmd
    assert cmd[cmd.index("--mcp-config") + 1] == str(mcp_file)
    assert cmd[cmd.index("--settings") + 1] == str(settings_file)
