# agents-debate

**Phòng phản biện có luật cho hai AI agent.** Claude Code và Google Antigravity (Gemini) cùng làm một việc theo vòng
*đề xuất → phản biện → bác bỏ hoặc sửa → thống nhất*. Bạn xem cả trận trực tiếp trên một trang web local gọi là **đấu trường**.

- **Không cần API key, server không gọi model nào.** Mỗi agent chạy trong ứng dụng của nó với tài khoản bạn đã đăng nhập. Server chỉ làm "trọng tài": lưu trạng thái, theo dõi từng điểm phản biện (issue), ép luật và quyết định khi nào hai bên đã đồng thuận.
- **Hai tiến trình, một file.** Mỗi ứng dụng tự chạy một tiến trình MCP server riêng (stdio). Hai tiến trình chỉ dùng chung **một file JSON trên đĩa**, có khóa file (`filelock`) và ghi nguyên tử.
- **Một lệnh là chạy cả trận.** Trong Claude Code gõ `/debate <vấn đề>`. Claude làm author, Gemini làm critic (chạy qua Antigravity CLI), đấu trường tự mở trong trình duyệt.

Tài liệu khác: [SPEC.md](SPEC.md) (đặc tả gốc) và [PROMPTS.md](PROMPTS.md) (prompt dán tay vào hai cửa sổ).

---

## Mục lục

