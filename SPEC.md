# Nhiệm vụ

Hãy xây dựng một MCP server cục bộ tên `agents-debate`, để hai AI agent chạy trong hai ứng dụng khác nhau là Claude Code và Google Antigravity (model Gemini) cùng làm việc theo vòng "đề xuất, phản biện, bác bỏ hoặc chỉnh sửa, đến khi thống nhất". KHÔNG dùng bất kỳ API key nào và không gọi API model nào. Server chỉ là phòng làm việc có luật: lưu trạng thái, theo dõi từng điểm phản biện, ép luật, và quyết định khi nào được coi là đã đồng thuận.

# Mô hình làm việc

- Có hai vai trò: `author` (tạo và sửa sản phẩm: plan, tài liệu thiết kế, đoạn code, v.v.) và `critic` (phản biện). Vai trò gán cho `claude` hoặc `gemini` lúc bắt đầu, và đổi được bằng cấu hình (ví dụ Claude là author, Gemini là critic, hoặc ngược lại).
- Sản phẩm đang bàn được lưu thành các **phiên bản** (v1, v2, ...).
- Mỗi điểm phản biện là một **issue** có vòng đời riêng, có mức độ nghiêm trọng, và có luồng trao đổi riêng.
- Author KHÔNG bắt buộc phải nghe theo critic. Nếu thấy phản biện không hợp lý thì bác bỏ kèm lý do. Critic nếu thấy lý do chưa thuyết phục thì được phản biện tiếp. Mục tiêu cuối cùng là hai bên thống nhất, không phải thắng thua.
- Điểm bất đồng không giải quyết nổi sau số vòng cho phép thì chuyển cho người dùng quyết định.

# Bối cảnh kỹ thuật

- Cả hai ứng dụng đều hỗ trợ MCP qua stdio. Mỗi ứng dụng tự spawn một tiến trình riêng của server, nên hai tiến trình KHÔNG chia sẻ bộ nhớ. Toàn bộ trạng thái phải nằm trong một file JSON dùng chung trên đĩa, có khóa file để tránh ghi đè đồng thời.
- Hai agent chỉ hành động khi người dùng ra lệnh, nên server phải cho mỗi agent biết rõ "việc cần làm ngay bây giờ của bạn là gì".
- Claude Code thêm MCP server bằng lệnh `claude mcp add`. Antigravity đọc cấu hình ở `~/.gemini/config/mcp_config.json` (toàn cục) hoặc `.agents/mcp_config.json` (theo workspace) với khóa `mcpServers`, dùng `command`/`args`. Hãy kiểm tra tài liệu chính thức mới nhất của cả hai trước khi viết hướng dẫn cấu hình, vì định dạng có thể đã thay đổi.

# Công nghệ

- Python 3.10+, dùng SDK chính thức `mcp` (FastMCP), transport stdio.
- Phụ thuộc tối thiểu: `mcp`, `filelock`. Quản lý bằng `uv` hoặc `pip` với `pyproject.toml`.
- Chạy được trên macOS và Windows. Dùng `pathlib`, không hard-code đường dẫn.
- Với stdio, TUYỆT ĐỐI không in gì ra stdout ngoài giao thức MCP. Log ghi ra stderr hoặc file log.

# Trạng thái (file JSON)

Đường dẫn mặc định `~/.review-room/session.json`, đổi bằng biến môi trường `REVIEW_ROOM_FILE`. Ghi nguyên tử (ghi file tạm rồi rename), bọc mọi thao tác đọc-sửa-ghi trong `filelock`.

