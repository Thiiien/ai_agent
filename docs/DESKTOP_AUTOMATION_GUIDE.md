# Hướng Dẫn Cài Đặt & Vận Hành Điều Khiển Máy Tính (`agent-desktop`)

Tài liệu này hướng dẫn **Owner** cài đặt `agent-desktop`, cấp quyền trợ năng hệ điều hành (OS Accessibility), kiểm tra kết nối, cấu hình danh sách ứng dụng được phép (`app allowlist`) và bật tính năng tự động hóa máy tính cục bộ một cách an toàn qua **Owner Console**.

## Mô hình bảo mật & ranh giới quyền

- **Tắt mặc định (`enabled = false`)**: **Assistant Core** không bao giờ tự khởi chạy tiến trình `agent-desktop` cho tới khi **Owner** chủ động bật trong **Owner Console**.
- **Chỉ dành riêng cho Owner**: Tuyệt đối không khả dụng cho **User** thường, không gian chung **Shared Room** (**Voice Station**), phiên giả lập `X-Act-As-User`, hay các **Scheduled Routine** chạy nền.
- **11 công cụ tuyển chọn (không mở 60 lệnh thô)**:
  - **4 công cụ quan sát (`LOW` Risk Tier + Taint Lock hai chiều)**: `desktop_status`, `desktop_list_apps`, `desktop_list_windows`, `desktop_snapshot`. Nội dung đọc từ màn hình luôn được làm sạch (che mã OTP, khóa bí mật, lọc prompt injection), bọc thẻ dữ liệu không tin cậy và kích hoạt **Taint Lock** để chặn tự động tuồn dữ liệu ra **Web Source**.
  - **7 công cụ thao tác (`HIGH` Risk Tier — luôn cần Approval Request)**: `desktop_launch`, `desktop_focus_window`, `desktop_click`, `desktop_type`, `desktop_set_value`, `desktop_press`, `desktop_scroll`. Mọi thao tác mở ứng dụng, nhấp chuột hoặc nhập văn bản đều phải nằm trong `app allowlist`, đi qua **Approval Request** chờ **Owner** chấp thuận tường minh và ghi sổ cái **Receipt** Ed25519 bất biến.
- **Ngắt khẩn cấp (Kill Switch)**: Một nút bấm trong **Owner Console** (hoặc `POST /api/v1/owner/desktop/kill-switch`) sẽ tắt ngay tính năng, chấm dứt lập tức tiến trình `agent-desktop` MCP đang chạy và ghi **Receipt** `owner.admin.v1`.

---

## Bước 1 — Cài đặt `agent-desktop` & quyền trợ năng theo hệ điều hành

Yêu cầu máy chủ **Home Node** / PC cục bộ đã cài **Node.js** (npm) và đang chạy phiên giao diện đồ họa (desktop session):

```bash
npm install -g agent-desktop
```

Kiểm tra nhanh từ dòng lệnh:

```bash
agent-desktop --version
```

### Windows (UI Automation)
- Sử dụng **Windows UI Automation** có sẵn trong hệ điều hành.
- **Không cần** chạy quyền Administrator cho các ứng dụng người dùng thông thường (`Notepad`, `Calculator`, `VS Code`...).
- Nếu `agent-desktop.cmd` nằm ngoài `PATH` mặc định của dịch vụ, sao chép đường dẫn đầy đủ (ví dụ `C:\Users\<user>\AppData\Roaming\npm\agent-desktop.cmd`) để điền vào ô đường dẫn tùy chỉnh trên **Owner Console**.

### macOS (Accessibility)
- Mở **System Settings → Privacy & Security → Accessibility**.
- Cấp quyền **Accessibility** cho ứng dụng Terminal (hoặc trình khởi chạy **Assistant Core**) để `agent-desktop` có thể đọc cây trợ năng và gửi thao tác UI.

### Linux (AT-SPI)
- Cài đặt dịch vụ trợ năng **AT-SPI** nếu chưa có (ví dụ trên Ubuntu/Debian: `sudo apt install at-spi2-core`).
- Đảm bảo **Assistant Core** chạy trong cùng phiên desktop X11/Wayland (có biến môi trường `DISPLAY` / `WAYLAND_DISPLAY` và D-Bus session hợp lệ).

---

## Bước 2 — Kiểm tra kết nối trước khi bật

1. Mở **Owner Console** tại `http://127.0.0.1:8001/ui/` và đăng nhập bằng khóa **Owner**.
2. Chọn tab **Điều khiển máy tính (Desktop)** trên thanh điều hướng bên trái.
3. Khi công tắc vẫn đang ở trạng thái **Tắt mặc định**, bấm nút **Kiểm tra agent-desktop**.
4. **Assistant Core** sẽ chạy kiểm tra không gây thay đổi (`POST /api/v1/owner/desktop/test`) để xác minh:
   - Tìm thấy tệp thực thi `agent-desktop` hợp lệ.
   - Driver trợ năng của hệ điều hành phản hồi khỏe mạnh (`driver_healthy = true`).
   - Tự đóng tiến trình thử ngay sau khi kiểm tra xong (không để tiến trình chạy ngầm khi đang tắt).

---

## Bước 3 — Cấu hình `app allowlist` chặt chẽ & bật tính năng

1. Trong ô **Danh sách ứng dụng được phép (`app allowlist`)**, chỉ liệt kê đúng những ứng dụng ít rủi ro mà bạn thực sự muốn **Assistant** tương tác (mỗi dòng hoặc ngăn cách dấu phẩy), ví dụ:
   ```text
   Notepad
   Calculator
   Code
   ```
   *(Tránh đưa trình duyệt đăng nhập ngân hàng, trình quản lý mật khẩu hoặc terminal quản trị vào `app allowlist`.)*
2. Đánh dấu bật **Bật điều khiển máy tính cục bộ (chỉ Owner)** và bấm **Lưu cấu hình**.
3. **Assistant Core** lưu bền vững cấu hình vào SQLite và ghi nhận **Receipt** Ed25519 (`update_desktop_automation_config`).

---

## Bước 4 — Vận hành an toàn với Approval Request & Kill Switch

- **Quy trình phê duyệt (`HIGH` Risk Tier)**: Khi **Owner** yêu cầu **Assistant** thao tác trên một ứng dụng trong `app allowlist` (ví dụ *"Mở Notepad và gõ ghi chú mua sắm"*), **Assistant** có thể đọc cây giao diện bằng công cụ quan sát (`LOW`), sau đó mọi bước `desktop_launch`, `desktop_click`, `desktop_type`, `desktop_press`... đều tạm dừng và sinh **Approval Request** hiển thị rõ tên công cụ và tham số để **Owner** phê duyệt hoặc từ chối.
- **Sử dụng Ngắt khẩn cấp (Kill Switch)**: Bất cứ lúc nào muốn dừng ngay lập tức, bấm nút đỏ **Ngắt khẩn cấp (Kill Switch)** trên tab **Điều khiển máy tính (Desktop)**. Hệ thống sẽ ngay lập tức:
  1. Đặt `enabled = false` trong SQLite (mọi lệnh gọi công cụ mới bị chặn tức thì).
  2. Dừng cưỡng bức tiến trình `agent-desktop` MCP đang chạy (kể cả khi đang kẹt).
  3. Ghi bằng chứng kiểm toán Ed25519 `owner.admin.v1` (`desktop_kill_switch`) vào sổ cái **Receipt**.
