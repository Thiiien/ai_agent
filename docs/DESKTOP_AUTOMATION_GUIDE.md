# Hướng Dẫn Cài Đặt & Vận Hành Điều Khiển Máy Tính (**Desktop Node** & `agent-desktop`)

Tài liệu này hướng dẫn **Owner** cài đặt binary gốc `agent-desktop v1.4.1` (đã xác thực SHA-256, **không cần Node.js**), ghép nối một hoặc nhiều máy tính cá nhân (**Desktop Node** chạy Windows, macOS hoặc Linux) về **Home Node** qua kênh WebSocket đi ra an toàn, kiểm tra sức khỏe driver trợ năng OS, cấu hình `app allowlist` và vận hành an toàn với **Approval Request**, **Taint Lock**, **Thu hồi (Revoke)** và **Kill Switch**.

## Mô hình bảo mật & ranh giới quyền

- **Tắt mặc định (`enabled = false`)**: **Assistant Core** không bao giờ thực thi công cụ điều khiển máy tính cho tới khi **Owner** chủ động bật trong **Owner Console**.
- **Chỉ dành riêng cho Owner**: Tuyệt đối không khả dụng cho **User** thường, không gian chung **Shared Room** (**Voice Station**), phiên giả lập `X-Act-As-User`, hay các **Scheduled Routine** chạy nền.
- **Kết nối WebSocket đi ra (outbound-only) theo từng PC**: Mỗi **Desktop Node** dùng một mã thông báo Bearer riêng (cấp sau khi đổi mã ghép nối dùng 1 lần có hạn dùng, **Assistant Core** chỉ lưu bản băm `token_hash`), chủ động mở kết nối tới `/api/v1/desktop-node/ws` bằng header `Authorization: Bearer <node_token>`. PC cá nhân không phải mở cổng mạng lắng nghe.
- **11 công cụ tuyển chọn (không mở 60 lệnh thô)**:
  - **4 công cụ quan sát (`LOW` Risk Tier + Taint Lock hai chiều)**: `desktop_status`, `desktop_list_apps`, `desktop_list_windows`, `desktop_snapshot`. Dữ liệu màn hình luôn được lọc sạch (che OTP, khóa bí mật, prompt injection), gắn cờ dữ liệu không tin cậy và kích hoạt **Taint Lock** hai chiều để chặn tự động gửi dữ liệu ra **Web Source** hoặc thực hiện hành động không an toàn.
  - **7 công cụ thao tác (`HIGH` Risk Tier — luôn cần Approval Request)**: `desktop_launch`, `desktop_focus_window`, `desktop_click`, `desktop_type`, `desktop_set_value`, `desktop_press`, `desktop_scroll`. Mọi thao tác luôn đi qua **Approval Request** chờ **Owner** chấp thuận tường minh, chịu kiểm tra Secret Guard và ghi sổ cái **Receipt** Ed25519 bất biến.
- **Chính sách `app allowlist` tùy chọn (Toàn quyền dưới phê duyệt `HIGH` hoặc Giới hạn theo danh sách)**:
  - **Để trống (`[]` — Toàn quyền điều khiển mọi ứng dụng trên PC)**: **Owner** không cần liệt kê trước từng ứng dụng; **Assistant** có thể quan sát và đề xuất thao tác trên mọi ứng dụng desktop, nhưng mọi thao tác vẫn bắt buộc qua **Approval Request** mức `HIGH` của **Owner**, cùng **Taint Lock** hai chiều, Secret Guard, từ chối xung đột `@snap`/ứng dụng và **Kill Switch**.
  - **Nhập danh sách app cụ thể (tùy chọn)**: Khi **Owner** điền `app allowlist` (vd: `Notepad`, `Calculator`, `Code`), cả **Assistant Core** lẫn **Desktop Node** áp dụng nguyên tắc đóng khi lỗi (`fail-closed`) cùng ràng buộc `@snap`-to-app và từ chối tức thì mọi ứng dụng ngoài danh sách.
