# FastAPI-Mounted Owner Console, Dynamic Hashed User Tokens, and Audited Impersonation

Khi mở rộng `ai_agent` từ dịch vụ thuần API sang có **Owner Console** (`ui/`) để **Owner** đăng nhập, giám sát mô hình/dữ liệu và kiểm thử hội thoại đa người dùng, chúng tôi quyết định: (1) phục vụ giao diện thuần HTML5/CSS/ES Modules không bước build trực tiếp từ FastAPI tại `/ui`; (2) bổ sung bảng `users` lưu mã băm `SHA-256` của Bearer Token (tương thích ngược với `API_TOKENS` trong `.env`), cho phép thiết lập khóa **Owner** lần đầu từ loopback `127.0.0.1` và tự động bật bắt buộc xác thực token trên toàn bộ `/api/v1/*` ngay khi có khóa; và (3) cho phép riêng **Owner** kiểm thử hội thoại dưới quyền bất kỳ **User** nào qua header `X-Act-As-User` với dấu vết `"impersonated_by": "owner"` được ký cứng trong sổ cái **Receipt** `Ed25519`.

## Considered Options

- **Tách project SPA riêng (React/Vite) chạy khác cổng**: Bị loại bỏ vì kéo theo `node_modules`, quy trình build kép, cấu hình CORS và tiêu tốn thêm RAM bên cạnh Ollama trên máy thuần CPU.
- **Lưu Bearer Token của User dạng rõ trong SQLite để Owner lấy ra gọi thử khung Chat**: Bị loại bỏ vì làm lộ toàn bộ khóa xác thực nếu tệp `ai_agent.db` bị sao chép và không phân biệt được hành động thật của **User** với lượt test của **Owner** trên sổ kiểm toán.
- **Mở ô chạy truy vấn SQL thô tùy ý trong Database Inspector**: Bị loại bỏ vì lệnh `UPDATE`/`DELETE` trực tiếp trên SQLite sẽ làm vỡ đồng bộ với chỉ mục FTS5, kho vector ChromaDB và chuỗi biên nhận **Receipt**.

## Consequences

- Khi cả `API_TOKENS` lẫn bảng `users` đều trống (môi trường test tự động hoặc chạy headless mặc định trên loopback), hành vi ánh xạ mặc định về `owner` của [ADR 0001](0001-pre-llm-access-control-and-user-seam.md) vẫn giữ nguyên 100%; ngay khi **Owner** tạo khóa trên `/ui`, toàn bộ API chuyển sang chế độ bắt buộc xác thực Bearer Token (có script CLI cục bộ `python -m app.security.reset_owner_key` để khôi phục khi quên khóa).
- Khi **Owner** gửi `X-Act-As-User: <user_id>`, ngữ cảnh thực thi hạ xuống `is_owner = False` để mô phỏng chính xác **Access Policy**, **Sandbox** và giới hạn công cụ của **User** đó, đồng thời gắn `"impersonated_by": "owner"` vào mỗi **Receipt** phát sinh.
