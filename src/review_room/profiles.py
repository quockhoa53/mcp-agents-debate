"""Profile lĩnh vực: cùng một bộ luật phản biện, khác nhau ở cách soi và cách chấm.

Luật lõi (vòng đời issue, đồng thuận, deadlock) không đổi theo lĩnh vực. Profile chỉ
quyết định:
- nguyên tắc riêng cho author và critic (ghép với nguyên tắc chung `CORE`);
- thang mức độ blocker/major/minor/nit diễn giải theo lĩnh vực;
- dạng dẫn chứng (evidence) khi chấm tiêu chí;
- diff theo dòng (code) hay theo câu (văn xuôi);
- số lượt qua lại mặc định trước khi deadlock;
- cách nghiệm thu sau khi chốt (viết code + test, kiểm tra trước khi đăng, hoặc không);
- mẫu tiêu chí chấp nhận gợi ý cho từng loại việc.

Đây là nguồn DUY NHẤT của nguyên tắc: get_state trả về `guide`, các script lượt
(`gemini_turn.py`, `claude_turn.py`) dựng prompt từ đây.

Profile tự định nghĩa: file JSON `<tên>.json` trong `<thư mục file trạng thái>/profiles/`
hoặc các thư mục trong biến `REVIEW_ROOM_PROFILES` (phân tách bằng `os.pathsep`).
Có thể `"extends": "<profile có sẵn>"` để chỉ ghi đè phần khác biệt.
Module này thuần dữ liệu cộng một hàm đọc thư mục; luật (`rules.py`) chỉ nhận dict.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

SEVERITY_KEYS = ("blocker", "major", "minor", "nit")
DIFF_MODES = ("line", "sentence")
VERIFICATION_KINDS = ("implementation", "final_check", "none")
MAX_TEMPLATE_CRITERIA = 12
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")

CORE = {
    "critic": (
        "Nguyên tắc CRITIC (chung). Mục tiêu là bắt lỗi THẬT, không phải nêu nhiều issue và cũng không phải duyệt cho xong.\n"
        "- Nếu pending_actions có submit_critic_brief: nộp brief TRƯỚC (rủi ro trọng yếu + hướng giải bạn tự nghĩ), rồi mới đọc v1. "
        "Dùng brief để tìm điểm mù của v1, không ép author theo hướng của bạn nếu hướng của họ đạt mục tiêu tương đương.\n"
        "- Review v1 theo 2 tầng: (1) hướng đi và giả định: có cách gọn hay tốt hơn không, giả định nào chưa kiểm chứng, đánh đổi nào bị giấu; "
        "(2) chi tiết: đối chiếu tài liệu nguồn và các chỗ dễ sai của lĩnh vực (xem bên dưới). Hướng đi đã hợp lý thì ghi rõ vì sao chấp nhận; không bịa phản biện.\n"
        "- Ở v2 trở đi: đọc diff_from_previous, confirm/reopen từng bản sửa, và RÀ PHẦN VỪA ĐỔI để tìm lỗi mới phát sinh.\n"
        "- Mọi lỗi cần sửa PHẢI thành new_issues hoặc reopen. Cấm viết kiểu 'lưu ý nhỏ, không chặn duyệt' trong rationale. "
        "Minor/nit muốn để sau cũng ghi thành issue (khi bạn approve chúng thành tồn đọng minh bạch).\n"
        "- Chống thổi phồng: mỗi issue nêu chỗ sai và hậu quả thực tế (điền impact cho blocker/major); không tách một nguyên nhân gốc thành nhiều issue; "
        "gộp các nit vụn vào MỘT issue dạng danh sách. Xếp severity theo thang của lĩnh vực bên dưới.\n"
        "- Không có lỗi thật thì approve, không nêu issue cho có. Nếu phiên có acceptance_criteria, khi approve gửi criteria_checks cho TỪNG tiêu chí "
        "(passed + evidence cụ thể theo dạng dẫn chứng của lĩnh vực); tiêu chí chưa đạt thì mở issue thay vì duyệt. rationale nói rõ đã kiểm những gì.\n"
        "- Author bác bỏ có lý thì withdraw. Chỉ insist khi chỉ ra được lỗ hổng cụ thể trong lập luận của author, không lặp ý cũ. "
        "Author hỏi lại (needs_clarification) thì reply_to_rebuttal(action='answer')."
    ),
    "author": (
        "Nguyên tắc AUTHOR (chung). Tách hai loại phản biện: lỗi khách quan thì accept; khác biệt về đánh đổi hay lựa chọn thì chỉ accept "
        "khi thấy phương án của critic tốt hơn thật, còn không thì rebut bằng lập luận, ưu tiên của task hoặc bằng chứng. "
        "Không accept hàng loạt theo quán tính, cũng không rebut cho có. Chưa hiểu thì clarify.\n"
        "Khi sửa, nộp TOÀN VĂN bản mới bằng submit_artifact, change_summary rõ ràng, addressed_issues liệt kê đúng các issue đã accept và đã sửa. "
        "Chỉ approve khi hài lòng giữ nguyên phiên bản."
    ),
}

BUILTIN: dict[str, dict] = {
    "dev": {
        "label": "Phần mềm / kỹ thuật",
        "description": "Kế hoạch triển khai, thiết kế kiến trúc hoặc API, review code, sửa lỗi, refactor.",
        "severity": {
            "blocker": "sai yêu cầu, hỏng chức năng, mất hoặc hỏng dữ liệu, lỗ hổng bảo mật, không chạy được",
            "major": "rủi ro lớn: trường hợp biên chưa xử lý, hiệu năng, tương thích ngược, khó bảo trì, thiếu test cho phần rủi ro",
            "minor": "cải thiện được: cấu trúc, tên gọi, xử lý lỗi phụ, tài liệu",
            "nit": "định dạng, câu chữ, sở thích cá nhân",
        },
        "author_focus": (
            "Lỗi khách quan ở lĩnh vực này: sai sự thật về code hay hệ thống, mâu thuẫn, thiếu trường hợp biên. "
            "Trước khi rebut, kiểm tra lại file thật; dẫn file:dòng hoặc output làm bằng chứng."
        ),
        "critic_focus": (
            "Đối chiếu file thật trong thư mục dự án (chỉ đọc), không đoán. Soi trường hợp biên, xử lý lỗi, đồng thời, bảo mật, "
            "tương thích ngược, hiệu năng, khả năng test; xem hướng thiết kế có gọn hơn được không."
        ),
        "evidence_hint": "mục nào của bản, file:dòng nào, lệnh hoặc test nào",
        "brief_hint": "Đọc task và phần codebase liên quan",
        "diff": "line",
        "max_exchanges_per_issue": 3,
        "verification": {
            "kind": "implementation",
            "description": "Sau khi chốt kế hoạch: viết code, chạy test, rồi mở phiên nghiệm thu để critic đọc file thật trong repo.",
            "extra_criteria": [
                "Mọi hạng mục của kế hoạch đã chốt đều được hiện thực; chỗ lệch đã khai báo kèm lý do",
                "<lệnh test> chạy pass",
            ],
        },
        "criteria_templates": {
            "feature_plan": [
                "Mỗi yêu cầu của task ánh xạ tới ít nhất một hạng mục cụ thể",
                "Nêu rõ file hoặc module sẽ đổi và lý do",
                "Liệt kê và xử lý các trường hợp biên, lỗi chính",
                "Có kế hoạch test: test nào chứng minh tính năng chạy đúng",
                "Không phá hành vi hiện có, hoặc nêu rõ chỗ phá và cách chuyển đổi",
            ],
            "bugfix": [
                "Nêu nguyên nhân gốc có bằng chứng (log, dòng code, bước tái hiện)",
                "Bản sửa xử lý nguyên nhân gốc, không chỉ triệu chứng",
                "Có test tái hiện lỗi: fail trước khi sửa, pass sau khi sửa",
                "Không làm hỏng hành vi liên quan (liệt kê chỗ đã kiểm)",
            ],
            "api_design": [
                "Mỗi endpoint hoặc hàm có input, output, mã lỗi rõ ràng",
                "Xử lý xác thực, phân quyền và dữ liệu không hợp lệ",
                "Có chiến lược phiên bản và tương thích ngược",
                "Có ví dụ request/response cho luồng chính",
            ],
            "code_review": [
                "Mọi thay đổi đều phục vụ mục tiêu của thay đổi",
                "Không còn lỗi đúng/sai đã biết",
                "Test bao phủ các nhánh mới",
                "Không lộ bí mật, không mở lỗ hổng bảo mật",
            ],
        },
    },
    "content": {
        "label": "Content / marketing",
        "description": "Bài viết, kịch bản video ngắn, quảng cáo, email, landing page, caption, thông cáo báo chí.",
        "severity": {
            "blocker": (
                "sai sự thật; claim hoặc con số không có căn cứ; vi phạm pháp luật, quy định quảng cáo của ngành hay chính sách nền tảng; "
                "trái luật cứng của brand guide; có thể gây khủng hoảng truyền thông"
            ),
            "major": (
                "lệch brief, sai đối tượng hay mục tiêu; thông điệp chính mờ; thiếu hoặc sai CTA; hook yếu khiến mất người xem ngay đầu; "
                "sai spec nền tảng (độ dài, thời lượng, định dạng)"
            ),
            "minor": "mạch, nhịp, cấu trúc, độ dài chưa tối ưu; ví dụ chưa đắt; chuyển ý gượng",
            "nit": "chọn từ, dấu câu, chính tả nhỏ, sở thích giọng văn không có căn cứ",
        },
        "author_focus": (
            "Lỗi khách quan ở lĩnh vực này: sai sự thật, claim không nguồn, lệch brief, trái brand guide hay quy định, sai spec nền tảng. "
            "Khác biệt về gu (hook, giọng, chọn từ) thì bạn giữ quyền quyết nếu có lý do (brief, đối tượng, dữ liệu); khi rebut nói rõ căn cứ. "
            "Đừng để bản bị làm phẳng thành giọng an toàn, chung chung chỉ để hết tranh luận."
        ),
        "critic_focus": (
            "Đọc như khán giả mục tiêu ghi trong task: họ có dừng lại ở hook không, hiểu thông điệp chính không, biết làm gì tiếp không. "
            "Kiểm TỪNG claim, con số, so sánh, lời hứa: có nguồn trong tài liệu được cung cấp không; không có thì là issue. "
            "Đối chiếu brief, brand guide, quy định quảng cáo của ngành và nền tảng, spec nền tảng. "
            "Tách lỗi khách quan khỏi khác biệt về gu: với gu, CHỈ nêu khi có căn cứ (brief, đối tượng, dữ liệu) và PHẢI kèm phương án viết lại cụ thể "
            "trong suggestion; gu không có căn cứ thì tối đa là nit. Không đề xuất sửa chỉ để 'an toàn hơn' khi không có rủi ro cụ thể; đừng làm phẳng giọng văn."
        ),
        "evidence_hint": "đoạn hoặc câu nào của bản, đối chiếu mục nào của brief, brand guide hay nguồn số liệu",
        "brief_hint": "Đọc task, brief, brand guide và tài liệu nguồn",
        "diff": "sentence",
        "max_exchanges_per_issue": 2,
        "verification": {
            "kind": "final_check",
            "description": (
                "Chỉ khi bản đã debate là dàn ý, brief hay bản nháp và sau đó phải viết bản hoàn chỉnh (hoặc nhiều biến thể, nhiều kênh): "
                "viết bản cuối rồi mở phiên kiểm tra trước khi đăng. Nếu bản đã debate chính là bản cuối thì bỏ qua."
            ),
            "extra_criteria": [
                "Mọi claim, con số, so sánh đều có nguồn trong tài liệu được cung cấp, hoặc đã được bỏ",
                "Đúng spec của từng nền tảng hoặc kênh (độ dài, thời lượng, định dạng, số ký tự)",
                "Giữ đúng các điểm đã chốt ở phiên trước; chỗ đổi đã khai báo kèm lý do",
            ],
        },
        "criteria_templates": {
            "article": [
                "Tiêu đề nêu rõ lợi ích hoặc vấn đề của đối tượng mục tiêu",
                "Đoạn mở đầu trả lời 'vì sao tôi nên đọc' trong tối đa 3 câu",
                "Mỗi luận điểm có ví dụ hoặc dữ liệu có nguồn",
                "Có CTA rõ ràng ở cuối, khớp mục tiêu trong brief",
                "Độ dài trong khoảng <X–Y> chữ; từ khoá <…> xuất hiện tự nhiên",
            ],
            "short_video": [
                "Hook nằm trong 3 giây đầu và nói thẳng vấn đề hoặc lợi ích của người xem",
                "Tổng thời lượng ≤ <N> giây; lời thoại khớp hình từng cảnh",
                "Chỉ một thông điệp chính",
                "CTA cụ thể ở cuối",
                "Không có claim nào vi phạm chính sách nền tảng hay quy định quảng cáo của ngành",
            ],
            "ads": [
                "Headline và mô tả nằm trong giới hạn ký tự của nền tảng",
                "Lợi ích chính nêu trước tính năng",
                "Mọi con số và so sánh có căn cứ",
                "CTA khớp trang đích",
                "Tuân thủ chính sách quảng cáo của nền tảng và của ngành",
            ],
            "email": [
                "Tiêu đề ≤ <N> ký tự, không có dấu hiệu spam",
                "Preheader bổ sung cho tiêu đề, không lặp lại",
                "Một CTA chính, nổi bật",
                "Nội dung đúng phân khúc người nhận ghi trong brief",
            ],
            "landing_page": [
                "Màn hình đầu nêu rõ dành cho ai, được gì, làm gì tiếp",
                "Mỗi phần trả lời một thắc mắc hoặc phản đối chính của khách",
                "Có bằng chứng xã hội hoặc số liệu có nguồn",
                "CTA nhất quán, lặp lại đúng chỗ",
            ],
        },
    },
    "strategy": {
        "label": "Chiến lược / kế hoạch",
        "description": "Kế hoạch chiến dịch marketing, chiến lược nội dung, quyết định sản phẩm, kế hoạch kinh doanh, so sánh phương án.",
        "severity": {
            "blocker": "mâu thuẫn với mục tiêu hoặc ràng buộc cứng (ngân sách, pháp lý, thời hạn); giả định cốt lõi sai; số liệu sai làm đổi kết luận",
            "major": (
                "giả định quan trọng chưa kiểm chứng; thiếu chỉ số đo thành công; rủi ro lớn chưa có phương án; "
                "bỏ sót phương án thay thế đáng cân nhắc; nguồn lực không khớp kế hoạch"
            ),
            "minor": "ưu tiên, trình tự, mốc thời gian chưa tối ưu; lập luận còn lỏng ở chi tiết",
            "nit": "câu chữ, trình bày",
        },
        "author_focus": (
            "Lỗi khách quan: số liệu hay phép tính sai, mâu thuẫn mục tiêu hoặc ràng buộc, logic hổng. "
            "Khác biệt về lựa chọn chiến lược thì rebut bằng mục tiêu, ràng buộc, dữ liệu; nói rõ đánh đổi thay vì giấu."
        ),
        "critic_focus": (
            "Kiểm từng giả định: cái nào là dữ liệu, cái nào là phỏng đoán; phỏng đoán quan trọng phải có cách kiểm chứng. "
            "Kiểm số liệu, phép tính, ngân sách. Mỗi mục tiêu phải có chỉ số đo, mốc thời gian và người chịu trách nhiệm. "
            "Tìm phương án thay thế bị bỏ sót và rủi ro lớn chưa có phương án dự phòng."
        ),
        "evidence_hint": "mục nào của bản, số liệu hay nguồn nào, phép tính nào",
        "brief_hint": "Đọc task và tài liệu nguồn (số liệu, nghiên cứu, ràng buộc)",
        "diff": "sentence",
        "max_exchanges_per_issue": 3,
        "verification": {
            "kind": "none",
            "description": "Kế hoạch đã chốt là sản phẩm cuối. Nếu sau đó phải viết content hay code theo kế hoạch thì mở phiên mới với profile content hoặc dev.",
            "extra_criteria": [],
        },
        "criteria_templates": {
            "campaign_plan": [
                "Mục tiêu đo được (chỉ số, con số, thời hạn)",
                "Đối tượng mục tiêu mô tả cụ thể, có insight",
                "Kênh và ngân sách được phân bổ có lý do",
                "Có lịch triển khai với mốc và người phụ trách",
                "Có cách đo và ngưỡng để điều chỉnh giữa chừng",
            ],
            "decision": [
                "Có ít nhất 2 phương án được xem xét nghiêm túc",
                "So sánh theo cùng một bộ tiêu chí có trọng số",
                "Nêu rõ giả định quyết định kết quả và cách kiểm chứng",
                "Có điều kiện để xem lại quyết định",
            ],
            "content_strategy": [
                "Mỗi trụ cột nội dung gắn với một mục tiêu kinh doanh",
                "Mỗi kênh có vai trò và tần suất rõ ràng",
                "Có chỉ số đo cho từng trụ cột",
                "Nguồn lực sản xuất khả thi",
            ],
        },
    },
    "general": {
        "label": "Chung",
        "description": "Mọi loại việc khác: tài liệu, quy trình, đề xuất, nghiên cứu, học tập.",
        "severity": {
            "blocker": "sai sự thật hoặc sai yêu cầu khiến sản phẩm không đạt mục tiêu của task",
            "major": "thiếu phần quan trọng, lập luận hổng, rủi ro lớn chưa xử lý",
            "minor": "cải thiện được về cấu trúc, độ rõ, độ đầy đủ",
            "nit": "câu chữ, trình bày",
        },
        "author_focus": "Lỗi khách quan: sai sự thật, mâu thuẫn, thiếu phần task yêu cầu.",
        "critic_focus": "Đối chiếu từng yêu cầu của task và tài liệu nguồn; kiểm sự thật, logic, độ đầy đủ; đọc như người sẽ dùng sản phẩm.",
        "evidence_hint": "mục nào của bản, đối chiếu tài liệu nào",
        "brief_hint": "Đọc task và tài liệu nguồn",
        "diff": "sentence",
        "max_exchanges_per_issue": 3,
        "verification": {"kind": "none", "description": "Không có bước nghiệm thu riêng.", "extra_criteria": []},
        "criteria_templates": {
            "document": [
                "Trả lời đủ mọi câu hỏi và yêu cầu trong task",
                "Mỗi khẳng định quan trọng có căn cứ",
                "Người đọc mục tiêu làm theo được mà không cần hỏi thêm",
                "Không có mâu thuẫn nội bộ",
            ],
        },
    },
}

DEFAULT = "general"
LEGACY = "dev"  # phiên tạo trước khi có profile


class ProfileError(ValueError):
    pass


def builtin(name: str) -> dict:
    p = copy.deepcopy(BUILTIN[name])
    p["name"] = name
    p["source"] = "builtin"
    return p


def validate(p: dict) -> dict:
    name = p.get("name", "")
    if not NAME_RE.match(str(name)):
        raise ProfileError(f"Tên profile '{name}' không hợp lệ: chỉ chữ thường, số, '-', '_', tối đa 40 ký tự.")
    for key in ("label", "description", "author_focus", "critic_focus", "evidence_hint", "brief_hint"):
        if not isinstance(p.get(key), str) or not p[key].strip():
            raise ProfileError(f"Profile '{name}': thiếu trường '{key}' (chuỗi không rỗng).")
    sev = p.get("severity")
    if not isinstance(sev, dict) or set(sev) != set(SEVERITY_KEYS) or not all(isinstance(v, str) and v.strip() for v in sev.values()):
        raise ProfileError(f"Profile '{name}': 'severity' phải có đủ và chỉ đủ {', '.join(SEVERITY_KEYS)}, mỗi mục là chuỗi.")
    if p.get("diff") not in DIFF_MODES:
        raise ProfileError(f"Profile '{name}': 'diff' phải là một trong {DIFF_MODES}.")
    mx = p.get("max_exchanges_per_issue")
    if not isinstance(mx, int) or isinstance(mx, bool) or mx < 1:
        raise ProfileError(f"Profile '{name}': 'max_exchanges_per_issue' phải là số nguyên >= 1.")
    ver = p.get("verification")
    if not isinstance(ver, dict) or ver.get("kind") not in VERIFICATION_KINDS:
        raise ProfileError(f"Profile '{name}': 'verification.kind' phải là một trong {VERIFICATION_KINDS}.")
    ver.setdefault("description", "")
    ver.setdefault("extra_criteria", [])
    if not all(isinstance(c, str) and c.strip() for c in ver["extra_criteria"]):
        raise ProfileError(f"Profile '{name}': 'verification.extra_criteria' phải là danh sách chuỗi.")
    tpl = p.get("criteria_templates", {})
    if not isinstance(tpl, dict):
        raise ProfileError(f"Profile '{name}': 'criteria_templates' phải là object {{loại việc: [tiêu chí, ...]}}.")
    for kind, items in tpl.items():
        if not isinstance(items, list) or not items or len(items) > MAX_TEMPLATE_CRITERIA or not all(isinstance(c, str) and c.strip() for c in items):
            raise ProfileError(
                f"Profile '{name}': mẫu tiêu chí '{kind}' phải là danh sách 1..{MAX_TEMPLATE_CRITERIA} chuỗi không rỗng."
            )
    p["criteria_templates"] = tpl
    return p


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if k in ("severity", "verification", "criteria_templates") and isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = {**out[k], **copy.deepcopy(v)}
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_file(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ProfileError(f"{path.name}: không đọc được JSON ({e}).") from e
    if not isinstance(raw, dict):
        raise ProfileError(f"{path.name}: phải là một object JSON.")
    raw.setdefault("name", path.stem)
    parent = raw.pop("extends", None)
    if parent is not None:
        if parent not in BUILTIN:
            raise ProfileError(f"{path.name}: 'extends' phải là profile có sẵn ({', '.join(BUILTIN)}), nhận '{parent}'.")
        raw = _merge(builtin(parent), raw)
        raw["extends"] = parent
    raw["source"] = str(path)
    return validate(raw)


def load_all(dirs: list[Path] | None = None) -> tuple[dict[str, dict], list[str]]:
    """Profile có sẵn + profile JSON trong `dirs`. Trả (profiles, lỗi). File lỗi bị bỏ qua, không làm hỏng cả bộ."""
    profiles = {name: builtin(name) for name in BUILTIN}
    errors: list[str] = []
    for d in dirs or []:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.json")):
            try:
                p = load_file(f)
            except ProfileError as e:
                errors.append(str(e))
                continue
            if p["name"] in BUILTIN and p.get("extends") != p["name"]:
                errors.append(f"{f.name}: tên '{p['name']}' trùng profile có sẵn; muốn chỉnh thì đặt \"extends\": \"{p['name']}\".")
                continue
            profiles[p["name"]] = p
    return profiles, errors


def summary(p: dict) -> dict:
    return {
        "name": p["name"],
        "label": p["label"],
        "description": p["description"],
        "source": p.get("source", "builtin"),
        "diff": p["diff"],
        "max_exchanges_per_issue": p["max_exchanges_per_issue"],
        "severity": p["severity"],
        "verification": p["verification"],
        "criteria_templates": p["criteria_templates"],
    }


def domain_principles(p: dict, role: str) -> str:
    """Phần riêng của lĩnh vực (không nhắc tới tool MCP): dùng chung cho debate và chế độ một agent của bench."""
    focus = p["critic_focus"] if role == "critic" else p["author_focus"]
    sev = "; ".join(f"{k} = {p['severity'][k]}" for k in SEVERITY_KEYS)
    return (
        f"Lĩnh vực của phiên: {p['label']} (profile '{p['name']}').\n"
        + f"- Trọng tâm: {focus}\n"
        + f"- Thang mức độ: {sev}.\n"
        + f"- Dẫn chứng (evidence) ghi theo dạng: {p['evidence_hint']}."
    )


def principles(p: dict, role: str) -> str:
    """Nguyên tắc đầy đủ cho một vai: phần chung + phần lĩnh vực."""
    return CORE[role] + "\n\n" + domain_principles(p, role)