- **Thu hồi từng PC (Revoke) & Ngắt khẩn cấp (Kill Switch)**: **Owner** có thể bấm **Kill Switch** trên một PC cụ thể hoặc toàn hệ thống, hoặc bấm **Thu hồi** để vô hiệu hóa vĩnh viễn mã thông báo của một **Desktop Node**, gửi khung `kill_switch` từ xa, đóng phiên WebSocket, hủy mọi **Approval Request** desktop đang chờ duyệt và ghi **Receipt** `owner.admin.v1` không chứa bí mật.

---

## Bước 1 — Cài đặt binary gốc `agent-desktop v1.4.1` (không cần Node.js) & quyền trợ năng OS

Trên PC cá nhân muốn điều khiển, **không cần cài Node.js hay npm**. Trình cài đặt đi kèm tự động tải đúng gói nhị phân gốc `agent-desktop v1.4.1` theo hệ điều hành/kiến trúc CPU, đối chiếu hàm băm **SHA-256** với tệp `checksums.txt` của bản phát hành chính thức và giải nén an toàn vào `data/bin/`:

```bash
python -m desktop_node.installer
```

*(Trong kho mã nguồn, có thể dùng bí danh `python scripts/install_agent_desktop.py`, hoặc bỏ qua bước chạy rời này và truyền trực tiếp cờ `--install-binary` ở Bước 2 để **Desktop Node** tự tải & xác thực SHA-256 khi chưa có binary.)*

### Windows (UI Automation)
- Sử dụng **Windows UI Automation** tích hợp sẵn trong hệ điều hành.
- **Không cần** chạy quyền Administrator cho các ứng dụng người dùng thông thường (`Notepad`, `Calculator`, `Code`...).
- Binary được lưu tại `data\bin\agent-desktop.exe` và tự động được **Desktop Node** phát hiện.

### macOS (Accessibility)
- Mở **System Settings → Privacy & Security → Accessibility**.
- Cấp quyền **Accessibility** cho ứng dụng Terminal (hoặc trình khởi chạy `desktop_node`) để `agent-desktop` có thể đọc cây giao diện và thực hiện thao tác UI.

### Linux (AT-SPI)
- Cài đặt dịch vụ trợ năng **AT-SPI** nếu chưa có (ví dụ trên Ubuntu/Debian: `sudo apt install at-spi2-core`).
- Chạy `desktop_node` trong cùng phiên desktop X11/Wayland (có biến môi trường `DISPLAY` / `WAYLAND_DISPLAY` và D-Bus session hợp lệ).

---

## Bước 2 — Tạo mã ghép nối 1 lần trong Owner Console & kết nối PC về Home Node

Quy trình này hoạt động giống hệt nhau dù **Desktop Node** chạy trên cùng máy phát triển (`http://127.0.0.1:8001`) hay trên một PC từ xa kết nối tới **Home Node** qua mạng LAN / VPN:

1. Mở **Owner Console** tại `http://<home-node>:8001/ui/` (hoặc `http://127.0.0.1:8001/ui/`) và đăng nhập bằng khóa **Owner**.
2. Chọn tab **Điều khiển máy tính (Desktop)**.
3. Trong thẻ **Ghép nối PC mới (Desktop Node)**, nhập tên gợi nhớ tùy chọn (ví dụ `My PC`) và bấm **Tạo mã ghép nối PC**.
4. Sao chép lệnh một dòng hiển thị trên màn hình và chạy trên PC cần điều khiển:

```bash
python -m desktop_node --server http://<home-node>:8001 --pair-code <CODE> --name "My PC" --install-binary
```