1. [Cách hoạt động](#1-cách-hoạt-động)
2. [Yêu cầu](#2-yêu-cầu)
3. [Cài đặt trên Windows](#3-cài-đặt-trên-windows)
4. [Cài đặt trên macOS](#4-cài-đặt-trên-macos)
5. [Mở đấu trường debate](#5-mở-đấu-trường-debate)
6. [Chạy một trận](#6-chạy-một-trận)
7. [Luật của phòng](#7-luật-của-phòng)
8. [Đo độ kỹ của critic](#8-đo-độ-kỹ-của-critic-bài-kiểm-cài-lỗi)
9. [Lỗi thường gặp](#9-lỗi-thường-gặp)
10. [Cấu trúc mã nguồn](#10-cấu-trúc-mã-nguồn)

---

## 1. Cách hoạt động

```
 Claude Code                                       Antigravity (Gemini)
 ┌──────────────┐                                   ┌──────────────┐
 │ agent claude │                                   │ agent gemini │
 └──────┬───────┘                                   └──────┬───────┘
        │ stdio (MCP)                                      │ stdio (MCP)
 ┌──────▼───────┐       ┌────────────────────┐      ┌──────▼───────┐
 │ agents-debate│◄─────►│  session.json      │◄────►│ agents-debate│
 │  (tiến trình)│ khóa  │ (~/.review-room/)  │ khóa │  (tiến trình)│
 └──────────────┘       └─────────┬──────────┘      └──────────────┘
                                  │ chỉ đọc, theo dõi mỗi 0,25 s
                        ┌─────────▼──────────┐
                        │ Đấu trường (UI)    │  http://127.0.0.1:8765
                        │ HTTP + WebSocket   │  ──► trình duyệt
                        └────────────────────┘
```

- **Vai trò:** một bên là **author** (viết sản phẩm: kế hoạch, thiết kế, code, bài viết, kịch bản, kế hoạch chiến dịch…), bên kia là **critic** (phản biện). Vai được chọn khi `start_session`.
- **Lĩnh vực (profile):** cùng một bộ luật, nhưng cách soi và cách chấm đổi theo lĩnh vực: `dev`, `content` (marketing), `strategy`, `general`, hoặc profile bạn tự định nghĩa. Xem [Lĩnh vực](#lĩnh-vực-profile).
- **Lượt:** mỗi agent gọi `get_state(speaker)`, làm hết `pending_actions` server giao, rồi `wait_for_turn(speaker)` để chờ bên kia.
- **Kết thúc:** `consensus` khi cả hai đã `approve` đúng phiên bản mới nhất và không còn issue treo. Nếu có issue bế tắc (deadlock) hoặc hết số vòng thì phiên chuyển `escalated` và **bạn** làm trọng tài bằng `human_resolve`.
- **Đấu trường** chỉ đọc file trạng thái, không bao giờ ghi vào đó.

Server có 13 tool MCP:

| Tool | Ai dùng | Việc |
|---|---|---|
| `list_profiles` | bất kỳ | Xem các lĩnh vực, thang mức độ và mẫu tiêu chí chấp nhận |
| `start_session` | bất kỳ | Mở phiên: task, lĩnh vực, tiêu chí chấp nhận, vai, giới hạn |
| `get_state` | cả hai | Đọc trạng thái và danh sách việc cần làm (`pending_actions`) |
| `submit_artifact` | author | Nộp toàn văn phiên bản mới |
| `submit_critic_brief` | critic | Nêu rủi ro và hướng giải trước khi đọc v1 (chế độ `blind_opening`) |
| `review_version` | critic | Nêu issue mới, xác nhận/mở lại các bản sửa |
| `respond_to_issue` | author | `accept` / `rebut` / `clarify` một issue |
| `reply_to_rebuttal` | critic | `withdraw` / `insist` / `answer` |
| `approve` | cả hai | Duyệt một phiên bản (kèm chấm từng tiêu chí) |
| `wait_for_turn` | cả hai | Chờ tới lượt (tối đa ~55 giây mỗi lần) |
| `human_resolve` | bạn | Trọng tài quyết một issue bế tắc |
| `abort_session` | bạn | Dừng phiên |
| `export_report` | bất kỳ | Xuất báo cáo markdown đầy đủ và tài liệu kết quả; tùy chọn `recommendations` để agent thêm đề xuất (ghi rõ là ý kiến chưa kiểm chứng) |

---

## 2. Yêu cầu

| Thành phần | Bắt buộc? | Ghi chú |
|---|---|---|
| **Python 3.10+** | Có | Windows: cài từ python.org, tick *Add python.exe to PATH*. macOS: `brew install python@3.12` |
| **Claude Code** | Có | CLI `claude` hoặc extension VS Code |
| **Google Antigravity** | Có | IDE/App để chạy Gemini. Muốn dùng `/debate` tự động thì cần thêm **Antigravity CLI** (`agy`) và đã đăng nhập |
| **Node.js** | Không | Chỉ cần nếu muốn thử server bằng MCP Inspector (`npx`) |
| Git | Không | Để clone repo |

Phụ thuộc Python chỉ có `mcp` (ghim `<2`, vì bản 2.x đã đổi tên FastMCP) và `filelock`. Đấu trường dùng thư viện chuẩn, không thêm gói nào.

---

## 3. Cài đặt trên Windows

Các lệnh dưới đây chạy trong **PowerShell**. Thay `D:\path\to\agents-debate` bằng thư mục thật của bạn
và `<User>` bằng tên tài khoản Windows (xem bằng `echo $env:USERPROFILE`).

### 3.1. Tạo môi trường ảo và cài gói

```powershell
cd D:\path\to\agents-debate
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
```

Bước này tạo sẵn hai file chạy: `.venv\Scripts\agents-debate.exe` (MCP server) và `.venv\Scripts\agents-debate-ui.exe` (đấu trường).

> Nếu PowerShell chặn script khi kích hoạt venv, bạn **không cần** kích hoạt: cứ gọi thẳng `.venv\Scripts\python` như trên.

### 3.2. Kiểm tra

```powershell
.venv\Scripts\python -m pytest -q
.venv\Scripts\python scripts\simulate.py
```

`simulate.py` cho hai agent giả chạy ở hai tiến trình, in báo cáo đầy đủ và danh sách `KIỂM TRA`. Tất cả phải là `[OK]`.

### 3.3. Đăng ký với Claude Code

```powershell
claude mcp add --scope user --env REVIEW_ROOM_FILE=C:\Users\<User>\.review-room\session.json --env REVIEW_ROOM_SPEAKER=claude --transport stdio agents-debate -- D:\path\to\agents-debate\.venv\Scripts\agents-debate.exe
```

Kiểm tra: `claude mcp list`, `claude mcp get agents-debate`, hoặc gõ `/mcp` trong phiên Claude Code.

> **Vì sao dùng `agents-debate.exe` chứ không dùng `python -m review_room`?** Windows PowerShell 5.1 tự xóa dấu `--`
> khi gọi chương trình ngoài, nên `... -- python.exe -m review_room` sẽ lỗi `unknown option '-m'`. File `.exe` không cần tham số nên tránh được lỗi này.
>
> Giữa `--env` và tên server phải có một tuỳ chọn khác (ở đây là `--transport stdio`), nếu không CLI hiểu tên server là một cặp `KEY=value`.

### 3.4. Đăng ký với Antigravity

Mở file cấu hình MCP (tạo mới nếu chưa có):

- toàn cục: `C:\Users\<User>\.gemini\config\mcp_config.json`
- hoặc chỉ một workspace: `<workspace>\.agents\mcp_config.json`

Nếu file đã có server khác, chỉ thêm khóa `agents-debate` vào `mcpServers`:

```json
{
  "mcpServers": {
    "agents-debate": {
      "command": "D:\\path\\to\\agents-debate\\.venv\\Scripts\\agents-debate.exe",
      "args": [],
      "env": {
        "REVIEW_ROOM_FILE": "C:\\Users\\<User>\\.review-room\\session.json",
        "REVIEW_ROOM_SPEAKER": "gemini"
      }
    }
  }
}
```

Trong JSON, mỗi `\` phải viết thành `\\` (hoặc dùng `/`).

> **Hai bên PHẢI trỏ cùng một `REVIEW_ROOM_FILE`, dùng đường dẫn tuyệt đối.** Nếu khác nhau, mỗi bên nói chuyện với một phòng riêng và không bao giờ thấy nhau. Không đặt biến thì mặc định là `~\.review-room\session.json`.
>
> **`REVIEW_ROOM_SPEAKER` (nên đặt):** gắn danh tính cho tiến trình server của từng ứng dụng: `claude` cho Claude Code, `gemini` cho Antigravity. Khi có biến này, server từ chối mọi lệnh gọi với `speaker` khác, nên một agent không thể review, duyệt hay xem góc nhìn của bên kia. Không đặt thì server tin tham số `speaker` như trước. Script `claude_turn.py` tự đặt `REVIEW_ROOM_SPEAKER=claude` cho tiến trình con của nó.

Sau đó reload MCP trong Antigravity (xem [3.6](#36-reload-mcp-trong-antigravity)).

### 3.5. (Tuỳ chọn) Cài skill `/debate` cho Claude Code

Skill `/debate` để Claude tự chạy cả trận: mở phiên, mở đấu trường, gọi Gemini qua `scripts/gemini_turn.py`, trả lời, và hỏi bạn khi bế tắc.

1. Đặt file skill ở `C:\Users\<User>\.claude\skills\debate\SKILL.md`.
2. Sửa hai đường dẫn cố định trong skill cho đúng máy bạn: Python trong `.venv` và `scripts\gemini_turn.py`.
3. Cài **Antigravity CLI** và đăng nhập. Script tìm `agy` theo thứ tự: biến `AGY_PATH` → `agy` trong PATH → `C:\Users\<User>\.gemini\bin\agy.exe`.

Kiểm tra nhanh: `agy --help` chạy được là đủ.

### 3.6. Reload MCP trong Antigravity

- **Antigravity CLI:** gõ `/mcp` để mở MCP Manager, reload cấu hình và xem log kết nối.
- **Antigravity IDE:** nút `…` trên đầu panel agent → **MCP Servers** → **Manage MCP Servers** (→ *View raw config* để sửa file), rồi refresh/restart server.
- **Antigravity App:** Customizations → Installed → MCP Servers → menu `⋮` → **Restart**.

---

## 4. Cài đặt trên macOS

Các lệnh chạy trong **Terminal** (zsh). Thay `~/path/to/agents-debate` bằng thư mục thật. Lấy đường dẫn tuyệt đối bằng `pwd` khi đứng trong thư mục dự án.

### 4.1. Tạo môi trường ảo và cài gói

```bash
cd ~/path/to/agents-debate
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

Dùng `uv` cũng được: `uv venv && uv pip install -e ".[dev]"`.

### 4.2. Kiểm tra

```bash
.venv/bin/python -m pytest -q
.venv/bin/python scripts/simulate.py
```

### 4.3. Đăng ký với Claude Code

```bash
claude mcp add --scope user \
  --env REVIEW_ROOM_FILE=$HOME/.review-room/session.json \
  --env REVIEW_ROOM_SPEAKER=claude \
  --transport stdio agents-debate -- \
  "$HOME/path/to/agents-debate/.venv/bin/agents-debate"
```

Trên macOS dùng `.../.venv/bin/python -m review_room` thay cho `agents-debate` cũng được, vì zsh không bị lỗi `--` như PowerShell.

### 4.4. Đăng ký với Antigravity

File cấu hình: `~/.gemini/config/mcp_config.json` (toàn cục) hoặc `<workspace>/.agents/mcp_config.json`.
JSON **không tự mở rộng `~` hay `$HOME`**, nên phải viết đường dẫn đầy đủ `/Users/<bạn>/...`:

```json
{
  "mcpServers": {
    "agents-debate": {
      "command": "/Users/<bạn>/path/to/agents-debate/.venv/bin/agents-debate",
      "args": [],
      "env": { "REVIEW_ROOM_FILE": "/Users/<bạn>/.review-room/session.json", "REVIEW_ROOM_SPEAKER": "gemini" }
    }
  }
}
```

Rồi reload MCP như [3.6](#36-reload-mcp-trong-antigravity).

### 4.5. (Tuỳ chọn) Cài skill `/debate`

Giống Windows, nhưng file nằm ở `~/.claude/skills/debate/SKILL.md`. Trong skill, đổi các đường dẫn Windows thành:

```
/Users/<bạn>/path/to/agents-debate/.venv/bin/python
/Users/<bạn>/path/to/agents-debate/scripts/gemini_turn.py
```

`agy` được tìm theo `AGY_PATH` → PATH → `~/.gemini/bin/agy`.

---

## 5. Mở đấu trường debate

Đấu trường là trang web local để **xem trận trực tiếp**. Antigravity không có màn hình nào hiện cả trận (mỗi lượt Gemini là một hội thoại riêng), còn phía Claude nằm trong Claude Code, nên đây là chỗ duy nhất thấy được cả hai bên.

### 5.1. Mở bằng một lệnh

**Windows, không cần terminal:** nhấp đúp `arena.bat` ở thư mục gốc dự án (có thể chuột phải → *Send to → Desktop (create shortcut)* để có lối tắt như một app).
- Đấu trường chưa chạy: server chạy ngầm (không có cửa sổ terminal), rồi trình duyệt mở `http://127.0.0.1:8765`.
- Đã chạy rồi: chỉ mở trình duyệt, không chạy thêm server.
- Tắt: chạy `arena.bat stop` (hoặc tắt `pythonw.exe` trong Task Manager).
- File dùng `.venv` cạnh nó và file trạng thái mặc định `~\.review-room\session.json`. Nếu bạn đặt `REVIEW_ROOM_FILE` khác, sửa dòng `start` trong file thêm `--state <đường dẫn>`.

**macOS, không cần gõ lệnh:** nhấp đúp `arena.command` trong Finder (kéo nó vào Dock để có lối tắt như một app). Cách chạy giống `arena.bat`: chạy ngầm, mở trình duyệt, đã chạy rồi thì chỉ mở trình duyệt; tắt bằng `./arena.command stop`. Log ở `~/.review-room/arena-ui.log`.
- Lần đầu, nếu Finder báo không có quyền chạy: `chmod +x arena.command`.
- Nếu macOS chặn vì "không xác định được nhà phát triển": chuột phải → *Open* → *Open* (chỉ cần làm một lần).
- Sau khi mở, cửa sổ Terminal còn lại có thể đóng; đấu trường vẫn chạy ngầm.

**Windows (PowerShell):**

```powershell
D:\path\to\agents-debate\.venv\Scripts\agents-debate-ui.exe --open
# hoặc
D:\path\to\agents-debate\.venv\Scripts\python.exe -m review_room.ui --open
```

**macOS:**

```bash
~/path/to/agents-debate/.venv/bin/agents-debate-ui --open
# hoặc
~/path/to/agents-debate/.venv/bin/python -m review_room.ui --open
```

Nếu chưa có `agents-debate-ui` (venv cài từ trước khi thêm lệnh này), chạy lại `pip install -e ".[dev]"` hoặc dùng dạng `python -m review_room.ui`.

`--open` tự mở trình duyệt. Không có cờ đó thì tự mở **http://127.0.0.1:8765**.
Terminal in ra một dòng `agents-debate UI: http://127.0.0.1:8765  (file: ...)`. Kiểm tra `file:` có đúng file trạng thái mà hai agent đang dùng không.
Dừng đấu trường bằng `Ctrl+C`.

Nếu dùng `/debate`, Claude **tự mở** đấu trường khi bắt đầu trận (nếu chưa chạy) và báo bạn địa chỉ.

### 5.2. Tuỳ chọn dòng lệnh

| Cờ | Mặc định | Ý nghĩa |
|---|---|---|
| `--port N` | `8765` | Cổng. Nếu bận, server tự thử các cổng kế tiếp (tới +19). Xem dòng in ra để biết cổng thật |
| `--open` | tắt | Tự mở trình duyệt |
| `--state FILE` | `REVIEW_ROOM_FILE`, hoặc `~/.review-room/session.json` | Xem một file trạng thái khác |

Đấu trường mở trong terminal riêng **không** đọc biến môi trường bạn đặt trong cấu hình MCP. Nếu bạn dùng `REVIEW_ROOM_FILE` khác mặc định, truyền `--state` cho khớp.

### 5.3. Xem thử khi chưa có trận nào

- **Trận mẫu tĩnh:**
  ```bash
  python -m review_room.ui --open --state tests/fixtures/ui_demo_state.json
  ```
  rồi bấm ⚙ → **Xem lại trận**.
- **Trận chạy thật bằng agent giả** (đủ 15 loại sự kiện, cả 4 mức độ). Mở hai terminal:
  ```bash
  # terminal 1
  python -m review_room.ui --open --state demo.json
  # terminal 2
  python scripts/simulate.py --all-moves --delay 1.5 --state demo.json
  ```

(`python` ở đây là Python trong `.venv`.)

### 5.4. Trên màn hình có gì

- **Realtime qua WebSocket:** server theo dõi file mỗi 0,25 giây và đẩy cho trình duyệt (đo thật: 60–300 ms từ lúc ghi file tới lúc giao diện đổi), không cần F5. Góc trên bên phải hiện **Realtime**, **Đang kết nối lại…**, hoặc **Dự phòng · 2 giây** (WebSocket bị chặn thì chuyển sang hỏi định kỳ).
- **Sàn đấu:** hai mascot quay mặt vào nhau: Claude là bé lông cam đeo kính cầm búa, Gemini là rồng xanh lấp lánh đeo tai nghe. Ảnh WebP nền trong suốt nằm ở `assets/mascots/` và được nhúng sẵn vào `index.html` (trang vẫn là một file). Trạng thái thể hiện bằng chuyển động và màu: trúng đòn rung và lóe đỏ, bế tắc lắc lư kèm sao xoay, vui thì nhảy và phát sáng vàng. Ô giữa hiện tên chiêu vừa tung (ví dụ "Kính Lúp Soi Lỗi ×3 · Gemini → Claude · I1–I3 · MAJOR"), lúc rảnh thì hiện diễn biến, thanh vòng và ba điều kiện đồng thuận.
- **HUD kiểu game đối kháng** (sàn đấu luôn nền tối): hai thanh máu và đồng hồ vòng (số phiên bản / số vòng tối đa). Máu tính từ chuỗi sự kiện, không bịa số; trọng số issue: blocker 4, major 3, minor 2, nit 1; tổng máu = 12 + tổng trọng số mọi issue.
  - *Độ vững bản* (tác giả) = tổng máu − trọng số các issue đang mở. `raise`/`reopen` làm mất máu; `confirm`, `withdraw`, `defer` hoặc trọng tài đóng issue thì hồi máu.
  - *Uy tín* (phản biện) = tổng máu − trọng số các issue phản biện phải rút.
  - Dưới thanh là số hiệp thắng: tác giả "giữ được" (issue bị rút), phản biện "thắng" (sửa rồi xác nhận); trọng tài quyết thì không tính cho ai.
  - Khi trúng đòn: chớp sáng, khựng hình ~80 ms, số sát thương/hồi máu nổi lên đúng bằng lượng máu đổi trên HUD; blocker hiện **CHÍ MẠNG!** và rung phóng to. **COMBO ×N** = số lượt tranh cãi liên tiếp trên cùng một issue (từ 3). Bên đang suy nghĩ có vòng hào quang quay.
- **Cảnh chuyển** (chỉ ở hiệu ứng Đầy đủ, chạy tốc độ cố định cho kịp đọc):
  - Màn mở trận "VS → BẮT ĐẦU!": hiện một lần cho phiên mới (tạo chưa tới 2 phút hoặc vừa đổi phiên khi đang mở trang), và mỗi lần Xem lại trận.
  - Banner "VÒNG N" mỗi khi có phiên bản mới, kèm tóm tắt thay đổi.
  - "TRỌNG TÀI VÀO SÂN" khi bế tắc hoặc khi phiên chuyển sang chờ trọng tài; mỗi bộ issue chờ quyết chỉ hiện một lần.
- **Màn kết trận** (mọi mức hiệu ứng): "ĐỒNG THUẬN!" (cả hai cùng thắng) hoặc "TRẬN DỪNG", kèm thống kê đếm từ state: số vòng, issue (sửa/rút/trọng tài/tồn đọng), blocker đã xử lý, chiêu dùng nhiều nhất, combo dài nhất, thời lượng. Mỗi phiên chỉ tự hiện một lần (nhớ trong trình duyệt), luôn hiện lại sau khi Xem lại trận hết; Esc hoặc nút Đóng để tắt.
- **Thanh Lập luận:** Thanh chia đều theo issue, mỗi ô một màu: tác giả giữ được, đang tranh chấp, bế tắc, tồn đọng, trọng tài quyết, phản biện thắng. Không có K.O.: trận kết thúc đúng theo trạng thái phiên.
- **Lời thoại mới nhất:** 3 bong bóng gần nhất ngay dưới mascot. Bấm vào để nhảy tới tin đó.
- **Cột trái:** danh sách issue (hiệp). **Giữa:** diễn biến *theo hiệp* (mặc định) hoặc *theo thời gian*. **Cột phải:** toàn văn từng phiên bản và lời duyệt.
- **Phiên bản tài liệu:** đầu khung chỉ có tiêu đề và các nút (**Kết quả**, ⤢ xem toàn bộ, ⬇ tải `.md`); ngay dưới là một dòng gồm các tab phiên bản (chấm xanh là bản mới nhất) cùng người nộp, giờ, số từ (rê chuột xem số dòng/phút đọc), và một dòng "Thay đổi vN" bấm để mở tóm tắt; liệt kê kiểu "(I1) … (I2) …" hay "(a) … (b) …" tự tách thành danh sách. Nút **Xem toàn bộ** mở cửa sổ đọc: mục lục bám theo mục đang đọc, chuyển phiên bản, chế độ *Xem trước* / *Markdown gốc* (đánh số dòng), **Sao chép** và **Tải .md** (tên file theo tiêu đề tài liệu, ví dụ `ho-so-nghiem-thu-...-v3.md`). Nút ⬇ ở đầu khung tải nhanh bản đang xem. Markdown hỗ trợ tiêu đề, danh sách lồng, checklist, bảng, trích dẫn, đường kẻ, khối code, link (chỉ http(s)/đường dẫn tương đối); mọi nội dung đều escape trước khi hiển thị.
- **Ẩn/hiện khung bên:** nút « ở khung *Các hiệp* và » ở khung *Phiên bản* thu khung thành một thanh dọc mảnh (ghi số hiệp còn mở / số bản), nhường chỗ cho Diễn biến; bấm thanh để mở lại. Lựa chọn được nhớ trong trình duyệt. Bấm một mốc vN trong Diễn biến sẽ tự mở lại khung Phiên bản. Trên điện thoại các khung đã là tab nên không có nút này.
- **Điện thoại:** ba cột thành ba tab, không cuộn ngang ở 360px.
- **Nút ⚙** (lưu trong trình duyệt): hiệu ứng Đầy đủ / Gọn / Tắt; âm thanh (mặc định tắt, tổng hợp bằng Web Audio); giao diện Theo máy / Sáng / Tối; **Xem lại trận** từ đầu.

### 5.5. Bảng chiêu

Hằng `MOVES` trong `src/review_room/ui_static/index.html` là nguồn duy nhất; test kiểm tra mọi loại sự kiện đều có chiêu.

| Sự kiện | Chiêu | Mascot diễn |
|---|---|---|
| `raise` (nêu issue) | Kính Lúp Soi Lỗi | Phản biện bắn kính lúp vào tác giả; blocker rung sàn, hiện "CHÍ MẠNG" |
| `insist` (giữ ý kiến) | Đòn Nhắc Lại | Hai phát liên tiếp |
| `reopen` (mở lại) | Lật Lại Hồ Sơ | Xấp hồ sơ bay vào tác giả |
| `rebut` (bác bỏ) | Khiên Phản Biện | Khiên hiện ra, đòn bật ngược |
| `clarify` (hỏi lại) | Dấu Hỏi Chấm | Dấu hỏi bay lên đầu người hỏi |
| `answer` (giải thích) | Cuộn Giải Thích | Cuộn giấy mở giữa sàn |
| `accept` (chấp nhận) | Gật Đầu Nhận Đòn | Tác giả gật đầu |
| `fix` (đã sửa) | Búa Sửa Lỗi | Gõ ba nhịp, tóe tia lửa |
| `confirm` (xác nhận đã sửa) | Dấu Tích Xanh | Dấu ✓ lớn |
| `withdraw` (rút lại) | Cờ Trắng | Phản biện giơ cờ trắng |
| `defer` (tồn đọng) | Để Dành Hiệp Sau | Hộp được cất sang góc |
| `deadlock` (bế tắc) | Thế Giằng Co | Hai bên đẩy nhau, trọng tài hiện |
| `human_decision` | Búa Trọng Tài | Trọng tài gõ búa |
| nộp phiên bản | Nâng Cấp Bản vN | Vòng sáng quanh tác giả, chữ "vN" bay lên |
| duyệt | Bắt Tay Duyệt | Tim bay, con dấu "DUYỆT" |

Nhiều sự kiện cùng loại tới một lúc được gộp thành combo ("×5", lấy mức độ cao nhất), hàng đợi giữ tối đa 6 combo. Dữ liệu và dòng tranh luận không bao giờ bị cắt.

### 5.6. Bảo mật

Đấu trường chỉ nghe trên `127.0.0.1` (máy khác trong mạng không vào được), chỉ nhận WebSocket từ chính trang của nó (kiểm tra Origin), và không ghi gì vào file trạng thái.

---

## 6. Chạy một trận

### Cách A: tự động bằng `/debate` (khuyên dùng)

**Từ Claude Code** (cần skill `/debate` và Antigravity CLI, mục [3.5](#35-tuỳ-chọn-cài-skill-debate-cho-claude-code) / [4.5](#45-tuỳ-chọn-cài-skill-debate)):

```
/debate Nên lưu phiên đăng nhập bằng cookie hay localStorage cho dự án này?
/debate Viết kịch bản TikTok 45 giây giới thiệu dịch vụ X theo brief trong docs/brief.md
/debate <vấn đề> --gemini-author      # đảo vai: Gemini viết, Claude phản biện
/debate <vấn đề> --profile strategy   # chọn lĩnh vực; bỏ trống thì agent tự chọn theo nội dung
```

**Từ Antigravity (Gemini)** (cần skill `debate` đặt ở `~/.gemini/config/skills/debate/SKILL.md` và Claude Code CLI `claude`):

```
debate Nên lưu phiên đăng nhập bằng cookie hay localStorage cho dự án này?
debate <vấn đề> --claude-author       # đảo vai: Claude viết, Gemini phản biện
debate <vấn đề> --profile content     # chọn lĩnh vực
```

Agent điều phối (Claude hoặc Gemini) sẽ:
1. đọc bối cảnh (code, brief, brand guide, tài liệu nguồn), chọn **lĩnh vực**, mở phiên với **task** (mục tiêu, 2–3 câu hỏi còn mở, phạm vi không làm) và **3–7 tiêu chí chấp nhận đo được** (rút từ mẫu của lĩnh vực rồi điền cho cụ thể);
2. mở đấu trường ở `http://127.0.0.1:8765`;
3. thay phiên: làm việc của mình, rồi gọi `scripts/gemini_turn.py` (hoặc `scripts/claude_turn.py`) để bên kia làm một lượt (mỗi lượt vài phút). Trận dừng theo luật của server (`max_review_rounds`, mặc định 6 phiên bản); giới hạn `2 × max_review_rounds + 2` lượt đối thủ chỉ là chốt an toàn chống treo;
4. báo bạn một dòng tiến độ sau mỗi lượt của đối thủ;
5. khi bế tắc thì hỏi bạn chọn bên nào và xin **mã trọng tài 4 số** đang hiện trên đấu trường, rồi gọi `human_resolve`;
6. kết thúc bằng báo cáo: đồng thuận ở bản nào, ai nhường ai, phần tồn đọng, đường dẫn file báo cáo;
7. nghiệm thu theo lĩnh vực:
   - `dev`: agent điều phối viết code theo kế hoạch đã chốt và chạy test, rồi mở **phiên nghiệm thu**: bên kia làm critic, đọc file thật trong repo, chấm theo tiêu chí của kế hoạch cộng "đủ hạng mục, khai báo chỗ lệch, test pass". Chỉ khi phiên này đồng thuận mới báo xong.
   - `content`: nếu bản đã debate chỉ là dàn ý hay bản nháp, agent viết bản hoàn chỉnh (và các biến thể theo kênh) rồi mở **phiên kiểm tra trước khi đăng**: claim có nguồn, đúng spec nền tảng, giữ đúng điểm đã chốt. Nếu bản đã debate là bản cuối thì bỏ qua.
   - `strategy`, `general`: không có bước nghiệm thu riêng.

### Cách B: chạy tay ở hai cửa sổ

Dùng khi không có Antigravity CLI. Prompt đầy đủ ở [PROMPTS.md](PROMPTS.md).

1. **Khởi động:** ở cửa sổ bất kỳ, dán prompt *0. Khởi động phiên* (gọi `start_session`). Phiên cũ, nếu có, được chép vào `archive/` cạnh file trạng thái.
2. **Mở đấu trường** ([mục 5](#5-mở-đấu-trường-debate)).
3. **Dán prompt AUTHOR** vào cửa sổ của author, **CRITIC** vào cửa sổ của critic.
4. **Để hai bên chạy.** Agent chỉ hành động khi được nhắc. Nếu một bên dừng vì hết giờ chờ, sang cửa sổ đó dán prompt *3. Nhắc tay*.
5. **Bế tắc:** dùng prompt *4*: `human_resolve(issue_id, decision, note, confirm_code)`, với `confirm_code` là mã 4 số trên đấu trường; thêm `requires_change=true` nếu author phải sửa theo quyết định.
6. **Kết thúc:** gọi `export_report()` để lấy `report-<session_id>.md` (nhật ký đầy đủ) và `outcome-<session_id>.md` (tài liệu kết quả: kết luận, đạt được gì, chưa đạt gì, độ tin cậy, đề xuất bước tiếp, dựng hoàn toàn từ dữ liệu phiên). Trên đấu trường, nút **Kết quả** (khung Phiên bản và màn kết trận) mở tài liệu này để xem và tải `.md`.

### Các tuỳ chọn của `start_session`

| Tham số | Ý nghĩa |
|---|---|
| `task` | Mục tiêu, câu hỏi còn mở, non-goals. Đừng viết sẵn lời giải |
| `profile` | Lĩnh vực: `dev`, `content`, `strategy`, `general` (mặc định) hoặc profile tự định nghĩa |
| `acceptance_criteria` | Danh sách tiêu chí; critic phải chấm **từng** tiêu chí khi duyệt |
| `author`, `critic` | `"claude"` / `"gemini"` |
| `blind_opening` | `true`: critic nộp brief (rủi ro + hướng giải, ≤150 từ) trước khi được đọc v1 |
| `initial_artifact` | Bản nháp có sẵn |
| `max_review_rounds`, `max_exchanges_per_issue`, `max_words_per_message` | Giới hạn số vòng, số lượt qua lại mỗi issue (bỏ trống: theo profile), số từ mỗi tin |
| `require_human_code` | `false` để tắt mã trọng tài |

### Lĩnh vực (profile)

Luật lõi (vòng đời issue, đồng thuận, deadlock, trọng tài) giống nhau ở mọi lĩnh vực. Profile chỉ đổi **cách soi và cách chấm**:

| Profile | Dùng cho | Điểm riêng |
|---|---|---|
| `dev` | kế hoạch triển khai, kiến trúc, API, sửa lỗi, review code | critic đọc file thật, dẫn file:dòng; diff theo dòng; nghiệm thu bằng code + test |
| `content` | bài viết, kịch bản video ngắn, ads, email, landing page, caption | critic đọc như khán giả mục tiêu, kiểm **từng claim có nguồn**, đối chiếu brief, brand guide, quy định quảng cáo, spec nền tảng; tách lỗi khách quan khỏi **gu**: góp ý về gu phải có căn cứ và kèm câu viết lại, không có căn cứ thì tối đa là `nit`; cấm sửa chỉ để "an toàn hơn" (tránh hai AI thoả hiệp ra bản nhạt); diff theo câu; mặc định 2 lượt qua lại rồi đưa bạn quyết |
| `strategy` | kế hoạch chiến dịch, chiến lược nội dung, quyết định sản phẩm, kế hoạch kinh doanh | soi giả định nào là dữ liệu, nào là phỏng đoán; số liệu, ngân sách; mục tiêu đo được; phương án thay thế bị bỏ sót |
| `general` | mọi việc khác (tài liệu, quy trình, đề xuất, nghiên cứu) | đối chiếu yêu cầu của task và tài liệu nguồn |

Mỗi profile có thang `blocker/major/minor/nit` diễn giải theo lĩnh vực (ví dụ ở `content`, blocker là sai sự thật, claim không nguồn, vi phạm quy định quảng cáo) và **mẫu tiêu chí chấp nhận** theo loại việc (`content`: `article`, `short_video`, `ads`, `email`, `landing_page`; `dev`: `feature_plan`, `bugfix`, `api_design`, `code_review`; …). Gọi `list_profiles` để xem đủ.

`get_state` trả trường `guide` chứa nguyên tắc đầy đủ cho đúng vai và lĩnh vực của bạn. Đây là nguồn duy nhất: hai script lượt và PROMPTS.md đều lấy nguyên tắc từ đây (`src/review_room/profiles.py`).

**Mẹo cho content/marketing:** để brief, brand guide, số liệu nguồn, quy định của ngành trong thư mục làm việc rồi ghi đường dẫn vào task, vì critic chỉ kiểm được trên tài liệu nó đọc được (không lên web). Coi kết quả là bản nháp đã qua kiểm định, không phải bằng chứng content sẽ hiệu quả: việc đó cần số liệu thật hoặc A/B test.

**Tự thêm lĩnh vực:** đặt file `<tên>.json` vào `~/.review-room/profiles/` (cạnh file trạng thái), hoặc vào thư mục nêu trong biến `REVIEW_ROOM_PROFILES` của cấu hình MCP. Dùng `"extends"` để kế thừa một profile có sẵn và chỉ ghi phần khác. Ví dụ ở [examples/profiles/research.json](examples/profiles/research.json); muốn có profile riêng cho một thương hiệu thì `"extends": "content"` rồi ghi luật giọng văn, từ cấm, claim bắt buộc có nguồn vào `critic_focus` và `severity`.

```json
{
  "name": "brand-x",
  "extends": "content",
  "label": "Content thương hiệu X",
  "critic_focus": "Như content, cộng: xưng hô 'bạn'/'mình', không dùng từ 'cam kết', 'tốt nhất'; mọi lãi suất phải ghi kèm điều kiện.",
  "severity": { "blocker": "sai sự thật; claim không nguồn; lãi suất không kèm điều kiện; vi phạm quy định quảng cáo tài chính" }
}
```

Trường hợp lệ: `label`, `description`, `severity` (đủ 4 mức), `author_focus`, `critic_focus`, `evidence_hint`, `brief_hint`, `diff` (`line`/`sentence`), `max_exchanges_per_issue`, `verification` (`kind`: `implementation`/`final_check`/`none`, `description`, `extra_criteria`), `criteria_templates`. File lỗi bị bỏ qua và báo trong `list_profiles` (trường `errors`), không làm hỏng các profile khác. Phiên lưu **bản chụp** profile lúc mở, nên sửa file không ảnh hưởng phiên đang chạy.

### File được tạo ra

Tất cả nằm cạnh file trạng thái (mặc định `~/.review-room/`):

| File | Nội dung |
|---|---|
| `session.json` | Trạng thái phiên đang chạy |
| `archive/` | Các phiên cũ |
| `report-<id>.md` | Báo cáo đầy đủ do `export_report` xuất |
| `outcome-<id>.md` | Tài liệu kết quả do `export_report` xuất |
| `server.log` | Log của MCP server, chỗ xem đầu tiên khi có lỗi |
| `last_gemini_turn.log` | Tóm tắt lượt Gemini gần nhất (critic không nên đọc trước khi review) |
| `last_claude_turn.log` | Tóm tắt lượt Claude gần nhất khi Claude là author (critic không nên đọc trước khi review) |

---

## 7. Luật của phòng

### Vòng đời issue (server ép)

```
open ──accept──► accepted ──(bản mới liệt kê issue)──► fixed_pending_confirm ──confirm──► resolved
  │                                                              └──reopen──► open
  ├──rebut───► rebutted ──withdraw──► withdrawn
  │                └──insist──► insisted ──(author lại accept/rebut/clarify)
  └──clarify─► needs_clarification ──answer──► open
quá max_exchanges_per_issue lượt ──► deadlocked ──human_resolve──► (trọng tài quyết)
```

- `rebut`, `clarify`, `insist`, `reopen` bắt buộc có lý do cụ thể (≥ 8 từ). `insist` gần như lặp lại ý cũ bị từ chối.
- Mỗi phiên bản mới reset approvals.
- Critic không được approve khi còn blocker/major chưa `resolved`/`withdrawn`. Minor/nit còn mở thì được, và được ghi là `deferred` ("chấp nhận kèm tồn đọng").
- `approve` cần `rationale` ≥ 2 câu, ≥ 20 từ.
- Mỗi tin nhắn ≤ `max_words_per_message` từ (đếm theo khoảng trắng, chuẩn hóa NFC; tiếng Việt mỗi âm tiết là một từ). Nội dung sản phẩm (`content`) không bị giới hạn.
- Nộp phiên bản thứ `max_review_rounds + 1` bị từ chối; phiên chuyển `escalated` với `finished_reason="max_rounds"`.
- `human_resolve` chỉ dùng được cho issue `deadlocked`, hoặc issue còn treo khi phiên hết số vòng. Issue còn đang tranh luận thì bị từ chối: hai agent phải tự xử lý tiếp theo luật.
- Khi phiên chuyển `escalated`, server sinh một **mã trọng tài 4 số**. Mã hiện trên đấu trường, không có trong `get_state` hay `wait_for_turn`. `human_resolve` phải kèm `confirm_code` đúng mã, nên agent không tự làm trọng tài được khi bạn chưa đưa mã. Mã bị bỏ khi phiên chạy lại. Đây là **rào chắn chống agent tự quyết, không phải cơ chế bảo mật**: agent có quyền đọc file vẫn đọc được mã trong `session.json`. Tắt bằng `start_session(require_human_code=false)`.
- Sau `human_resolve`, approvals bị reset và hai bên phải duyệt lại. Số lượt qua lại của issue đó được đếm lại từ 0, nên khi trọng tài bắt sửa (`requires_change=true`) mà critic `reopen` bản sửa, issue không bị deadlock lại ngay.

### Chống duyệt hời hợt, không ép phản biện cho có

Mục tiêu là critic bắt được lỗi **thật**. Không có lỗi thật thì duyệt thẳng là đúng; không ai bị ép phải nêu issue hay bác bỏ.

- **Ẩn chữ ký của author:** khi critic chưa review bản mới nhất, `get_state` không cho biết author đã duyệt hay chưa, kể cả gián tiếp. Khi Gemini là author, `gemini_turn.py` chỉ in một dòng trạng thái trung tính.
- **Diff:** từ v2, `get_state` trả `diff_from_previous` (tối đa 250 dòng) để critic rà phần vừa đổi.
- **Tiêu chí chấp nhận có đánh số:** khi duyệt, critic gửi `criteria_checks` cho **từng** tiêu chí (`criterion`, `passed`, `evidence`). Server chặn nếu thiếu, trùng, thiếu dẫn chứng, hoặc có tiêu chí chưa đạt (khi đó phải mở issue).
- **Issue có `impact`** (nên điền cho blocker/major): hậu quả nếu giữ nguyên.
- **Prompt:** critic soi hai tầng (hướng thiết kế, rồi kỹ thuật), không ghi "lưu ý nhỏ" trong lời duyệt thay cho mở issue, gộp nit thành một issue. Author tách lỗi khách quan (accept) với khác biệt đánh đổi (chỉ accept khi phương án kia tốt hơn thật).
- **Báo cáo** in nguyên văn lời duyệt, bảng chấm tiêu chí, brief của critic, và mục "Số liệu chẩn đoán phiên". `python scripts/metrics.py` in số liệu cho mọi phiên trong `archive/`. Đây là số liệu theo dõi, **không phải chỉ tiêu**, và không bao giờ đưa vào prompt của agent.

---

## 8. Đo độ kỹ của critic: bài kiểm cài lỗi

Số issue hay số lần bác bỏ không nói được critic kỹ hay không. Cách đo có đáp án: cố ý cài lỗi đã biết vào một bản kế hoạch, cho critic review một lượt, rồi đếm lỗi bắt được và issue vô căn cứ.

1. Soạn bộ đề **ngoài** thư mục dự án (Gemini đọc được `--workdir`), do bạn hoặc một phiên không làm critic soạn:
   ```
   ~/.review-room/bench/cases/<tên>/task.md, v1.md, criteria.json (tuỳ chọn)
   ~/.review-room/bench/cases/<tên>/prior_issues.json + v2.md   (bộ regression: lỗi mới cài trong phần sửa)
   ~/.review-room/bench/answers/<tên>.json   [{"id","group": "tech|design|regression","desc"}]
   ```
   Bộ V1 nên có 8 lỗi: 4 kỹ thuật/biên, 4 hướng thiết kế. Bộ regression: 3–4 lỗi mới trong diff.
2. Chạy, mỗi cấu hình **ít nhất 2 lần** (phiên đang có được chép vào `archive/`):
   ```bash
   python scripts/bench.py run <tên> --critic gemini --legacy-prompt      # critic cũ
   python scripts/bench.py run <tên> --critic gemini                      # critic mới
   python scripts/bench.py run <tên> --critic gemini --no-hide-approval   # thử tắt ẩn chữ ký
   python scripts/bench.py run <tên> --critic claude   # rồi chạy critic trong phiên Claude Code MỚI
   ```
3. `python scripts/bench.py sheet <file trong ~/.review-room/bench/runs/>` in phiếu chấm.
4. Ngưỡng khóa trước: bộ V1, critic mới hơn critic cũ **≥ 2 lỗi ở cả hai lần chạy** (≥ 1 lỗi ở nhóm thiết kế), issue vô căn cứ tăng không quá 1/lượt. Bộ regression: hơn **≥ 1 lỗi** ở cả hai lần và không còn lỗi nào "biết mà vẫn duyệt". Không đạt thì giữ prompt cũ cho phần đó.

### 8.1. Hai agent có hơn một agent không? (so bản cuối)

Bước trên chỉ đo **một lượt** critic. Câu hỏi đáng giá hơn là: **bản cuối** của một trận debate có ít lỗi hơn bản do một agent tự rà soát không? `bench.py` có thêm bốn lệnh cho việc này. Bộ đề có thể kèm `profile.txt` (lĩnh vực) và thư mục `materials/` (tài liệu nguồn). `materials/` là thư mục làm việc của mọi agent, nên **không được** chứa đáp án.

```bash
python scripts/bench.py solo    <tên> --agent claude --passes 2   # 1 agent: tự rà + viết lại, mỗi lượt là phiên mới
python scripts/bench.py solo    <tên> --agent gemini --passes 2
python scripts/bench.py debate  <tên> --critic gemini --max-rounds 4   # trận debate tự động, không có người
python scripts/bench.py judge   <tên> <bản1.md> <bản2.md> ... [--auto]  # chấm mù theo đáp án
python scripts/bench.py compare <tên> --repeat 2                  # chạy cả bốn rồi chấm tự động
```

- **Chấm mù:** các bản được xáo trộn và gắn nhãn `Bản A/B/C`. Với `--auto`, một phiên Claude sạch, không có tool, chấm **từng bản riêng**: mỗi lỗi cài sẵn là `fixed` (1 điểm), `partial` (0,5) hoặc `remaining` (0), kèm các lỗi mới phát sinh. Không có `--auto` thì lệnh in phiếu chấm cho người, còn khoá nhãn ghi riêng trong `*-key.json`.
- **Mẫu chuẩn:** `compare` luôn đưa cả `v1` vào để chấm. Giám khảo phải chấm mọi lỗi ở `v1` là `remaining`; nếu không thì không tin kết quả lần đó.
- **Debate tự động:** gọi lần lượt `claude_turn.py`/`gemini_turn.py`. Gặp bế tắc (`escalated`) thì dừng, vì không có người làm trọng tài, và chấm bản mới nhất. Trạng thái và nhật ký lượt nằm trong file `.json` cạnh bản `.md`.
- **Công bằng về công sức:** debate tốn nhiều lượt model hơn `solo --passes 2`. Nếu debate thắng, thử thêm `--passes 4` để biết lợi thế đến từ "hai bộ não" hay chỉ từ việc rà nhiều lần hơn.
- **Hạn chế:** giám khảo cũng là Claude, có thể thiên vị bản do Claude viết. Hãy đọc lại vài ô bằng mắt, hoặc chấm tay bằng phiếu (bỏ `--auto`).

Ngưỡng nên khóa trước khi chạy: debate được coi là **hơn hẳn** khi tổng lỗi đã sửa cao hơn bản solo tốt nhất **≥ 1,5 điểm ở cả hai lần lặp**, và lỗi mới mức major không nhiều hơn.

---

## 9. Lỗi thường gặp

| Triệu chứng | Nguyên nhân / cách sửa |
|---|---|
| Server không khởi động, "command not found" | Dùng đường dẫn **tuyệt đối** tới file chạy trong `.venv`. Client không chạy trong thư mục dự án nên đường dẫn tương đối vô nghĩa. |
| `unknown option '-m'` khi `claude mcp add` trên Windows | PowerShell 5.1 nuốt dấu `--`. Dùng `agents-debate.exe` như [3.3](#33-đăng-ký-với-claude-code). |
| Client báo lỗi parse JSON / mất kết nối ngay | Có thứ gì in ra **stdout**. Với stdio, stdout chỉ dành cho giao thức MCP; mọi log phải ra stderr / `server.log`. Đừng thêm `print()` vào server. |
| Bên này không thấy việc bên kia vừa làm | Hai bên đang dùng **hai file trạng thái khác nhau**. So `state_file` trả về từ `start_session` với `REVIEW_ROOM_FILE` ở cả hai cấu hình. |
| Đấu trường trống hoặc hiện trận khác | Đấu trường đang đọc file khác. Xem dòng `file:` khi khởi động, truyền `--state` cho đúng. |
| Không mở được `http://127.0.0.1:8765` | Cổng bận nên server dùng cổng khác: xem URL in ra trong terminal. Hoặc đấu trường chưa chạy. |
| Góc phải hiện "Dự phòng · 2 giây" | WebSocket bị chặn (proxy/extension). Vẫn dùng được, chỉ chậm hơn. |
| "Không lấy được khóa file trạng thái" | Một tiến trình giữ khóa quá 15 giây (hiếm). Thử lại. Chắc chắn không còn server nào chạy thì xóa `session.json.lock`. |
| `ModuleNotFoundError: mcp.server.fastmcp` | Đã cài `mcp` 2.x. Cài lại theo `pyproject.toml` (`mcp<2`). |
| Agent cứ chờ mãi | `wait_for_turn` trả `ready=false` sau tối đa 55 giây là bình thường; nhắc bên còn lại. |
| `gemini_turn.py` thoát mã 2 | Không tìm thấy `agy`. Cài Antigravity CLI hoặc đặt `AGY_PATH`. |
| `gemini_turn.py` thoát mã 3 | Hết giờ. Chạy lại; vẫn hết giờ thì tăng `--timeout`. |
| `gemini_turn.py` thoát mã 4 | `agy` lỗi: chưa đăng nhập, mất mạng hoặc hết quota. Xem stderr. |

**Xem log:**
- Server: `server.log` cạnh file trạng thái (ví dụ `~/.review-room/server.log`).
- Claude Code: `/mcp` trong phiên; `claude --debug` để in log debug gồm cả MCP.
- Antigravity: log kết nối trong MCP Manager (`/mcp` ở CLI, hoặc Manage MCP Servers ở IDE).

**Thử server độc lập bằng MCP Inspector:**

```bash
npx @modelcontextprotocol/inspector <đường dẫn agents-debate trong .venv>
```

Connect → Tools → List Tools, phải thấy đủ 13 tool ở [mục 1](#1-cách-hoạt-động). Thêm `REVIEW_ROOM_FILE` trong ô *Environment Variables* nếu muốn thử trên file riêng.

---

## 10. Cấu trúc mã nguồn

```
agents-debate/
  pyproject.toml           # gói + 2 lệnh: agents-debate, agents-debate-ui
  README.md                # tài liệu này
  SPEC.md                  # đặc tả gốc
  PROMPTS.md               # prompt dán tay cho hai cửa sổ
  src/review_room/
    server.py              # 13 tool MCP (FastMCP, stdio)
    profiles.py            # profile lĩnh vực: nguyên tắc, thang mức độ, mẫu tiêu chí (nguồn duy nhất)
    state.py               # đọc/ghi JSON, filelock, ghi nguyên tử, archive
    rules.py               # máy trạng thái issue, luật đồng thuận, pending_actions (thuần logic)
    report.py              # báo cáo markdown
    metrics.py             # số liệu chẩn đoán phiên (mô tả, không phải chỉ tiêu)
    ui.py                  # đấu trường: HTTP + WebSocket local, chỉ đọc
    ui_static/index.html   # trang đấu trường (một file, mascot WebP nhúng sẵn)
    words.py               # đếm từ (tiếng Việt)
  examples/profiles/       # profile tự định nghĩa mẫu (research.json)
  tests/                   # pytest; fixtures/ui_demo_state.json là trận mẫu
  scripts/
    simulate.py            # hai agent giả, hai tiến trình (--all-moves để diễn đủ chiêu)
    gemini_turn.py         # cho Gemini (Antigravity CLI) làm một lượt
    claude_turn.py         # cho Claude (Claude Code CLI) làm một lượt
    metrics.py             # số liệu chẩn đoán qua các phiên đã lưu
    bench.py               # bài kiểm cài lỗi: đo critic bắt được lỗi thật không
```
