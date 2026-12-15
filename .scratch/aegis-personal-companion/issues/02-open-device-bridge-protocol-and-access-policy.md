# 02: Giao thức Cổng Mở Open Device Bridge Protocol & Phân quyền Connected Device trên Assistant Core

**What to build:** Trang bị trên **Assistant Core** và **Owner Console** một cổng giao tiếp mở tổng quát dành cho các **Device Bridge** bên ngoài (hoàn toàn không chứa bất kỳ mã hay phụ thuộc đặc thù nào của Home Assistant): cho phép **Owner** đăng ký và quản lý các **Device Bridge** độc lập (lưu bền vững địa chỉ cầu nối, khóa cầu nối được che kín và mã bí mật Webhook sự kiện), tiếp nhận danh mục **Connected Device** chuẩn hóa kèm mô tả trạng thái, lược đồ điều khiển động (công tắc bật/tắt, thanh trượt giá trị, chỉ đọc cảm biến, nút kích hoạt hành động) và mức **Risk Tier** (`LOW`, `MEDIUM`, `HIGH`), đồng thời cấu hình **Access Policy** cho từng **User** đối với từng cầu nối hoặc nhóm **Connected Device**. Khi bất kỳ **User** nào tra cứu hoặc ra lệnh điều khiển **Connected Device**, **Assistant Core** lọc tất định theo **Access Policy** trước khi đưa vào **Assistant**: thực thi tức thì các lệnh mức `LOW`, tạm dừng và phát sinh **Approval Request** mức `HIGH` cho các thiết bị nhạy cảm/an ninh, tiếp nhận sự kiện cảnh báo chiều ngược qua cổng Webhook có xác thực, chặn đứng mọi thao tác vượt quyền của **User** khác và ký đầy đủ vào sổ cái **Receipt**.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] **Assistant Core** hoàn toàn không chứa mã phụ thuộc cứng vào Home Assistant; **Owner** có thể đăng ký, kiểm tra kết nối, đồng bộ danh mục **Connected Device** và quản lý bất kỳ **Device Bridge** chuẩn nào từ **Owner Console** mà không bao giờ lộ nguyên văn khóa bí mật khi truy vấn lại.
- [x] **Owner** thiết lập và cập nhật **Access Policy** cho từng **User** đối với từng **Device Bridge** hoặc danh sách/nhóm **Connected Device** trên **Owner Console**, đồng thời có thể xem hoặc nâng mức **Risk Tier** của thiết bị nhạy cảm.
- [x] Khi **User** đọc trạng thái cảm biến hoặc ra lệnh điều khiển các **Connected Device** mức `LOW` nằm trong phạm vi **Access Policy** được cấp, **Assistant Core** chuyển lệnh tới **Device Bridge** tương ứng thực thi ngay lập tức, cập nhật trạng thái và phản hồi tự nhiên bằng đúng ngôn ngữ của **User**.
- [x] Khi một **User** cố đọc trạng thái hoặc điều khiển một **Connected Device** ngoài phạm vi **Access Policy** của mình, hệ thống chặn tất định trước khi chạm tới **Device Bridge** và ký một **Receipt** với kết quả từ chối (`denied`).
- [x] Khi **User** được cấp quyền yêu cầu điều khiển **Connected Device** mang **Risk Tier** mức `HIGH`, hệ thống tạm dừng phiên ở trạng thái chờ **Approval Request** và chỉ chuyển lệnh tới **Device Bridge** sau khi yêu cầu phê duyệt được chấp thuận hợp lệ.
- [x] Điểm cuối nhận sự kiện cảnh báo chiều ngược (`Webhook`) từ **Device Bridge** kiểm tra mã bí mật hợp lệ, ghi **Receipt** kiểm toán và phân phối sự kiện cảnh báo tới đúng tập người nhận có quyền xem **Connected Device** đó theo **Access Policy** (từ chối mọi yêu cầu sai mã bí mật).
- [x] Toàn bộ luồng đăng ký cầu nối, lọc quyền, thực thi, phê duyệt, từ chối và nhận Webhook cảnh báo được kiểm thử tự động qua biên ứng dụng HTTP nội tiến trình với một **Device Bridge** giả lập.

## Comments

- Đã hoàn tất triển khai và kiểm thử TDD tại `app/bridges/`, `app/api/routes_bridges.py`, `app/security/risk_gate.py`, `ui/`, cùng `tests/test_device_bridges.py` trên nhánh tích hợp `feat/aegis-personal-companion` (commits `d520847`, `00400f3`, và `3d8f047`).
