# Hướng Dẫn Kết Nối External Connector (Google Calendar, Tasks & Gmail)

Tài liệu này hướng dẫn **Owner** tạo **Google Cloud OAuth Client ID** cá nhân (hoàn toàn miễn phí) và kết nối **External Connector** trực tiếp qua **Owner Console** mà **không lưu bí mật dạng văn bản rõ** trong tệp cấu hình.

## Phạm vi quyền & nguyên tắc bảo mật

- **Google Calendar** (`https://www.googleapis.com/auth/calendar`): đọc và tạo lịch hẹn **2 chiều** (`LOW` khi đọc, `MEDIUM` khi tạo).
- **Google Tasks** (`https://www.googleapis.com/auth/tasks`): đọc và tạo đầu việc **2 chiều** (`LOW` khi đọc, `MEDIUM` khi tạo).
- **Gmail** (`https://www.googleapis.com/auth/gmail.readonly`): **chỉ đọc tuyệt đối** và luôn chịu **Taint Lock** (tự động lọc prompt injection, ẩn mã OTP, không cho phép gửi/sửa/xóa thư).
- **Mã hóa tại chỗ & cô lập theo User**: Client Secret, `access_token` và `refresh_token` được mã hóa bằng PyNaCl `SecretBox` (khóa lưu riêng tại `data/keys/connector_vault.key`, phân quyền `0600`) trước khi ghi vào SQLite và **không bao giờ** trả về qua REST API.
- **Kiểm toán bất biến**: Mọi thao tác lưu cấu hình, kết nối và ngắt kết nối đều ghi nhận **Receipt** Ed25519 (`owner.admin.v1`).

---

## Bước 1 — Tạo dự án Google Cloud cá nhân & bật 3 API (Miễn phí)

1. Truy cập [Google Cloud Console](https://console.cloud.google.com/) bằng tài khoản Google cá nhân của **Owner**.
2. Tạo một dự án mới (ví dụ: `aegis-personal-assistant`) — không cần bật thanh toán (Billing).
3. Vào **APIs & Services → Library**, lần lượt tìm và bấm **Enable** cho cả 3 API:
   - **Google Calendar API**
   - **Google Tasks API**
   - **Gmail API**

---

## Bước 2 — Cấu hình OAuth Consent Screen (Chế độ Testing miễn phí)

1. Vào **APIs & Services → OAuth consent screen** (hoặc **Google Auth Platform → Branding / Audience**).
2. Chọn loại người dùng **External** và giữ trạng thái **Testing** (không cần gửi Google xác minh trả phí cho nhu cầu cá nhân).
3. Điền tên ứng dụng (ví dụ: `Aegis Home Assistant`) và email hỗ trợ của bạn.
4. Trong mục **Scopes** (nếu được hỏi), thêm đúng 3 phạm vi tối thiểu:
   - `https://www.googleapis.com/auth/calendar`
   - `https://www.googleapis.com/auth/tasks`
   - `https://www.googleapis.com/auth/gmail.readonly`
   *(Tùy chọn thêm `https://www.googleapis.com/auth/userinfo.email` để hiển thị địa chỉ email đang kết nối.)*
5. Trong mục **Test users**, bấm **Add Users** và thêm đúng địa chỉ Gmail của **Owner**.

---

## Bước 3 — Tạo OAuth Client ID với Loopback Redirect URI

1. Vào **APIs & Services → Credentials → Create Credentials → OAuth client ID**.
2. Chọn loại ứng dụng phù hợp:
   - **Web application** (khuyến nghị khi dùng loopback cố định với **Assistant Core**): cần dán chính xác địa chỉ loopback sau vào mục **Authorized redirect URIs** (mặc định cổng `8001` theo `.env`):
     ```text
     http://127.0.0.1:8001/api/v1/owner/connectors/google/oauth/callback
     ```
     *(Nếu bạn chạy **Assistant Core** trên cổng khác, ví dụ `8000`, hãy thay `8001` bằng cổng tương ứng hoặc sao chép trực tiếp từ hộp Redirect URI trong **Owner Console**.)*
   - **Desktop app**: Google tự động cho phép mọi địa chỉ loopback `http://127.0.0.1:<port>/...` nên Google Cloud Console không cần ô nhập **Authorized redirect URIs** thủ công.
3. Bấm **Create** và sao chép tạm **Client ID** cùng **Client Secret** (không cần lưu ra tệp `.json` trên ổ đĩa).

---

## Bước 4 — Nhập cấu hình & kết nối trên Owner Console

1. Mở **Owner Console** tại `http://127.0.0.1:8001/ui/` và đăng nhập bằng khóa **Owner**.
2. Chọn tab **Kết nối ngoài (Google)** trên thanh điều hướng bên trái.
3. Trong khối **Cấu hình OAuth Client**:
   - Dán **Client ID** và **Client Secret** vừa tạo.
   - Giữ trống ô **Redirect URI** (hoặc nhập đúng URI loopback ở Bước 3).
   - Bấm **Lưu cấu hình OAuth** — **Assistant Core** sẽ mã hóa ngay bằng PyNaCl `SecretBox` và xóa trắng ô mật khẩu.
4. Bấm **Kết nối Google (OAuth)**:
   - Trình duyệt mở trang ủy quyền Google với PKCE (`S256`) và mã chống CSRF dùng một lần (`state`).
   - Chọn tài khoản Google của **Owner** và chấp thuận 3 quyền (Calendar, Tasks, Gmail chỉ đọc).
   - Sau khi xác thực thành công, trang phản hồi an toàn sẽ tự quay lại **Owner Console** (`#connectors`) với huy hiệu **Đã kết nối**.
5. Bấm **Kiểm tra kết nối** để xác minh trực tiếp tình trạng của **Google Calendar**, **Google Tasks** và **Gmail (Chỉ đọc)**.

---

## Lưu ý vận hành & khắc phục sự cố

- **Làm mới token & trạng thái `Cần kết nối lại` (`needs_reconnect`)**: Với dự án Google Cloud ở chế độ **Testing**, Google có thể thu hồi `refresh_token` sau 7 ngày. Khi đó **Owner Console** hiển thị trạng thái **Cần kết nối lại** và bạn chỉ cần bấm lại **Kết nối Google (OAuth)** một chạm (không cần nhập lại Client ID/Secret).
- **Ngắt kết nối sạch sẽ**: Bấm **Ngắt kết nối** trên **Owner Console** để xóa toàn bộ token mã hóa của **Owner** khỏi SQLite và ghi sổ **Receipt**.
- **Morning Digest & Assistant**: Sau khi kết nối, **Morning Digest** tự động bổ sung lịch hẹn **Google Calendar**, đầu việc **Google Tasks** và tóm tắt **Gmail** chưa đọc vào bản văn riêng tư của **User** (luôn tôn trọng khóa riêng tư `allow_personal_spoken_digest` khi đọc trên **Voice Station**).