```json
{
  "session_id": "uuid",
  "task": "mô tả việc cần làm / tiêu chí chấp nhận",
  "status": "active|consensus|escalated|aborted",
  "roles": { "author": "claude", "critic": "gemini" },
  "settings": {
    "max_review_rounds": 6,
    "max_exchanges_per_issue": 3,
    "max_words_per_message": 400
  },
  "versions": [
    {
      "v": 1,
      "content": "...",
      "by": "claude",
      "change_summary": "...",
      "ts": "..."
    }
  ],
  "approvals": { "claude": null, "gemini": null },
  "issues": [
    {
      "id": "I1",
      "opened_on_version": 1,
      "raised_by": "gemini",
      "severity": "blocker|major|minor|nit",
      "text": "...",
      "suggestion": "...",
      "status": "open|accepted|rebutted|insisted|fixed_pending_confirm|resolved|withdrawn|deadlocked",
      "thread": [
        {
          "by": "gemini",
          "kind": "raise|accept|rebut|insist|withdraw|confirm|reopen",
          "content": "...",
          "ts": "..."
        }
      ]
    }
  ],
  "human_decisions": [
    { "issue_id": "I2", "decision": "...", "note": "...", "ts": "..." }
  ],
  "finished_reason": null
}
```

# Vòng đời issue

- `open`: critic vừa nêu. Việc của author.
- Author chọn một trong ba hướng:
  - `accept`: đồng ý, sau đó sửa trong phiên bản mới. Issue chuyển sang `fixed_pending_confirm` khi author nộp phiên bản có liệt kê issue đó trong `addressed_issues`.
  - `rebut`: bác bỏ, bắt buộc kèm lý do cụ thể. Issue chuyển sang `rebutted`. Việc của critic.
  - `clarify`: hỏi lại critic khi chưa hiểu. Quay về việc của critic.
- Critic trả lời bác bỏ bằng một trong hai hướng:
  - `withdraw`: thấy lý do của author hợp lý, rút issue. Issue chuyển sang `withdrawn`.
  - `insist`: vẫn thấy sai, bắt buộc nêu điểm yếu cụ thể trong lập luận của author. Issue chuyển sang `insisted`. Việc của author.
- Khi một issue có quá `max_exchanges_per_issue` lượt qua lại mà chưa `withdrawn` hay `resolved`, tự đánh dấu `deadlocked` và dừng việc của hai bên với issue đó.
- Với `fixed_pending_confirm`, critic xem phiên bản mới rồi `confirm` (chuyển `resolved`) hoặc `reopen` (quay về `open`, có lý do).

# Luật đồng thuận (server ép)

- `status="consensus"` chỉ khi: (a) cả `author` và `critic` đã gọi `approve` đúng phiên bản mới nhất, và (b) không còn issue nào ở trạng thái `open`, `rebutted`, `insisted`, `fixed_pending_confirm`, `deadlocked`.
- Mọi phiên bản mới reset `approvals` về null.
- Critic KHÔNG được approve khi còn issue `blocker` hoặc `major` chưa ở trạng thái `resolved` hoặc `withdrawn`. Issue `minor` và `nit` còn mở thì cho phép approve nhưng phải ghi rõ "chấp nhận kèm tồn đọng".
- `approve` bắt buộc có trường `rationale` (ít nhất vài câu nói rõ đã kiểm tra những gì), để tránh gật đầu cho xong.
- Nếu còn issue `deadlocked`: `status="escalated"`, chờ người dùng quyết bằng tool `human_resolve`. Sau khi người dùng quyết hết các điểm deadlock, hệ thống tiếp tục vòng làm việc bình thường để hai bên xác nhận lại.
- Quá `max_review_rounds` mà chưa đồng thuận: `status="escalated"` với `finished_reason="max_rounds"`, kèm danh sách điểm còn treo.

# Các tool cần có

1. `start_session(task, author="claude", critic="gemini", initial_artifact=None, max_review_rounds=6, max_exchanges_per_issue=3, max_words_per_message=400)`
   Tạo phiên mới và lưu bản cũ vào `archive/`. Nếu có `initial_artifact` thì nó là v1 (do bên nào đó viết sẵn), không thì author phải tạo v1 đầu tiên.
2. `get_state(speaker)`
   Trả về: nhiệm vụ, vai trò của `speaker`, phiên bản mới nhất, danh sách issue (kèm luồng trao đổi), và các trường quan trọng sau:
   - `pending_actions`: danh sách việc cụ thể `speaker` phải làm ngay (ví dụ "Trả lời issue I2: accept/rebut/clarify", "Review phiên bản v3").
   - `instruction`: một đoạn tiếng Việt ngắn nói rõ bước tiếp theo, hoặc "Không có việc cho bạn: hãy báo người dùng chuyển sang cửa sổ kia", hoặc "Phiên đã kết thúc: <lý do>".
