"""Cho Claude Code CLI (`claude`) làm MỘT lượt trong phòng agents-debate.

    python scripts/claude_turn.py [--workdir THƯ_MỤC_DỰ_ÁN] [--timeout 600] [--model MODEL]

Claude đọc trạng thái, làm hết pending_actions của mình (theo vai author hoặc
critic ghi trong file trạng thái), rồi dừng. Không cần API key riêng: `claude`
dùng tài khoản Claude Code đã đăng nhập trên máy.

Quyền cấp cho lượt chạy này (chỉ lượt này, không lưu): gọi tool của
agents-debate và đọc file (Read, Glob, Grep, ToolSearch). Các tool sửa file và
chạy lệnh shell (Bash, PowerShell, Edit, Write, NotebookEdit) bị chặn.

Cách ly: tiến trình con chỉ nạp MỘT MCP server là agents-debate (--strict-mcp-config,
cấu hình sinh tạm), server đó gắn REVIEW_ROOM_SPEAKER=claude, và mọi hook bị tắt
(disableAllHooks). Nhờ vậy mỗi lượt khởi động nhanh, không kéo theo MCP/hook khác
của máy, và không thể hành động dưới danh nghĩa gemini.

Mã thoát: 0 = chạy xong lượt; 2 = không tìm thấy claude; 3 = hết giờ; 4 = claude lỗi.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gemini_turn import principles_for, profile_of, state_file  # noqa: E402

ME = "claude"

ALLOWED_TOOLS = "Read,Glob,Grep,ToolSearch,mcp__agents-debate__*"
DISALLOWED_TOOLS = "Bash,PowerShell,Edit,Write,NotebookEdit"


def _unwrap_npm_claude_exe(candidate: str) -> str:
    """Trên Windows, nếu trỏ tới npm shim `claude.cmd`, ưu tiên `claude.exe` thật
    để tránh vấn đề tách process khi timeout và escaping của cmd.exe."""
    if os.name != "nt":
        return candidate
    p = Path(candidate)
    if p.suffix.lower() in (".cmd", ".ps1", ""):
        exe = p.parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        if exe.exists():
            return str(exe)
    return candidate


def find_claude() -> str | None:
    cands: list[str | None] = [
        os.environ.get("CLAUDE_PATH"),
        shutil.which("claude"),
    ]
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            cands.append(str(Path(appdata) / "npm" / "claude.cmd"))
        cands.append(str(Path.home() / ".local" / "bin" / "claude.exe"))
    else:
        cands.extend(
            [
                str(Path.home() / ".local" / "bin" / "claude"),
                "/usr/local/bin/claude",
                "/opt/homebrew/bin/claude",
            ]
        )
    for cand in cands:
        if cand and Path(cand).exists():
            return _unwrap_npm_claude_exe(cand)
    return None


def build_prompt(role: str, workdir: Path, legacy: bool = False, profile: dict | None = None) -> str:
    return (
        f'Bạn là {role.upper()} trong phòng phản biện agents-debate (MCP server "agents-debate", tool prefix `mcp__agents-debate__*`). '
        f'speaker của bạn là "{ME}".\n'
        f"Thư mục làm việc để đối chiếu (code, brief, tài liệu nguồn): {workdir}\n\n"
        "Làm đúng một lượt:\n"
        f'1. Nếu các tool `mcp__agents-debate__*` chưa nạp, nạp bằng ToolSearch trước. Gọi `get_state(speaker="{ME}")`. '
        "Đọc kỹ task, toàn văn phiên bản mới nhất, các issue và luồng trao đổi.\n"
        "2. Làm hết các việc trong pending_actions. Cần đối chiếu thì ĐỌC file trong thư mục làm việc (chỉ đọc).\n"
        f'3. Gọi lại `get_state(speaker="{ME}")`. Còn pending_actions thì làm tiếp; hết thì DỪNG. KHÔNG gọi wait_for_turn.\n\n'
        + principles_for(role, profile, legacy)
        + "\n\nKhi bất đồng thật sự mà không có thông tin mới, đừng cố thắng: để issue thành deadlocked cho người dùng quyết. "
        "Mỗi tin nhắn ngắn gọn, dưới giới hạn max_words_per_message. "
        "Tuyệt đối không sửa file, không chạy lệnh shell. "
        "Cuối cùng in 3–5 dòng tóm tắt việc bạn đã làm trong lượt này."
    )


def server_command() -> list[str]:
    """Lệnh chạy MCP server agents-debate: ưu tiên agents-debate(.exe) cạnh python hiện tại (venv)."""
    exe_name = "agents-debate.exe" if os.name == "nt" else "agents-debate"
    exe = Path(sys.executable).parent / exe_name
    if exe.exists():
        return [str(exe)]
    return [sys.executable, "-m", "review_room"]


def mcp_config(state_path: Path) -> dict:
    cmd = server_command()
    return {
        "mcpServers": {
            "agents-debate": {
                "type": "stdio",
                "command": cmd[0],
                "args": cmd[1:],
                "env": {"REVIEW_ROOM_FILE": str(state_path), "REVIEW_ROOM_SPEAKER": ME},
            }
        }
    }


SETTINGS = {"disableAllHooks": True}


def write_run_files(tmpdir: Path, state_path: Path) -> tuple[Path, Path]:
    mcp = tmpdir / "mcp.json"
    settings = tmpdir / "settings.json"
    mcp.write_text(json.dumps(mcp_config(state_path), ensure_ascii=False), encoding="utf-8")
    settings.write_text(json.dumps(SETTINGS), encoding="utf-8")
    return mcp, settings


def build_command(
    claude_bin: str,
    workdir: Path,
    model: str | None = None,
    mcp_config_file: Path | None = None,
    settings_file: Path | None = None,
) -> list[str]:
    cmd = [
        claude_bin,
        "-p",
        "--no-session-persistence",
        "--permission-mode",
        "dontAsk",
        "--allowedTools",
        ALLOWED_TOOLS,
        "--disallowedTools",
        DISALLOWED_TOOLS,
        "--add-dir",
        str(workdir),
    ]
    if mcp_config_file:
        cmd.extend(["--strict-mcp-config", "--mcp-config", str(mcp_config_file)])
    if settings_file:
        cmd.extend(["--settings", str(settings_file)])
    if model:
        cmd.extend(["--model", model])
    return cmd


def neutral_status(sf: Path, role: str) -> str:
    """Một dòng trạng thái trích từ file, không chứa thông tin duyệt."""
    try:
        st = json.loads(sf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return f"[claude · {role}] Đã xong lượt. Gọi get_state để tiếp tục."
    lv = len(st.get("versions", []))
    waiting = sum(
        1 for i in st.get("issues", []) if i["status"] in ("fixed_pending_confirm", "rebutted", "needs_clarification")
    )
    return f"[claude · {role}] Đã xong lượt (bản mới nhất v{lv}, {waiting} issue chờ critic xử lý). Gọi get_state để tiếp tục."


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", type=Path, default=Path.cwd())
    ap.add_argument("--timeout", type=int, default=600, help="giây cho một lượt")
    ap.add_argument("--model", type=str, default=None, help="tuỳ chọn model Claude (vd: opus, sonnet)")
    ap.add_argument(
        "--legacy-prompt",
        action="store_true",
        help="dùng nguyên tắc cũ (chỉ cho bài kiểm cài lỗi, so trước/sau)",
    )
    args = ap.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")

    claude = find_claude()
    if not claude:
        print("Không tìm thấy Claude Code CLI (claude). Cài Claude Code hoặc đặt CLAUDE_PATH.")
        return 2
    sf = state_file()
    if not sf.exists():
        print(f"Chưa có phiên ({sf}). Gọi start_session trước.")
        return 4
    state = json.loads(sf.read_text(encoding="utf-8"))
    role = "author" if state["roles"]["author"] == ME else "critic"
    workdir = args.workdir.resolve()

    prompt = build_prompt(role, workdir, args.legacy_prompt, profile_of(state))
    env = os.environ.copy()
    env.pop("CLAUDECODE", None)
    env["REVIEW_ROOM_SPEAKER"] = ME
    with tempfile.TemporaryDirectory(prefix="claude-turn-") as tmp:
        mcp_file, settings_file = write_run_files(Path(tmp), sf.resolve())
        cmd = build_command(claude, workdir, args.model, mcp_file, settings_file)
        try:
            proc = subprocess.run(
                cmd,
                input=prompt,
                cwd=str(workdir),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=args.timeout,
            )
        except subprocess.TimeoutExpired:
            print(f"Claude chưa xong lượt sau {args.timeout} giây.")
            return 3

    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if role == "author" and proc.returncode == 0:
        # Người điều phối (Gemini) lúc này là critic: không cho đọc tóm tắt tự do của author
        # (có thể lộ "đã approve"). Bản đầy đủ ghi ra log cho người dùng.
        log = sf.parent / "last_claude_turn.log"
        try:
            log.write_text(out + ("\n\n[stderr]\n" + err if err else ""), encoding="utf-8")
        except OSError:
            pass
        print(neutral_status(sf, role) + f" Bản đầy đủ: {log}")
        return 0
    print(f"[claude · {role}]")
    print(out or "(không có output)")
    if err:
        print("\n[stderr]\n" + err[-2000:])
    return 0 if proc.returncode == 0 else 4


if __name__ == "__main__":
    sys.exit(main())
