# 03: Tự thích ứng khi Mô hình không hỗ trợ Gọi công cụ & Hiển thị Cảnh báo trên Owner Console

**What to build:** Khi **Owner** chuyển sang thử nghiệm một gói mô hình ngôn ngữ tùy chỉnh chỉ hỗ trợ sinh văn bản/suy luận mà chưa hỗ trợ lược đồ gọi hàm (`does not support tools`), **Assistant** không bao giờ dừng đột ngột với lỗi máy chủ `500` trên các lượt chat của **User**. Thay vào đó, hệ thống tự động nhận diện giới hạn này, chuyển mượt lượt hội thoại (cả đồng bộ lẫn truyền phát trực tiếp SSE) sang chế độ tổng hợp đơn bước không đính kèm lược đồ công cụ — vẫn tự động tiền truy xuất **Knowledge Base** trong phạm vi **Access Policy** của **User** (và **Web Source** khi thỏa mãn **Taint Lock**) cho các câu hỏi tra cứu — đồng thời hiển thị cảnh báo rõ ràng trên **Owner Console** rằng mô hình hiện hành không hỗ trợ gọi công cụ cho tới khi **Owner** đổi sang mô hình khác.

**Blocked by:** 02: Hợp nhất chọn Mô hình Hội thoại & Mốc Kiến thức trên Owner Console kèm Cô lập Bộ đệm Câu trả lời

**Status:** resolved

- [x] Khi máy chủ suy luận trả lỗi từ chối yêu cầu do mô hình đang chọn không hỗ trợ trường công cụ (`HTTP 400` kèm thông điệp không hỗ trợ công cụ/gọi hàm), cả điểm cuối hội thoại đồng bộ và truyền phát SSE đều tự động chuyển sang chế độ thực thi không đính kèm lược đồ công cụ và trả về phản hồi hoàn chỉnh (`HTTP 200`) thay vì lỗi máy chủ `500`.
- [x] Trong chế độ tự thích ứng không có lược đồ công cụ, các câu hỏi tra cứu tri thức của **User** vẫn lấy được nội dung từ **Knowledge Base** kèm trích dẫn chuẩn trong đúng phạm vi **Access Policy** và tuân thủ nghiêm ngặt **Taint Lock**.
- [x] Với các câu chào hỏi hoặc yêu cầu hội thoại thông thường khi mô hình không hỗ trợ công cụ, **Assistant** phản hồi tự nhiên bằng đúng ngôn ngữ của **User** mà không làm gián đoạn **Session**.
- [x] Ngay khi phát hiện mô hình hiện hành từ chối lược đồ công cụ, trạng thái quản trị mô hình báo cờ `tool_calling_supported = false` và **Owner Console** hiển thị nhãn cảnh báo trực quan cho **Owner**.
- [x] Khi **Owner** chọn chuyển sang một mô hình hội thoại khác trên **Owner Console**, cờ cảnh báo hỗ trợ công cụ tự động được đặt lại về trạng thái sẵn sàng ban đầu.
- [x] Toàn bộ hành vi tự thích ứng và hiển thị/đặt lại cảnh báo trên **Owner Console** được kiểm thử tự động qua biên ứng dụng HTTP nội tiến trình với máy chủ suy luận giả lập từ chối trường công cụ.

## Comments

- Đã hoàn tất triển khai và kiểm thử TDD tại `app/core/llm_client.py`, `app/api/routes_chat.py`, `app/api/routes_owner.py`, `app/rag/retriever.py`, `ui/index.html`, cùng `tests/test_tool_calling_fallback.py` trên nhánh tích hợp `feat/seamless-model-upgrade` (commits `439b6b6`, `183a0e3`, và `9bffe24`).
