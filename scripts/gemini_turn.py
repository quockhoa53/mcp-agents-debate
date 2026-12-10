"""Cho Gemini (Antigravity CLI, `agy`) làm MỘT lượt trong phòng agents-debate.

    python scripts/gemini_turn.py [--workdir THƯ_MỤC_DỰ_ÁN] [--timeout 600]

Gemini đọc trạng thái, làm hết pending_actions của mình (theo vai author hoặc
critic ghi trong file trạng thái), rồi dừng. Không cần API key: `agy` dùng tài
khoản Google đã đăng nhập trong Antigravity.

Quyền cấp cho lượt chạy này (chỉ lượt này, không lưu): gọi tool của
agents-debate. Gemini được dặn chỉ đọc file trong --workdir, không sửa file,
không chạy lệnh.

Mã thoát: 0 = chạy xong lượt; 2 = không tìm thấy agy; 3 = hết giờ; 4 = agy lỗi.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ME = "gemini"

PRINCIPLES_LEGACY = {
    "critic": (
        "Nguyên tắc CRITIC: review bằng review_version(version=<mới nhất>, new_issues=[...], confirmations=[...]). "
        "Mỗi issue phải cụ thể (chỗ nào, sai thế nào, vì sao), có severity và suggestion. "
        "blocker = không đạt task; major = rủi ro lớn; minor = cải thiện được; nit = câu chữ. Đừng thổi phồng. "
        "Với issue fixed_pending_confirm: đọc bản mới, confirm nếu sửa đúng, reopen kèm lý do nếu chưa. "
        "Author bác bỏ có lý thì withdraw ngay; chỉ insist khi chỉ ra được lỗ hổng cụ thể trong lập luận của author, không lặp lại ý cũ. "
        "Author hỏi lại (needs_clarification) thì reply_to_rebuttal(action='answer'). "
        "Chỉ approve khi phiên bản thật sự đạt task, rationale nói rõ đã kiểm tra những gì. Không approve cho xong."
    ),
    "author": (
        "Nguyên tắc AUTHOR: không chiều ý critic cho xong. Chỉ accept khi phản biện đúng; không hợp lý thì rebut bằng lập luận "
        "hoặc bằng chứng cụ thể; chưa hiểu thì clarify. Khi sửa, nộp TOÀN VĂN bản mới bằng submit_artifact, change_summary rõ ràng, "
        "addressed_issues liệt kê đúng các issue đã accept và đã sửa. Chỉ approve khi hài lòng giữ nguyên phiên bản."
    ),
}


# Nguyên tắc hiện hành nằm trong src/review_room/profiles.py (nguồn duy nhất, theo lĩnh vực của phiên).
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
from review_room import profiles as _profiles  # noqa: E402
from review_room.rules import profile_of  # noqa: E402,F401


def principles_for(role: str, profile: dict | None = None, legacy: bool = False) -> str:
    if legacy:
        return PRINCIPLES_LEGACY[role]
    return _profiles.principles(profile or _profiles.builtin(_profiles.DEFAULT), role)


def find_agy() -> str | None:
    for cand in (os.environ.get("AGY_PATH"), shutil.which("agy"), str(Path.home() / ".gemini" / "bin" / ("agy.exe" if os.name == "nt" else "agy"))):
        if cand and Path(cand).exists():
            return cand
    return None


def state_file() -> Path:
    raw = os.environ.get("REVIEW_ROOM_FILE")
    return Path(raw).expanduser() if raw else Path.home() / ".review-room" / "session.json"


def build_prompt(role: str, workdir: Path, legacy: bool = False, profile: dict | None = None) -> str:
    return (
        f'Bạn là {role.upper()} trong phòng phản biện agents-debate (MCP server "agents-debate"). speaker của bạn là "{ME}".\n'
        f"Thư mục làm việc để đối chiếu (code, brief, tài liệu nguồn): {workdir}\n\n"
        "Làm đúng một lượt:\n"
        f'1. Gọi get_state(speaker="{ME}"). Đọc kỹ task, toàn văn phiên bản mới nhất, các issue và luồng trao đổi.\n'
        "2. Làm hết các việc trong pending_actions. Cần đối chiếu thì ĐỌC file trong thư mục làm việc (chỉ đọc).\n"
        f'3. Gọi lại get_state(speaker="{ME}"). Còn pending_actions thì làm tiếp; hết thì DỪNG. KHÔNG gọi wait_for_turn.\n\n'
        + principles_for(role, profile, legacy)
        + "\n\nKhi bất đồng thật sự mà không có thông tin mới, đừng cố thắng: để issue thành deadlocked cho người dùng quyết. "
        "Mỗi tin nhắn ngắn gọn, dưới giới hạn max_words_per_message. "
        "Tuyệt đối không sửa file, không chạy lệnh shell. "
        "Cuối cùng in 3–5 dòng tóm tắt việc bạn đã làm trong lượt này."
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", type=Path, default=Path.cwd())
    ap.add_argument("--timeout", type=int, default=600, help="giây cho một lượt")
    ap.add_argument("--legacy-prompt", action="store_true", help="dùng nguyên tắc cũ (chỉ cho bài kiểm cài lỗi, so trước/sau)")
    args = ap.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")

    agy = find_agy()
    if not agy:
        print("Không tìm thấy Antigravity CLI (agy). Cài Antigravity CLI hoặc đặt AGY_PATH.")
        return 2
    sf = state_file()
    if not sf.exists():
        print(f"Chưa có phiên ({sf}). Gọi start_session trước.")
        return 4
    state = json.loads(sf.read_text(encoding="utf-8"))
    role = "author" if state["roles"]["author"] == ME else "critic"
    workdir = args.workdir.resolve()

    settings = json.dumps({"permissions": {"allow": ["mcp(agents-debate/*)", "mcp(agents_debate/*)"]}})
    cmd = [agy, "-p", build_prompt(role, workdir, args.legacy_prompt, profile_of(state)), "--settings", settings, "--add-dir", str(workdir), "--print-timeout", f"{args.timeout}s"]
    try:
        env = dict(os.environ, REVIEW_ROOM_SPEAKER=ME)  # có tác dụng nếu agy truyền env xuống MCP server
        proc = subprocess.run(cmd, cwd=str(workdir), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=args.timeout + 60)
    except subprocess.TimeoutExpired:
        print(f"Gemini chưa xong lượt sau {args.timeout} giây.")
        return 3
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if role == "author" and proc.returncode == 0:
        # Người điều phối (Claude) lúc này là critic: không cho đọc tóm tắt tự do của author
        # (có thể lộ "đã approve"). Bản đầy đủ ghi ra log cho người dùng.
        log = sf.parent / "last_gemini_turn.log"
        try:
            log.write_text(out + ("\n\n[stderr]\n" + err if err else ""), encoding="utf-8")
        except OSError:
            pass
        print(neutral_status(sf, role) + f" Bản đầy đủ: {log}")
        return 0
    print(f"[gemini · {role}]")
    print(out or "(không có output)")
    if err:
        print("\n[stderr]\n" + err[-2000:])
    return 0 if proc.returncode == 0 else 4


def neutral_status(sf: Path, role: str) -> str:
    """Một dòng trạng thái trích từ file, không chứa thông tin duyệt."""
    try:
        st = json.loads(sf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return f"[gemini · {role}] Đã xong lượt. Gọi get_state để tiếp tục."
    lv = len(st.get("versions", []))
    waiting = sum(1 for i in st.get("issues", []) if i["status"] in ("fixed_pending_confirm", "rebutted", "needs_clarification"))
    return f"[gemini · {role}] Đã xong lượt (bản mới nhất v{lv}, {waiting} issue chờ critic xử lý). Gọi get_state để tiếp tục."


if __name__ == "__main__":
    sys.exit(main())
