# 01: Lọc sạch khối suy nghĩ `<think>...</think>` xuyên suốt Hội thoại, SSE, Kiểm định Tri thức, Lập kế hoạch & Tóm tắt Session

**What to build:** Khi **Owner** chuyển sang bất kỳ mô hình hội thoại thế hệ mới nào có sinh khối nháp suy nghĩ nội bộ `<think>...</think>` (kể cả trường hợp nhiều khối liên tiếp hoặc thẻ mở bị cắt cụt chưa kịp đóng), **User** luôn chỉ nhận được câu trả lời chính thức sạch sẽ trên cả luồng hội thoại đồng bộ lẫn luồng truyền phát thời gian thực SSE. Đồng thời, văn bản tiếng Anh hoặc các con số nháp trung gian bên trong `<think>...</think>` được loại bỏ hoàn toàn trước khi bộ kiểm định trích dẫn **Knowledge Document** đánh giá tính nhất quán ngôn ngữ và số liệu, trước khi bộ lập kế hoạch đa bước hoặc bộ tách truy vấn phụ của **Knowledge Base** bóc tách cấu trúc JSON, và trước khi hệ thống lưu bản tóm tắt cuốn chiếu cùng lịch sử lượt hội thoại của **Session**.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Phản hồi hội thoại đồng bộ của **Assistant** loại bỏ triệt để mọi khối `<think>...</think>` (không phân biệt hoa thường) và xử lý an toàn trường hợp thẻ `<think>` bị cắt cụt chưa đóng mà không để lộ mã thẻ hay văn bản nháp thô cho **User**.
- [x] Luồng hội thoại truyền phát trực tiếp SSE giữ lại toàn bộ các mảnh token nằm bên trong `<think>...</think>` không phát xuống sự kiện `token` của **User**, và phát trực tiếp phần câu trả lời chính thức ngay sau khi kết thúc khối suy nghĩ.
- [x] Khi mô hình suy nghĩ nháp bằng tiếng Anh hoặc nêu con số huấn luyện gốc bên trong `<think>...</think>` rồi mới viết câu trả lời tiếng Việt trích dẫn đúng **Knowledge Document**, bộ kiểm định trích dẫn không báo nhầm lỗi trộn ngôn ngữ hay sai số liệu và giữ nguyên câu trả lời hợp lệ cùng trích dẫn chuẩn.
- [x] Ở chế độ lập kế hoạch đa bước và chế độ tách truy vấn đa câu hỏi, các ký tự ngoặc nhọn hoặc nháp văn bản nằm trong `<think>...</think>` không làm hỏng việc trích xuất đối tượng/mảng JSON kế hoạch.
- [x] Lịch sử lượt hội thoại và bản tóm tắt ngữ cảnh cuốn chiếu được lưu bền vững vào **Session** hoàn toàn không chứa nội dung nháp `<think>...</think>`.
- [x] Toàn bộ hành vi trên được kiểm chứng tự động qua biên ứng dụng HTTP nội tiến trình với máy chủ suy luận giả lập trả về thẻ `<think>...</think>`.

## Comments

- Đã hoàn tất triển khai và kiểm thử TDD tại `app/core/reasoning.py` cùng `tests/test_reasoning_sanitization.py` trên nhánh tích hợp `feat/seamless-model-upgrade` (commits `d9d63d0`, `5235d8b`, và `9bffe24`).
