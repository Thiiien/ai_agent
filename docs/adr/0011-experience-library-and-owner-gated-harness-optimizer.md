# Experience Library and Owner-Gated Harness Optimizer

Để **Assistant** học được từ lỗi gọi công cụ lặp lại mà không phình ngữ cảnh của mô hình cục bộ hay mở đường cho đầu độc prompt, chúng tôi tách riêng một **Experience Library** cấp hệ thống lưu trong SQLite (`experience_lessons` kèm chỉ mục FTS5 `experience_lessons_fts` và bản xuất dễ đọc `INDEX.md` trong thư mục dữ liệu) tách biệt hoàn toàn với **Memory** cá nhân theo từng **User**, **Knowledge Base** / **Learned Knowledge**, và sổ cái **Receipt**. Mọi bài học tự động thu nhận từ kết quả `error` hoặc `denied` không mang tính nhất thời đều đi qua bộ lọc Secret Guard, xóa PII và tước bỏ prompt-injection, chống trùng lặp theo `(domain, cue)`, bị chặn tuyệt đối khi lượt tương tác đang mang **Taint Lock**, và luôn khởi tạo ở trạng thái `pending` để chỉ **Owner** trực tiếp mới có quyền duyệt sang `active` kèm **Receipt** Ed25519 bất biến.

Khi phục vụ mỗi lượt hội thoại, **Assistant Core** chỉ truy xuất tối đa 5 bài học `active` phù hợp với nhóm công cụ đang bật và nội dung câu hỏi qua SQLite FTS5 trong ngân sách cứng không vượt quá 1.500 ký tự, giúp giữ trọn ngân sách ngữ cảnh trên phần cứng CPU-first và không phát sinh bất kỳ gói phụ thuộc PyPI nào. Tương tự, luồng tối ưu hóa kế tiếp chỉ được phép tạo **Harness Proposal** nhắm vào **Harness Surface** thuần Markdown (tuyệt đối không sửa mã Python hay rào chắn an toàn) và thẩm định ngoại tuyến theo mô hình `k=1` trước khi **Owner** trực tiếp phê duyệt hoặc hoàn tác.

## Considered Options

- **Lưu bài học vận hành chung vào bảng `memories` hoặc `knowledge_documents`**: Bị loại bỏ vì **Memory** và **Knowledge Base** gắn với phạm vi cá nhân và **Access Policy** của từng **User**, trộn lẫn bài học vận hành hệ thống vào đó sẽ làm rò rỉ chéo hoặc làm nhiễu kết quả tra cứu tài liệu có trích dẫn.
- **Tự động kích hoạt bài học (`active` ngay lập tức) từ lỗi công cụ hoặc cho phép sửa trực tiếp mã nguồn Python**: Bị loại bỏ vì tạo lỗ hổng đầu độc prompt bền vững (persistent prompt poisoning) từ đầu ra công cụ hoặc nội dung ngoài không tin cậy và có thể làm suy yếu các rào chắn tất định ngoài LLM.
- **Đánh giá **Harness Proposal** bằng nhiều lượt mẫu lớn (`k > 1`) hoặc gọi LLM đánh giá trên đám mây**: Bị loại bỏ vì vượt quá chi phí độ trễ của máy chủ cục bộ **Home Node** chạy 24/7 và trái với nguyên tắc ưu tiên cục bộ, không phụ thuộc dịch vụ trả phí bên ngoài.

## Consequences

- Mọi bài học tự thu nhận đều an toàn trước đầu độc ngữ cảnh: không bao giờ tự động vào system prompt khi chưa qua phê duyệt của **Owner**, và không bao giờ được ghi nhận trong các lượt đang bật **Taint Lock** từ **Web Source** hay dữ liệu bên ngoài không tin cậy.
- Hệ thống tự động bỏ qua lỗi mạng/timeout nhất thời khi thu nhận bài học và khử trùng lặp theo `(domain, cue)` để tránh rác dữ liệu.
- Ngân sách tiêm prompt luôn bị chặn cứng ở mức `<= 5` mục và `<= 1.500` ký tự, đảm bảo không làm suy giảm tốc độ hay chất lượng suy luận của các mô hình cục bộ cỡ nhỏ.
- Toàn bộ thao tác tạo, sửa, duyệt, từ chối và xóa trên **Experience Library** chỉ mở cho **Owner** trực tiếp (chặn truy cập ẩn danh, **User** thường và mạo danh `X-Act-As-User`) và được ký vào chuỗi **Receipt** Ed25519.