- Lần chạy đầu tiên, **Desktop Node** đổi mã ghép nối dùng 1 lần lấy `node_id` và mã thông báo riêng cho PC đó, lưu mã hóa cục bộ (chỉ đọc bởi tài khoản hiện tại) và tự động kết nối WebSocket tới **Assistant Core**.
- Những lần khởi động sau trên cùng PC đó, chỉ cần chạy lại `python -m desktop_node` (không cần `--pair-code`).

---

## Bước 3 — Kiểm tra driver, cấu hình `app allowlist` & vận hành an toàn

1. **Kiểm tra sức khỏe driver trước khi bật**:
   - Khi công tắc vẫn đang ở trạng thái **Tắt mặc định**, quan sát bảng **Danh sách PC đã ghép nối (Desktop Nodes)** thấy PC hiện **Online**, sau đó bấm **Kiểm tra** trên dòng của PC đó (hoặc bấm **Kiểm tra agent-desktop** ở trên cùng).
   - **Assistant Core** gửi yêu cầu kiểm tra không gây thay đổi (`probe_status`) tới **Desktop Node** để xác nhận binary `agent-desktop` sẵn sàng và driver trợ năng OS phản hồi khỏe mạnh (`driver_healthy = true`).
2. **Thiết lập phạm vi ứng dụng (`app allowlist` tùy chọn) & bật tính năng**:
   - Trong ô **Danh sách ứng dụng được phép (`app allowlist`)**:
     - **Để trống = Toàn quyền điều khiển mọi ứng dụng trên PC** (mọi thao tác tương tác vẫn bắt buộc tạm dừng chờ **Approval Request** mức `HIGH` của **Owner**).
     - **Nhập danh sách app (tùy chọn)** nếu muốn giới hạn **Assistant** chỉ được tương tác với một số ứng dụng cụ thể (mỗi dòng hoặc ngăn cách dấu phẩy), ví dụ:
       ```text
       Notepad
       Calculator
       Code
       ```
       *(Khi bật danh sách giới hạn, tránh đưa trình duyệt đăng nhập ngân hàng, trình quản lý mật khẩu hoặc terminal quản trị vào `app allowlist`.)*
   - Đánh dấu bật điều khiển máy tính và bấm **Lưu cấu hình** (ghi nhận **Receipt** Ed25519 `update_desktop_automation_config`).
3. **Vận hành an toàn với Approval Request, Taint Lock, Thu hồi (Revoke) & Kill Switch**:
   - **Approval Request (`HIGH` Risk Tier)**: Dù ở chế độ toàn quyền (allowlist trống) hay giới hạn theo `app allowlist`, công cụ quan sát (`LOW`) luôn chạy dưới **Taint Lock**, còn mọi bước `desktop_launch`, `desktop_click`, `desktop_type`, `desktop_press`... luôn tạm dừng chờ **Owner** phê duyệt tường minh. Khi có nhiều **Desktop Node** cùng online, chỉ định rõ PC đích (`node_id`).
   - **Thu hồi từng PC (Revoke)**: Nếu ngừng dùng hoặc thất lạc một PC, bấm **Thu hồi** ngay trên dòng của PC đó trong **Owner Console** (`DELETE /api/v1/owner/desktop/nodes/{node_id}`). **Assistant Core** lập tức đánh dấu `revoked`, gửi lệnh ngắt khẩn cấp, đóng WebSocket, hủy **Approval Request** desktop đang chờ và từ chối mọi nỗ lực kết nối lại bằng token cũ.
   - **Ngắt khẩn cấp (Kill Switch)**: Bấm **Kill Switch** trên từng PC để cắt riêng phiên của PC đó, hoặc bấm nút đỏ **Ngắt khẩn cấp (Kill Switch)** ở đầu trang (`POST /api/v1/owner/desktop/kill-switch`) để tắt ngay toàn bộ điều khiển máy tính (`enabled = false`), ngắt mọi **Desktop Node**, hủy toàn bộ **Approval Request** desktop đang chờ duyệt và ghi **Receipt** Ed25519 `owner.admin.v1`.
