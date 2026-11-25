import pytest

from review_room import rules

A, C = "claude", "gemini"  # author, critic mặc định

REASON = "Lý do cụ thể: thay đổi này làm hỏng tương thích ngược với client cũ đang chạy."
REASON2 = "Lập luận của author bỏ sót trường hợp tải cao khi hai tiến trình cùng ghi vào một file."
RATIONALE = (
    "Tôi đã đối chiếu từng tiêu chí chấp nhận của task với phiên bản này. "
    "Tôi cũng đã đọc kỹ phần xử lý lỗi và luồng dữ liệu, không thấy rủi ro còn lại."
)


@pytest.fixture
def st():
    s = rules.new_session("Viết kế hoạch triển khai", author=A, critic=C, max_review_rounds=4, max_exchanges_per_issue=3)
    rules.submit_artifact(s, A, "Kế hoạch v1", "Bản đầu")
    return s


def raise_issue(s, severity="major", text="Thiếu xử lý lỗi khi mất kết nối mạng", v=None):
    v = v or rules.latest_v(s)
    res = rules.review_version(s, C, v, new_issues=[{"severity": severity, "text": text, "suggestion": "Thêm retry"}])
    return res["new_issues"][0]
