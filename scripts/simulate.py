"""Mô phỏng toàn bộ luồng với hai agent giả, không cần Claude Code hay Antigravity.

    python scripts/simulate.py [--state ĐƯỜNG_DẪN/session.json] [--keep]
    python scripts/simulate.py --all-moves [--delay 1.5] [--state ...]   # đủ 15 chiêu cho đấu trường

- Tiến trình điều phối (đóng vai NGƯỜI DÙNG) gọi start_session, theo dõi phiên,
  gọi human_resolve khi có deadlock, rồi export_report.
- Hai tiến trình agent (author=claude, critic=gemini) chạy song song. Mỗi tiến
  trình tự spawn MỘT server MCP riêng qua stdio, giống hệt cảnh hai ứng dụng thật,
  nên cả ba server chỉ chia sẻ với nhau file trạng thái trên đĩa.

Kịch bản:
- I1 (major, retry): author accept -> sửa ở v2 -> critic confirm  => resolved
- I2 (minor, đặt tên): author rebut -> critic withdraw            => withdrawn
- I3 (major, PostgreSQL): rebut/insist qua lại -> deadlocked -> người dùng quyết
Kết thúc: hai bên approve cùng phiên bản => consensus.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent
DEADLINE = 150  # giây cho cả kịch bản

V1 = """# Kế hoạch: dịch vụ đồng bộ ghi chú
1. Client gửi thay đổi lên API /sync.
2. Server lưu vào SQLite, mỗi người dùng một file.
3. Hàm xử_lý_dữ_liệu() gộp xung đột theo thời gian sửa cuối."""

V2 = V1 + "\n4. Client retry tối đa 3 lần với exponential backoff (1s, 2s, 4s) khi mất mạng."

TASK = "Viết kế hoạch kỹ thuật cho dịch vụ đồng bộ ghi chú. Tiêu chí: chịu được mất mạng, đơn giản để vận hành."

RATIONALE = (
    "Tôi đã đối chiếu kế hoạch với cả hai tiêu chí của task là chịu mất mạng và dễ vận hành. "
    "Tôi đã kiểm tra bước retry có backoff, cách lưu trữ và luồng gộp xung đột, không còn điểm nào chặn."
)

AUTHOR_REBUTS_DB = [
    "SQLite mỗi người dùng một file đủ cho quy mô dự kiến dưới một nghìn người dùng, và bỏ được việc vận hành một cụm cơ sở dữ liệu riêng.",
    "Ghi đồng thời chỉ xảy ra trong phạm vi một người dùng, SQLite chế độ WAL xử lý tốt trường hợp đó; tiêu chí của task ưu tiên vận hành đơn giản.",
]
CRITIC_INSISTS_DB = [
    "Lập luận dưới một nghìn người dùng không có số liệu chứng minh, và sao lưu hàng nghìn file SQLite rời rạc lại chính là gánh nặng vận hành.",
    "WAL không giải quyết chuyện truy vấn tổng hợp liên người dùng và di chuyển schema trên hàng nghìn file, hai việc chắc chắn sẽ cần.",
]


def human_code(state_file: Path) -> str:
    """Người dùng giả "nhìn lên đấu trường" để đọc mã trọng tài (agent thật không làm vậy)."""
    return json.loads(state_file.read_text(encoding="utf-8")).get("human_code", "")


def log(who: str, msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {who:7} | {msg}", file=sys.stderr, flush=True)


class Room:
    """Một kết nối MCP stdio tới một tiến trình server riêng."""

    def __init__(self, state_file: Path):
        env = dict(os.environ, REVIEW_ROOM_FILE=str(state_file), PYTHONPATH=str(ROOT / "src"))
        self.params = StdioServerParameters(command=sys.executable, args=["-m", "review_room"], env=env)

    async def __aenter__(self):
        self._cm = stdio_client(self.params)
        r, w = await self._cm.__aenter__()
        self._sess_cm = ClientSession(r, w)
        self.session = await self._sess_cm.__aenter__()
        await self.session.initialize()
        return self

    async def __aexit__(self, *exc):
        await self._sess_cm.__aexit__(*exc)
        await self._cm.__aexit__(*exc)

    async def call(self, tool: str, **args) -> dict:
        res = await self.session.call_tool(tool, args)
        data = json.loads(res.content[0].text)
        if isinstance(data, dict) and data.get("ok") is False:
            raise RuntimeError(f"{tool} lỗi: {data.get('error')} -> {data.get('what_to_do')}")
        return data


# ------------------------------------------------------------------ agent giả


async def run_author(room: Room, me: str) -> None:
    rebut_count = 0
    while True:
        st = await room.call("get_state", speaker=me)
        if st["status"] in ("consensus", "aborted"):
            log(me, f"phiên kết thúc: {st['finished_reason']}")
            return
        acts = st["pending_actions"]
        if not acts:
            w = await room.call("wait_for_turn", speaker=me, timeout_seconds=10)
            if w["reason"] == "waiting_for_human":
                await asyncio.sleep(1)
            continue
        issues = {i["id"]: i for i in st["issues"]}
        for a in acts:
            if a["action"] == "submit_v1":
                await room.call("submit_artifact", speaker=me, content=V1, change_summary="Bản kế hoạch đầu tiên.")
                log(me, "nộp v1")
            elif a["action"] == "respond":
                i = issues[a["issue_id"]]
                if "retry" in i["text"]:
                    await room.call("respond_to_issue", speaker=me, issue_id=i["id"], action="accept", content="Đúng, sẽ thêm retry có backoff.")
                    log(me, f"accept {i['id']}")
                elif "đặt tên" in i["text"]:
                    await room.call(
                        "respond_to_issue", speaker=me, issue_id=i["id"], action="rebut",
                        content="Tên hàm tiếng Việt là quy ước chung của cả codebase này, đổi riêng chỗ này sẽ gây thiếu nhất quán.",
                    )
                    log(me, f"rebut {i['id']} (đặt tên)")
                else:
                    reason = AUTHOR_REBUTS_DB[min(rebut_count, len(AUTHOR_REBUTS_DB) - 1)]
                    rebut_count += 1
                    await room.call("respond_to_issue", speaker=me, issue_id=i["id"], action="rebut", content=reason)
                    log(me, f"rebut {i['id']} (CSDL) lần {rebut_count}")
            elif a["action"] == "submit":
                r = await room.call("submit_artifact", speaker=me, content=V2, change_summary="Thêm retry có backoff cho client.", addressed_issues=a["issue_ids"])
                log(me, f"nộp v{r['version']} (sửa {a['issue_ids']})")
            elif a["action"] == "approve":
                await room.call("approve", speaker=me, version=a["version"], rationale=RATIONALE)
                log(me, f"approve v{a['version']}")
            break  # làm một việc rồi đọc lại trạng thái, như agent thật


async def run_critic(room: Room, me: str) -> None:
    insist_count = 0
    while True:
        st = await room.call("get_state", speaker=me)
        if st["status"] in ("consensus", "aborted"):
            log(me, f"phiên kết thúc: {st['finished_reason']}")
            return
        acts = st["pending_actions"]
        if not acts:
            w = await room.call("wait_for_turn", speaker=me, timeout_seconds=10)
            if w["reason"] == "waiting_for_human":
                await asyncio.sleep(1)
            continue
        issues = {i["id"]: i for i in st["issues"]}
        a = acts[0]
        if a["action"] in ("review", "confirm"):
            new = []
            if a["version"] == 1:
                new = [
                    {"severity": "major", "text": "Kế hoạch không nói gì về retry khi client mất mạng giữa chừng.", "suggestion": "Thêm retry có exponential backoff."},
                    {"severity": "minor", "text": "Cách đặt tên hàm xử_lý_dữ_liệu() dùng tiếng Việt có dấu gạch dưới, khó đọc.", "suggestion": "Đổi sang process_data()."},
                    {"severity": "major", "text": "SQLite mỗi người dùng một file sẽ khó mở rộng, nên dùng PostgreSQL tập trung.", "suggestion": "Dùng PostgreSQL."},
                ]
            confs = [{"issue_id": iid, "action": "confirm", "content": "Đã thấy bước retry có backoff."} for iid in a.get("issue_ids", [])]
            r = await room.call("review_version", speaker=me, version=a["version"], new_issues=new, confirmations=confs)
            log(me, f"review v{a['version']}: mới {r['new_issues']}, confirm {r['confirmed']}")
        elif a["action"] == "reply":
            i = issues[a["issue_id"]]
            if "đặt tên" in i["text"]:
                await room.call("reply_to_rebuttal", speaker=me, issue_id=i["id"], action="withdraw", content="Nhất quán với codebase là lý do hợp lý.")
                log(me, f"withdraw {i['id']}")
            else:
                reason = CRITIC_INSISTS_DB[min(insist_count, len(CRITIC_INSISTS_DB) - 1)]
                insist_count += 1
                r = await room.call("reply_to_rebuttal", speaker=me, issue_id=i["id"], action="insist", content=reason)
                log(me, f"insist {i['id']} lần {insist_count} -> {r['status']}")
        elif a["action"] == "approve":
            await room.call("approve", speaker=me, version=a["version"], rationale=RATIONALE)
            log(me, f"approve v{a['version']}")


async def agent_main(role: str, me: str, state_file: Path) -> None:
    async with Room(state_file) as room:
        await asyncio.wait_for((run_author if role == "author" else run_critic)(room, me), DEADLINE)


# ------------------------------------------------------------------ điều phối


async def driver(state_file: Path) -> int:
    async with Room(state_file) as room:
        s = await room.call("start_session", task=TASK, author="claude", critic="gemini")
        log("user", f"start_session {s['session_id'][:8]} -> {s['state_file']}")
        procs = [
            subprocess.Popen([sys.executable, __file__, "--agent", role, me, "--state", str(state_file)])
            for role, me in (("author", "claude"), ("critic", "gemini"))
        ]
        t0 = time.monotonic()
        resolved_human = False
        try:
            while True:
                if time.monotonic() - t0 > DEADLINE:
                    log("user", "QUÁ GIỜ")
                    return 1
                st = await room.call("get_state", speaker="claude")
                if st["status"] in ("consensus", "aborted"):
                    break
                dead = [i for i in st["issues"] if i["status"] == "deadlocked"]
                if st["status"] == "escalated" and dead:
                    for i in dead:
                        await room.call("human_resolve", issue_id=i["id"], confirm_code=human_code(state_file), decision="theo author", note="Giữ SQLite ở giai đoạn đầu; xem lại khi vượt 1000 người dùng.")
                        log("user", f"human_resolve {i['id']}: theo author")
                        resolved_human = True
                if any(p.poll() not in (None, 0) for p in procs):
                    log("user", "một agent đã lỗi")
                    return 1
                await asyncio.sleep(0.5)
            for p in procs:
                p.wait(30)
        finally:
            for p in procs:
                if p.poll() is None:
                    p.kill()
        if any(p.returncode != 0 for p in procs):
            log("user", "agent thoát lỗi")
            return 1

        rep = await room.call("export_report")
        log("user", f"export_report -> {rep['path']}")
        final = json.loads(state_file.read_text(encoding="utf-8"))
        outcomes = {i["id"]: i["status"] for i in final["issues"]}
        checks = {
            "consensus": final["status"] == "consensus",
            "I1 resolved (accept->fix->confirm)": outcomes.get("I1") == "resolved",
            "I2 withdrawn (rebut->withdraw)": outcomes.get("I2") == "withdrawn",
            "I3 deadlock -> human_resolve": resolved_human and outcomes.get("I3") == "resolved" and any(d["issue_id"] == "I3" for d in final["human_decisions"]),
            "deadlock đã được ghi trong luồng I3": any(e["kind"] == "deadlock" for e in final["issues"][2]["thread"]),
            "báo cáo tồn tại": Path(rep["path"]).exists(),
        }
        print("\n" + Path(rep["path"]).read_text(encoding="utf-8"))
        print("\nKIỂM TRA:")
        for k, ok in checks.items():
            print(f"  [{'OK' if ok else 'FAIL'}] {k}")
        return 0 if all(checks.values()) else 1


# ------------------------------------------------------------------ đủ mọi chiêu


ALL_TASK = "Viết kế hoạch kỹ thuật cho dịch vụ đồng bộ ghi chú (kịch bản trình diễn đủ mọi chiêu của đấu trường)."
ALL_ISSUES = [
    {"severity": "blocker", "text": "Kế hoạch không nói gì về retry khi client mất mạng giữa chừng, dữ liệu sẽ mất.", "suggestion": "Thêm retry có exponential backoff và hàng đợi cục bộ."},
    {"severity": "minor", "text": "Cách đặt tên hàm xử_lý_dữ_liệu() dùng tiếng Việt có dấu gạch dưới, khó đọc.", "suggestion": "Đổi sang process_data()."},
    {"severity": "major", "text": "Bước gộp xung đột theo thời gian sửa cuối chưa rõ khi hai thiết bị lệch đồng hồ.", "suggestion": "Nói rõ nguồn thời gian dùng để so sánh."},
    {"severity": "major", "text": "SQLite mỗi người dùng một file sẽ khó mở rộng, nên dùng PostgreSQL tập trung.", "suggestion": "Dùng PostgreSQL."},
    {"severity": "nit", "text": "Mục 2 viết hoa không thống nhất giữa SQLite và sqlite trong vài chỗ.", "suggestion": "Thống nhất viết SQLite."},
]


async def all_moves(state_file: Path, delay: float) -> int:
    """Một tiến trình đóng cả hai vai, đi tuần tự qua đủ 15 loại sự kiện và cả bốn mức độ."""
    A_, C_ = "claude", "gemini"
    async with Room(state_file) as room:
        async def step(label: str, tool: str, **args):
            r = await room.call(tool, **args)
            log(args.get("speaker", "user"), label)
            await asyncio.sleep(delay)
            return r

        s = await room.call("start_session", task=ALL_TASK, author=A_, critic=C_, max_exchanges_per_issue=2)
        log("user", f"start_session {s['session_id'][:8]} -> {s['state_file']}")
        await asyncio.sleep(delay)
        await step("nộp v1", "submit_artifact", speaker=A_, content=V1, change_summary="Bản kế hoạch đầu tiên.")
        await step("review v1: 5 issue (blocker, minor, major, major, nit)", "review_version", speaker=C_, version=1, new_issues=ALL_ISSUES)
        await step("accept I1", "respond_to_issue", speaker=A_, issue_id="I1", action="accept", content="Đúng, sẽ thêm retry có backoff.")
        await step("rebut I2", "respond_to_issue", speaker=A_, issue_id="I2", action="rebut",
                   content="Tên hàm tiếng Việt là quy ước chung của cả codebase này, đổi riêng chỗ này sẽ gây thiếu nhất quán.")
        await step("clarify I3", "respond_to_issue", speaker=A_, issue_id="I3", action="clarify",
                   content="Bạn muốn dùng đồng hồ của server hay một bộ đếm logic như vector clock cho từng ghi chú?")
        await step("rebut I4", "respond_to_issue", speaker=A_, issue_id="I4", action="rebut", content=AUTHOR_REBUTS_DB[0])
        await step("rebut I5", "respond_to_issue", speaker=A_, issue_id="I5", action="rebut",
                   content="Chỗ viết thường là tên gói Python sqlite3 trong lệnh cài đặt, không phải lỗi chính tả của tài liệu.")
        await step("withdraw I2", "reply_to_rebuttal", speaker=C_, issue_id="I2", action="withdraw", content="Nhất quán với codebase là lý do hợp lý.")
        await step("answer I3", "reply_to_rebuttal", speaker=C_, issue_id="I3", action="answer",
                   content="Dùng thời gian của server lúc nhận thay đổi là đủ, không cần vector clock ở giai đoạn này.")
        await step("insist I4", "reply_to_rebuttal", speaker=C_, issue_id="I4", action="insist", content=CRITIC_INSISTS_DB[0])
        await step("accept I3", "respond_to_issue", speaker=A_, issue_id="I3", action="accept", content="Rõ rồi, sẽ ghi dùng thời gian của server.")
        r = await step("rebut I4 lần 2 -> deadlock", "respond_to_issue", speaker=A_, issue_id="I4", action="rebut", content=AUTHOR_REBUTS_DB[1])
        if not r.get("deadlocked"):
            log("user", "I4 không deadlock như kịch bản")
            return 1
        await step("human_resolve I4: theo author", "human_resolve", issue_id="I4", confirm_code=human_code(state_file), decision="theo author",
                   note="Giữ SQLite ở giai đoạn đầu; xem lại khi vượt 1000 người dùng.")
        await step("nộp v2 (sửa I1, I3)", "submit_artifact", speaker=A_, content=V2 + "\n5. Gộp xung đột theo thời gian của server.",
                   change_summary="Thêm retry có backoff và chốt nguồn thời gian khi gộp.", addressed_issues=["I1", "I3"])
        await step("review v2: confirm I3, reopen I1", "review_version", speaker=C_, version=2, confirmations=[
            {"issue_id": "I3", "action": "confirm", "content": "Đã thấy dùng thời gian của server."},
            {"issue_id": "I1", "action": "reopen", "content": "Có retry nhưng vẫn thiếu hàng đợi cục bộ, tắt app giữa chừng là mất thay đổi."},
        ])
        await step("accept I1 lần 2", "respond_to_issue", speaker=A_, issue_id="I1", action="accept", content="Đúng, thêm hàng đợi cục bộ lưu trên đĩa.")
        await step("nộp v3 (sửa I1)", "submit_artifact", speaker=A_, content=V2 + "\n5. Gộp xung đột theo thời gian của server.\n6. Hàng đợi cục bộ lưu trên đĩa.",
                   change_summary="Thêm hàng đợi cục bộ.", addressed_issues=["I1"])
        await step("review v3: confirm I1 + approve (I5 thành tồn đọng)", "review_version", speaker=C_, version=3,
                   confirmations=[{"issue_id": "I1", "action": "confirm", "content": "Đã có hàng đợi cục bộ trên đĩa."}],
                   approve=True, rationale=RATIONALE)
        await step("approve v3", "approve", speaker=A_, version=3, rationale=RATIONALE)

        final = json.loads(state_file.read_text(encoding="utf-8"))
        kinds = {e["kind"] for i in final["issues"] for e in i["thread"]} | {"version", "approve"}
        need = {"raise", "insist", "reopen", "rebut", "clarify", "answer", "accept", "fix", "confirm",
                "withdraw", "defer", "deadlock", "human_decision", "version", "approve"}
        checks = {
            "consensus": final["status"] == "consensus",
            "đủ 15 loại sự kiện": need <= kinds,
            "đủ 4 mức độ": {i["severity"] for i in final["issues"]} == {"blocker", "major", "minor", "nit"},
            "I5 tồn đọng": final["issues"][4]["status"] == "deferred",
        }
        print("\nKIỂM TRA:")
        for k, ok in checks.items():
            print(f"  [{'OK' if ok else 'FAIL'}] {k}")
        return 0 if all(checks.values()) else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", type=Path)
    ap.add_argument("--agent", nargs=2, metavar=("ROLE", "NAME"))
    ap.add_argument("--all-moves", action="store_true", help="kịch bản tuần tự đủ 15 loại sự kiện, để xem đấu trường diễn chiêu")
    ap.add_argument("--delay", type=float, default=1.5, help="giây nghỉ giữa các bước của --all-moves")
    args = ap.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    if args.agent:
        asyncio.run(agent_main(args.agent[0], args.agent[1], args.state))
        return 0
    state = args.state or Path(tempfile.mkdtemp(prefix="review-room-sim-")) / "session.json"
    if args.all_moves:
        return asyncio.run(all_moves(state.resolve(), max(0.0, args.delay)))
    return asyncio.run(driver(state.resolve()))


if __name__ == "__main__":
    sys.exit(main())