3. `submit_artifact(speaker, content, change_summary, addressed_issues=[])` (chỉ author)
   Nộp phiên bản mới. `change_summary` bắt buộc. Reset approvals. Các issue trong `addressed_issues` (đã được author accept) chuyển sang `fixed_pending_confirm`. Lỗi nếu có issue cần trả lời mà author chưa phản hồi.
4. `review_version(speaker, version, new_issues=[], confirmations=[], approve=false, rationale=None)` (chỉ critic)
   Một lần review gồm: các issue mới (`severity`, `text`, `suggestion`), xác nhận hay mở lại các issue `fixed_pending_confirm` (`confirm`/`reopen` kèm lý do), và có thể `approve` nếu đủ điều kiện luật. Chỉ review được phiên bản mới nhất.
5. `respond_to_issue(speaker, issue_id, action, content)` (chỉ author)
   `action` thuộc `accept|rebut|clarify`. `rebut` và `clarify` bắt buộc `content` có lý do cụ thể.
6. `reply_to_rebuttal(speaker, issue_id, action, content)` (chỉ critic)
   `action` thuộc `withdraw|insist`. `insist` bắt buộc nêu lỗ hổng cụ thể trong lập luận của author, không được chỉ lặp lại phản biện cũ.
7. `approve(speaker, version, rationale)` (cả hai)
   Duyệt phiên bản mới nhất. Author approve nghĩa là "tôi hài lòng giữ nguyên phiên bản này". Áp dụng các luật đồng thuận nói trên.
8. `wait_for_turn(speaker, timeout_seconds=45)`
   Poll file mỗi 1 giây cho đến khi `speaker` có `pending_actions` hoặc phiên kết thúc hoặc hết timeout. Giới hạn cứng 55 giây vì timeout tool của các client chưa rõ. Trả về `{ "ready": bool, ... }` kèm `instruction`.
9. `human_resolve(issue_id, decision, note)`
   Dành cho người dùng: chốt điểm bất đồng (ví dụ "theo author", "theo critic", hoặc phương án khác). Ghi vào `human_decisions` và đóng issue.
10. `abort_session(reason)`
    Dừng sớm.
11. `export_report(format="markdown")`
    Xuất báo cáo cuối: phiên bản cuối, trạng thái đồng thuận, bảng các issue và cách mỗi issue được giải quyết (ai nhường ai, vì sao), điểm tồn đọng, quyết định của con người. Ghi file `report-<session_id>.md` cạnh file trạng thái và trả về đường dẫn.

# Yêu cầu chung cho phản hồi của server

- Mọi lỗi (sai vai, sai lượt, thiếu lý do, vượt số từ, approve khi còn blocker) phải trả về văn bản hữu ích nói rõ cần làm gì tiếp, không ném traceback thô.
- Đếm từ theo khoảng trắng, có xử lý tiếng Việt hợp lý.
- Mọi thao tác ghi vào luồng của issue phải có `by` và `ts`.

# Prompt mẫu cho người dùng

Tạo `PROMPTS.md` gồm:

1. Prompt mở đầu cho AUTHOR và cho CRITIC (dán vào mỗi cửa sổ), có chỉ dẫn gọi `get_state` trước mỗi hành động, làm theo `pending_actions`, rồi `wait_for_turn` và lặp lại cho đến khi phiên kết thúc. Nếu `wait_for_turn` hết giờ thì gọi lại vài lần rồi báo người dùng.
   - Author: không chiều ý critic cho xong. Chỉ `accept` khi thực sự thấy phản biện đúng. Nếu không hợp lý thì `rebut` bằng lập luận hoặc bằng chứng cụ thể. Khi sửa thì liệt kê đúng issue đã xử lý.
   - Critic: nêu issue cụ thể, có mức độ nghiêm trọng, có gợi ý sửa. Phân biệt rõ blocker với nit. Thấy author bác bỏ có lý thì `withdraw` ngay. Chỉ `insist` khi chỉ ra được lỗ hổng cụ thể trong lập luận. Không approve chỉ để kết thúc.
   - Cả hai: khi bất đồng thật sự và cứ cãi tiếp không có thông tin mới, hãy để issue `deadlocked` cho con người, đừng cố thắng.
