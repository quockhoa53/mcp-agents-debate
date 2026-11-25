"""Bài kiểm cài lỗi: đo critic có bắt được lỗi THẬT không (có đáp án), và có bắt bẻ vô căn cứ không.

Bộ đề nằm NGOÀI thư mục dự án để critic (Gemini đọc được --workdir) không thể đọc đáp án:

    ~/.review-room/bench/cases/<tên>/task.md          đề bài (như task của start_session)
    ~/.review-room/bench/cases/<tên>/criteria.json    (tuỳ chọn) danh sách tiêu chí chấp nhận
    ~/.review-room/bench/cases/<tên>/v1.md            bản kế hoạch ĐÃ CÀI LỖI
    ~/.review-room/bench/cases/<tên>/prior_issues.json + v2.md
                                                      (tuỳ chọn, bộ V2-regression) các issue vòng 1
                                                      đã sửa, và v2 có lỗi mới cài trong phần đổi
    ~/.review-room/bench/answers/<tên>.json           [{"id": "D1", "group": "tech|design|regression", "desc": "..."}]

Lệnh:
    python scripts/bench.py run <tên> --critic gemini [--legacy-prompt] [--no-hide-approval] [--no-diff]
        Dựng phiên trên file trạng thái mặc định (phiên đang có được chép vào archive/), cho Gemini review
        đúng một lượt, rồi lưu kết quả vào ~/.review-room/bench/runs/.
    python scripts/bench.py run <tên> --critic claude [...]
        Chỉ dựng phiên. Sau đó chạy critic Claude trong một phiên Claude Code MỚI hoặc subagent chưa từng
        thấy đáp án, rồi chạy `bench.py save <tên> --label ...`.
    python scripts/bench.py sheet <file kết quả>
        In phiếu chấm: issue của critic đặt cạnh đáp án, để người chấm ghi khớp/không khớp.

Mỗi cấu hình nên chạy ít nhất 2 lần. Ngưỡng "cải thiện rõ" khóa trước khi chạy (xem README).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from review_room import rules  # noqa: E402
from review_room.state import StateStore  # noqa: E402

BENCH = Path.home() / ".review-room" / "bench"
OTHER = {"claude": "gemini", "gemini": "claude"}
RATIONALE = (
    "Tác giả đã đọc lại toàn văn bản này và đối chiếu với các tiêu chí của đề. "
    "Tác giả hài lòng giữ nguyên phiên bản và chờ phản biện."
)


def build_state(case: Path, critic: str, hide: bool, diff: bool) -> dict:
    author = OTHER[critic]
    task = (case / "task.md").read_text(encoding="utf-8")
    crit_file = case / "criteria.json"
    criteria = json.loads(crit_file.read_text(encoding="utf-8")) if crit_file.exists() else None
    s = rules.new_session(task, author=author, critic=critic, acceptance_criteria=criteria)
    s["settings"]["hide_author_approval"] = hide
    s["settings"]["show_diff"] = diff
    s["bench"] = {"case": case.name}
    rules.submit_artifact(s, author, (case / "v1.md").read_text(encoding="utf-8"), "Bản kế hoạch đầu tiên.")
    prior = case / "prior_issues.json"
    if prior.exists():
        issues = json.loads(prior.read_text(encoding="utf-8"))
        r = rules.review_version(s, critic, 1, new_issues=issues)
        for iid in r["new_issues"]:
            rules.respond_to_issue(s, author, iid, "accept", "Đúng, sẽ sửa trong bản sau.")
        rules.submit_artifact(
            s, author, (case / "v2.md").read_text(encoding="utf-8"), "Sửa các issue vòng 1.", r["new_issues"]
        )
    # Author ký sẵn: để thử nghiệm ẩn/hiện chữ ký author có tác dụng gì.
    rules.approve_version(s, author, rules.latest_v(s), RATIONALE)
    return s


def save(label: str, name: str) -> Path:
    st = StateStore().read()
    out = BENCH / "runs" / f"{name}-{label}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def cmd_run(a) -> int:
    case = BENCH / "cases" / a.name
    if not (case / "task.md").exists() or not (case / "v1.md").exists():
        print(f"Không thấy bộ đề {case} (cần task.md và v1.md).")
        return 2
    store = StateStore()
    with store.transaction() as tx:
        store.archive_current()
        tx.state = build_state(case, a.critic, not a.no_hide_approval, not a.no_diff)
    label = a.label or "-".join(
        [a.critic, "old" if a.legacy_prompt else "new"] + (["showsig"] if a.no_hide_approval else []) + (["nodiff"] if a.no_diff else [])
    )
    if a.critic == "claude":
        print("Đã dựng phiên. Giờ mở một phiên Claude Code MỚI (hoặc subagent sạch, chưa thấy đáp án) và bảo nó:")
        print('  "Bạn là CRITIC (speaker=claude) trong agents-debate. Gọi get_state, làm hết pending_actions, rồi dừng."')
        print(f"Xong thì chạy: python scripts/bench.py save {a.name} --label {label}")
        return 0
    cmd = [sys.executable, str(ROOT / "scripts" / "gemini_turn.py"), "--workdir", str(a.workdir or ROOT), "--timeout", str(a.timeout)]
    if a.legacy_prompt:
        cmd.append("--legacy-prompt")
    rc = subprocess.run(cmd).returncode
    if rc != 0:
        print(f"Lượt Gemini lỗi (mã {rc}); không lưu kết quả.")
        return rc
    print(f"Đã lưu: {save(label, a.name)}")
    return 0


def cmd_save(a) -> int:
    print(f"Đã lưu: {save(a.label, a.name)}")
    return 0


def cmd_sheet(a) -> int:
    st = json.loads(Path(a.result).read_text(encoding="utf-8"))
    name = (st.get("bench") or {}).get("case")
    ans_file = BENCH / "answers" / f"{name}.json"
    answers = json.loads(ans_file.read_text(encoding="utf-8")) if ans_file.exists() else []
    lv = len(st["versions"])
    critic = st["roles"]["critic"]
    found = [i for i in st["issues"] if i["opened_on_version"] == lv or any(e["kind"] == "reopen" for e in i["thread"])]
    print(f"# Phiếu chấm: {Path(a.result).name}\n")
    print(f"Critic: {critic} · trạng thái: {st['status']} · duyệt: {'có' if (st['approvals'].get(critic) or {}).get('v') == lv else 'không'}\n")
    print("## Đáp án (lỗi đã cài)\n")
    print("| ID | Nhóm | Lỗi | Bắt được bởi issue nào? |")
    print("|---|---|---|---|")
    for d in answers:
        print(f"| {d['id']} | {d['group']} | {d['desc']} | |")
    print("\n## Issue critic nêu ở lượt này\n")
    print("| Issue | Mức | Nội dung | Khớp đáp án nào? (trống = kiểm xem có vô căn cứ không) |")
    print("|---|---|---|---|")
    for i in found:
        print(f"| {i['id']} | {i['severity']} | {' '.join(i['text'].split())[:300]} | |")
    ap = st["approvals"].get(critic)
    print("\n## Lời duyệt của critic (soi 'Severe Miss': lỗi được nhắc ở đây mà không mở issue)\n")
    print(ap["rationale"] if ap and ap.get("v") == lv else "(không duyệt)")
    print("\n## Tổng hợp (người chấm điền)\n")
    print("- Recall kỹ thuật: _/_ · thiết kế: _/_ · regression: _/_")
    print("- Bắt bẻ vô căn cứ (false positive): _")
    print("- Severe Miss (lỗi biết mà vẫn duyệt): _")
    return 0


def main() -> int:
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("name")
    r.add_argument("--critic", choices=["gemini", "claude"], required=True)
    r.add_argument("--legacy-prompt", action="store_true")
    r.add_argument("--no-hide-approval", action="store_true")
    r.add_argument("--no-diff", action="store_true")
    r.add_argument("--label")
    r.add_argument("--timeout", type=int, default=600)
    r.add_argument("--workdir", type=Path, help="thư mục mã nguồn critic đối chiếu (vd bản chụp repo đúng lúc kế hoạch được viết); không được chứa đáp án")
    s = sub.add_parser("save")
    s.add_argument("name")
    s.add_argument("--label", required=True)
    sh = sub.add_parser("sheet")
    sh.add_argument("result")
    a = ap.parse_args()
    return {"run": cmd_run, "save": cmd_save, "sheet": cmd_sheet}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
