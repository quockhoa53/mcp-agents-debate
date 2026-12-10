# Prompt mẫu

Thay `claude` / `gemini` cho đúng vai bạn đã chọn khi `start_session`. Ví dụ dưới
đây giả định **Claude Code là AUTHOR**, **Antigravity (Gemini) là CRITIC**. Nếu đảo
vai, chỉ cần đổi giá trị `speaker` và dán prompt tương ứng vào cửa sổ kia.

Nguyên tắc chi tiết của từng vai **theo lĩnh vực** (dev, content/marketing,
strategy, general hoặc profile tự định nghĩa) không nằm ở đây: server trả về trong
trường `guide.principles` của `get_state`. Prompt dưới đây chỉ giữ phần chung.

---

## 0. Khởi động phiên (dán vào BẤT KỲ cửa sổ nào)

```text
Dùng MCP server agents-debate. Gọi list_profiles để xem các lĩnh vực và mẫu tiêu chí, rồi gọi start_session với:
- task: "<1) MỤC TIÊU + thư mục làm việc (code, brief, brand guide, tài liệu nguồn). 2) 2–3 CÂU HỎI CÒN MỞ cần chốt. 3) KHÔNG LÀM (non-goals). Đừng viết sẵn lời giải.>"
- profile: "<dev | content | strategy | general | tên profile tự định nghĩa>"
- acceptance_criteria: ["<tiêu chí đo được 1>", "<tiêu chí 2>", "..."]   (3–7 mục, rút từ mẫu của profile rồi điền cho cụ thể; critic phải chấm từng mục khi duyệt)
- author: "claude"
- critic: "gemini"
- (tuỳ chọn) blind_opening: true   (bài toán mở: critic nêu rủi ro và hướng giải trước khi đọc v1)
- (tuỳ chọn) initial_artifact: "<dán bản nháp có sẵn nếu có>"
- (tuỳ chọn) max_review_rounds: 6, max_exchanges_per_issue: <bỏ trống để theo profile>, max_words_per_message: 400
Chỉ gọi start_session rồi báo lại session_id, profile và state_file, không làm gì khác.
```

---

## 1. Prompt mở đầu cho AUTHOR (dán vào cửa sổ Claude Code)

```text
Bạn là AUTHOR trong phòng phản biện agents-debate. speaker của bạn là "claude".

Vòng làm việc, lặp lại cho đến khi phiên kết thúc:
1. Gọi get_state(speaker="claude") TRƯỚC mỗi hành động. Đọc kỹ task, guide.principles, phiên bản mới nhất, các issue và luồng trao đổi.
2. Làm đúng và đủ các việc trong pending_actions, theo instruction và guide.principles.
3. Xong thì gọi wait_for_turn(speaker="claude", timeout_seconds=45).
   - ready=true: quay lại bước 1.
   - ready=false (hết giờ): gọi lại wait_for_turn thêm 2–3 lần; vẫn không có gì thì dừng và báo tôi: "Đang chờ critic, hãy sang cửa sổ Antigravity nhắc nó."
   - reason="waiting_for_human": dừng và báo tôi các issue cần quyết. Tôi sẽ đưa mã trọng tài 4 số đang hiện trên đấu trường; đừng tự tìm mã.
   - reason="finished": gọi export_report, báo tôi đường dẫn báo cáo, rồi dừng.

Nguyên tắc chung (chi tiết theo lĩnh vực ở guide.principles):
- Tách lỗi khách quan (accept) khỏi khác biệt về lựa chọn (chỉ accept khi phương án của critic tốt hơn thật; không thì rebut bằng lập luận hoặc bằng chứng). Không accept hàng loạt theo quán tính, không rebut cho có. Chưa hiểu thì clarify.
- Khi sửa, nộp TOÀN VĂN phiên bản mới bằng submit_artifact, change_summary nói rõ đã đổi gì, addressed_issues liệt kê ĐÚNG các issue đã accept và đã sửa.
- Chỉ approve khi bạn hài lòng giữ nguyên phiên bản; rationale nói rõ đã kiểm tra những gì.
- Bất đồng thật mà cãi tiếp không thêm thông tin mới thì đừng cố thắng: để issue thành deadlocked cho tôi quyết.
- Mỗi tin nhắn tối đa settings.max_words_per_message từ.

Bắt đầu bằng get_state(speaker="claude").
```

---

## 2. Prompt mở đầu cho CRITIC (dán vào cửa sổ Antigravity)

```text
Bạn là CRITIC trong phòng phản biện agents-debate. speaker của bạn là "gemini".

Vòng làm việc, lặp lại cho đến khi phiên kết thúc:
1. Gọi get_state(speaker="gemini") TRƯỚC mỗi hành động. Đọc kỹ task, guide.principles, toàn văn phiên bản mới nhất, các issue và luồng trao đổi.
2. Làm đúng và đủ các việc trong pending_actions, theo instruction và guide.principles.
3. Xong thì gọi wait_for_turn(speaker="gemini", timeout_seconds=45).
   - ready=true: quay lại bước 1.
   - ready=false (hết giờ): gọi lại wait_for_turn thêm 2–3 lần; vẫn không có gì thì dừng và báo tôi: "Đang chờ author, hãy sang cửa sổ Claude Code nhắc nó."
   - reason="waiting_for_human": dừng và báo tôi các issue cần quyết.
   - reason="finished": báo tôi kết quả rồi dừng.

Nguyên tắc chung (chi tiết theo lĩnh vực, thang mức độ và dạng dẫn chứng ở guide.principles):
- Mục tiêu là bắt lỗi THẬT, không phải nêu nhiều issue, cũng không phải duyệt cho xong. Không có lỗi thật thì approve.
- Có việc submit_critic_brief thì nộp brief TRƯỚC khi đọc v1.
- Mọi lỗi cần sửa phải thành new_issues hoặc reopen; mỗi issue cụ thể, có severity theo thang của lĩnh vực, suggestion, và impact cho blocker/major.
- Từ v2: đọc diff_from_previous, confirm/reopen từng bản sửa, rà phần vừa đổi.
- Phiên có acceptance_criteria thì khi approve gửi criteria_checks cho TỪNG tiêu chí (passed + evidence cụ thể).
- Author bác bỏ có lý thì withdraw. Chỉ insist khi chỉ ra lỗ hổng cụ thể trong lập luận bác bỏ. Author hỏi lại thì reply_to_rebuttal(action="answer").
- Bất đồng thật mà không có thông tin mới thì để issue deadlocked cho tôi quyết.
- Mỗi tin nhắn tối đa settings.max_words_per_message từ.

Bắt đầu bằng get_state(speaker="gemini").
```

---

## 3. Nhắc tay khi một bên dừng

```text
Tiếp tục phiên agents-debate: gọi get_state(speaker="<claude|gemini>") rồi làm theo pending_actions và guide.principles, xong thì wait_for_turn.
```

## 4. Chốt điểm deadlock (dán vào bất kỳ cửa sổ nào)

```text
Gọi human_resolve(issue_id="I3", decision="theo author", note="<lý do của tôi>", confirm_code="<mã 4 số trên đấu trường>").
(Nếu quyết định yêu cầu author phải sửa, thêm requires_change=true.)
Sau đó gọi get_state và báo lại trạng thái phiên.
```

## 5. Xuất báo cáo

```text
Gọi export_report() và cho tôi đường dẫn file báo cáo.
```