2. Prompt cho người dùng để khởi động (dán vào bất kỳ cửa sổ nào): gọi `start_session` với nhiệm vụ và vai trò mong muốn.

# Cấu hình và hướng dẫn cài đặt

Viết `README.md` bằng tiếng Việt gồm:

- Cài đặt, chạy thử độc lập bằng MCP Inspector.
- Lệnh `claude mcp add` cho Claude Code và đoạn JSON cho Antigravity, điền sẵn đường dẫn tuyệt đối, cho cả macOS và Windows. Nhấn mạnh hai bên PHẢI trỏ cùng một `REVIEW_ROOM_FILE`.
- Cách reload MCP trong Antigravity (lệnh `/mcp`) và cách xem log MCP của cả hai.
- Lỗi thường gặp: đường dẫn tương đối, in nhầm ra stdout, khóa file, hai bên dùng hai file trạng thái khác nhau.
- Quy trình thực tế: `start_session`, mở hai cửa sổ, dán prompt mở đầu, nhắc tay khi một bên dừng, xử lý các điểm `deadlocked` bằng `human_resolve`, rồi `export_report`.

# Kiểm thử

- Unit test (pytest) cho: máy trạng thái của issue (đủ các đường accept, rebut, withdraw, insist, deadlock, reopen), luật đồng thuận (không approve khi còn blocker, approve bị reset khi có phiên bản mới), ép vai và quyền, giới hạn số vòng, `human_resolve`, ghi đồng thời từ hai tiến trình, `wait_for_turn`.
- `scripts/simulate.py` chạy hai agent giả (hai tiến trình) với kịch bản có một issue được chấp nhận, một issue bị bác bỏ rồi critic rút lại, và một issue deadlock, để kiểm tra toàn bộ luồng mà không cần ứng dụng thật.

# Cấu trúc thư mục đề xuất

```
agents-debate/
  pyproject.toml
  README.md
  PROMPTS.md
  src/review_room/
    __init__.py
    server.py      # định nghĩa tool MCP
    state.py       # đọc/ghi JSON, khóa file
    rules.py       # máy trạng thái issue, luật đồng thuận, tính pending_actions
    words.py
  tests/
  scripts/simulate.py
```

# Cách làm việc

1. Tóm tắt kế hoạch trong vài dòng rồi bắt tay làm luôn. Chỉ hỏi lại khi gặp quyết định không thể đảo ngược.
2. Giữ `rules.py` thuần logic, không phụ thuộc MCP, để test được độc lập.
3. Chạy test và `simulate.py` thật, chỉ báo hoàn thành khi chúng pass. Nếu thấy chi tiết nào trong đặc tả mâu thuẫn hoặc quá phức tạp, hãy đơn giản hóa nhưng giữ đúng các nguyên tắc: issue có vòng đời, cho phép bác bỏ có lý do, đồng thuận cần cả hai bên duyệt cùng một phiên bản, deadlock chuyển cho con người.
4. Cuối cùng in ra: cách cài, hai lệnh cấu hình đã điền sẵn đường dẫn thực tế trên máy này, và các giả định đã đưa ra.

# Tiêu chí hoàn thành

- `simulate.py` chạy ra một báo cáo hoàn chỉnh với đủ ba loại kết cục issue (được giải quyết, rút lại, deadlock rồi human_resolve).
- Server khởi động sạch qua MCP Inspector và liệt kê đủ các tool.
- Hai tiến trình dùng chung một file trạng thái mà không hỏng dữ liệu.
- Không có phụ thuộc nào đòi hỏi API key.
