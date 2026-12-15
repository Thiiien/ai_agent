# 02: Hợp nhất chọn Mô hình Hội thoại & Mốc Kiến thức trên Owner Console kèm Cô lập Bộ đệm Câu trả lời

**What to build:** **Owner** có thể chọn mô hình hội thoại mới và cập nhật luôn mốc thời gian kiến thức huấn luyện đi kèm ngay trong cùng một thao tác trên **Owner Console** mà không cần chỉnh sửa cấu hình khởi động trên máy chủ hay khởi động lại dịch vụ. Cặp thông tin mô hình hội thoại và mốc kiến thức được lưu bền vững trong bảng thiết lập vận hành của cơ sở dữ liệu (trở thành nguồn cấu hình duy nhất, dọn bỏ biến mốc kiến thức trùng lặp khỏi cấu hình khởi động), được ghi nhận vào sổ cái **Receipt** quản trị, tự động khôi phục khi dịch vụ khởi động lại, đồng thời xóa sạch và cô lập bộ đệm câu trả lời nhanh theo cặp định danh `(mô hình hội thoại, mốc kiến thức)` để mọi phản hồi của **Assistant** (chế độ nhanh, chế độ lập kế hoạch, tra cứu **Web Source** và hậu phê duyệt **Approval Request**) áp dụng ngay mô hình và mốc kiến thức mới.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Biểu mẫu chọn mô hình hội thoại trên **Owner Console** có ô nhập mốc thời gian kiến thức huấn luyện đi kèm (tự hiển thị giá trị đang hiệu lực) và gửi đồng thời cả định danh mô hình lẫn mốc kiến thức trong một thao tác áp dụng.
- [x] Điểm cuối chọn mô hình của **Owner** lưu bền vững cả định danh mô hình hội thoại lẫn mốc kiến thức vào cơ sở dữ liệu quan hệ, cập nhật ngay trạng thái đang chạy, và ký một **Receipt** quản trị hợp lệ kiểm chứng được trên chuỗi kiểm toán.
- [x] Biến mốc kiến thức trùng lặp được loại bỏ khỏi mẫu cấu hình khởi động và cấu hình cục bộ, trong khi hệ thống mới khởi tạo lần đầu vẫn có giá trị mặc định an toàn (`ai-agent-llm` và `10/2023`) trước khi **Owner** thay đổi trên **Owner Console**.
- [x] Khi khởi tạo lại ứng dụng trên cùng cơ sở dữ liệu, hệ thống tự động khôi phục chính xác cả mô hình hội thoại lẫn mốc kiến thức mà **Owner** đã lưu lần cuối.
- [x] Bộ đệm câu trả lời nhanh phân tách khóa tường minh theo cặp `(định danh mô hình, mốc kiến thức)` và được xóa sạch ngay khi **Owner** đổi mô hình hoặc mốc kiến thức, đảm bảo hỏi lại câu hỏi đối chiếu **Knowledge Document** phản thực tế lập tức phản ánh mô hình và mốc kiến thức mới ở cả chế độ nhanh, chế độ lập kế hoạch và hậu phê duyệt **Approval Request**.
- [x] Toàn bộ luồng đổi nóng, lưu bền vững, kiểm chứng **Receipt** và làm mới bộ đệm câu trả lời được kiểm thử tự động qua biên ứng dụng HTTP nội tiến trình.

## Comments

- Đã hoàn tất triển khai và kiểm thử TDD tại `app/core/llm_client.py`, `app/api/routes_owner.py`, `app/rag/retriever.py`, `ui/index.html`, `.env.example`, cùng `tests/test_owner_console.py`, `tests/test_llm_client.py`, `tests/test_rag_retriever.py` trên nhánh tích hợp `feat/seamless-model-upgrade` (commits `85db9d2`, `7a74a98`, và `9bffe24`).
