# Deterministic Pre-LLM Access Control and User Identity Seam

Mặc dù `ai_agent` khởi đầu là trợ lý cục bộ phục vụ một **Owner** duy nhất trên `127.0.0.1`, hệ thống cần mở rộng về sau để nhiều **User** cùng truy vấn chung hệ thống nhưng chỉ đọc và tìm thấy đúng các **Knowledge Document** được cấp quyền. Chúng tôi quyết định đặt sẵn đường nối danh tính `user_id` (mặc định `"owner"` từ tầng xác thực, không bao giờ nhận từ JSON payload), cô lập `data/workspace_sandbox/{user_id}/`, gắn metadata `Access Policy` (`owner_id` + `visibility`: `private` | `restricted` kèm `allowed_users` | `public`) lên mọi tài liệu, và lọc quyền tất định ở tầng Python/SQLite/ChromaDB *trước khi* bất kỳ nội dung nào đi vào ngữ cảnh của LLM.

## Considered Options

- **Giao việc kiểm quyền cho System Prompt của LLM ("để model biết user nào có quyền")**: Bị loại bỏ vì model local cỡ nhỏ rất dễ bị vượt qua bởi prompt injection; tài liệu không thuộc quyền của **User** phải hoàn toàn vô hình đối với LLM trong lượt gọi đó.
- **Thuần Single-Owner không có `user_id` ở giai đoạn đầu**: Bị loại bỏ vì khi mở rộng đa người dùng sẽ phải sửa schema toàn bộ bảng SQLite (`sessions`, `memories`, `tasks`, `approvals`), tách lại thư mục sandbox và nạp lại toàn bộ kho vector do thiếu metadata quyền.
- **Xây dựng hệ thống tài khoản JWT và RBAC đa tầng (Org/Role/Permission) ngay từ MVP**: Bị loại bỏ vì vi phạm nguyên tắc tối giản (*Ponytail*) khi hệ thống chưa mở ra ngoài localhost.

## Consequences

- Ở chế độ cá nhân mặc định trên loopback `127.0.0.1` khi chưa khởi tạo khóa nào trong `API_TOKENS` hoặc bảng `users`, không cần màn hình đăng nhập và mọi bản ghi / chunk tài liệu đều mang `user_id = "owner"`, `visibility = "private"`; ngay khi **Owner** thiết lập khóa truy cập qua **Owner Console** (xem mở rộng tại [ADR 0003](0003-owner-console-dynamic-auth-and-impersonation.md)), toàn bộ `/api/v1/*` chuyển sang bắt buộc xác thực Bearer Token.
- Các đặc quyền chạm trực tiếp vào máy chủ của **Owner** (nạp thư mục ổ cứng nằm trong `ALLOWED_INGEST_DIRS`, gọi công cụ Local MCP bên ngoài, phê duyệt hành động hệ thống mức `HIGH`) bị khóa cứng chỉ dành cho **Owner**, và mọi lần từ chối quyền đều sinh biên nhận kiểm toán **Receipt** (`outcome: "denied"`).
