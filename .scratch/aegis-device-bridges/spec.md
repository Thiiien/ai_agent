# Hệ Cầu Nối Thiết Bị Mở Rộng Độc Lập Cho Aegis (Home Assistant Bridge & Custom Device Bridge SDK)

Status: ready-for-agent

## Problem Statement

Sau khi trợ lý cá nhân `Aegis` (**Assistant Core** + ứng dụng di động **Companion Device**) đã trang bị sẵn cổng giao tiếp tổng quát **Device Bridge**, người dùng thực tế có hai nhóm thiết bị vật lý rất khác nhau cần kết nối dần theo thời gian mà không được làm ảnh hưởng hay buộc sửa lại nhân trợ lý cá nhân:

1. **Các thiết bị nhà thông minh đã nằm sẵn trong Home Assistant**: Người dùng có sẵn hệ thống Home Assistant quản lý đèn, điều hòa, cảm biến, rèm, khóa cửa... cần một gói cầu nối độc lập tự đồng bộ và biên dịch hai chiều sang chuẩn **Device Bridge** của `Aegis`.
2. **Các thiết bị phần cứng riêng, mạch tự chế hoặc thiết bị chuyên dụng chưa được tích hợp sẵn vào Home Assistant**: Nhiều thiết bị mới mua, mạch vi điều khiển tự phát triển (ESP32, cảm biến riêng, rơ-le mạng nội bộ, thiết bị bàn làm việc/văn phòng giao tiếp qua HTTP, WebSocket, MQTT hoặc cổng nối tiếp) chưa có mặt trong Home Assistant và cần tự viết thêm trình kết nối riêng theo từng đợt phát triển mà không muốn phải cấu hình vòng qua Home Assistant hay sửa mã nguồn của **Assistant Core** và ứng dụng điện thoại `Aegis`.

## Solution

Xây dựng một hệ sinh thái **các gói `Device Bridge` độc lập hoàn toàn với nhân `Aegis`**, giao tiếp với **Assistant Core** thuần túy qua hợp đồng **Open Device Bridge Protocol**:

1. **Bộ Khung Phát triển Cầu nối Thiết bị Tự chế (`Aegis Custom Device Bridge SDK`)**:
   - Cung cấp một thư viện khung nhẹ và mẫu khởi tạo chuẩn để nhà phát triển tự viết trình điều khiển cho bất kỳ thiết bị phần cứng mới nào chỉ bằng cách khai báo danh sách **Connected Device**, kiểu điều khiển động (công tắc, thanh trượt giá trị, chỉ đọc cảm biến, nút hành động), mức **Risk Tier** (`LOW`, `MEDIUM`, `HIGH`), hàm đọc trạng thái / thực thi lệnh và hàm bắn sự kiện cảnh báo Webhook về **Assistant Core**.
   - Ngay khi một cầu nối thiết bị tự phát triển đăng ký vào **Assistant Core**, **Owner Console** tự nhận diện để phân quyền **Access Policy** cho từng **User**, **Assistant** tự gọi được bằng ngôn ngữ tự nhiên/giọng nói và ứng dụng `Aegis` trên điện thoại tự dựng thẻ điều khiển động mà không cần sửa một dòng mã nào của nhân trợ lý hay ứng dụng di động.
2. **Gói Cầu nối Độc lập `Home Assistant Bridge`**:
   - Xây dựng gói cầu nối riêng dành cho Home Assistant dựa trên chính hợp đồng **Device Bridge** đó: tự kết nối tới API của Home Assistant, ánh xạ các miền thiết bị (`light`, `switch`, `fan`, `climate`, `cover`, `sensor`, `binary_sensor`, `scene` ở mức `LOW` và `lock`, `alarm_control_panel`, cổng/gara ở mức `HIGH`) thành các **Connected Device** chuẩn của `Aegis`, chuyển tiếp lệnh điều khiển hai chiều và chuyển tiếp sự kiện tự động hóa của Home Assistant về cổng Webhook cảnh báo của **Assistant Core**.

## User Stories

1. Là một nhà phát triển phần cứng cá nhân, tôi muốn có một bộ khung `Custom Device Bridge SDK` tách rời khỏi nhân **Assistant Core**, để mỗi khi tôi làm thêm một thiết bị mới chưa có trong Home Assistant, tôi chỉ cần viết một tệp định nghĩa thiết bị gọn nhẹ và chạy cầu nối là `Aegis` nhận diện và điều khiển được ngay.
2. Là một nhà phát triển, tôi muốn khi tự định nghĩa một **Connected Device** mới qua SDK (ví dụ cảm biến chất lượng không khí tự chế ở mức `LOW` hoặc chốt khóa tủ tài liệu tự chế ở mức `HIGH`), cầu nối tự động công bố đúng lược đồ điều khiển và mức **Risk Tier** sang **Assistant Core**, để ứng dụng `Aegis` trên điện thoại tự hiện thẻ điều khiển tương ứng và tự bật xác thực sinh trắc học **Approval Request** cho chốt khóa mức `HIGH`.
3. Là một **Owner** có dùng Home Assistant, tôi muốn chạy hoặc bật gói `Home Assistant Bridge` độc lập nối vào cổng **Device Bridge** của **Assistant Core**, để đồng bộ toàn bộ thiết bị sẵn có trong Home Assistant kèm khu vực phòng sang **Owner Console** và phân quyền **Access Policy** cho từng **User** trong gia đình.
4. Là một **User**, tôi muốn điều khiển đồng thời cả thiết bị đến từ `Home Assistant Bridge` lẫn thiết bị tự phát triển đến từ một `Custom Device Bridge` trong cùng một câu nói với `Aegis` (trong phạm vi **Access Policy** của tôi), mà không cần bận tâm thiết bị đó nằm ở cầu nối nào phía sau.
5. Là một **Owner**, tôi muốn có thể tắt, nâng cấp hoặc khởi động lại riêng từng gói **Device Bridge** (như khi đang nạp lại code cho thiết bị tự chế hoặc bảo trì Home Assistant) mà **Assistant Core** và ứng dụng Trợ lý Cá nhân `Aegis` trên điện thoại vẫn hoạt động ổn định 100%.

## Implementation Decisions

1. **Cô lập tuyệt đối mã nguồn cầu nối khỏi nhân `Assistant Core` và ứng dụng `Aegis`**:
   - Tổ chức các gói cầu nối trong không gian tách biệt (`bridges/` hoặc kho dịch vụ độc lập), chỉ giao tiếp với **Assistant Core** qua giao thức HTTP/Webhook của cổng **Device Bridge** (đăng ký danh mục **Connected Device**, nhận lệnh thực thi có chữ ký/khóa cầu nối và gửi sự kiện cảnh báo).
2. **Thiết kế `Custom Device Bridge SDK` hướng khai báo**:
   - Đóng gói sẵn máy chủ cầu nối chuẩn, xác thực khóa cầu nối với **Assistant Core**, cơ chế nhịp tim báo trạng thái trực tuyến, hàm đẩy sự kiện cảnh báo Webhook và bộ kiểm tra hợp lệ lược đồ **Connected Device** kèm một cầu nối mẫu tham chiếu cho thiết bị tự phát triển.
3. **Thiết kế `Home Assistant Bridge` như một thể hiện tiêu chuẩn của SDK**:
   - Xây dựng `Home Assistant Bridge` trực tiếp trên cùng giao thức **Device Bridge**: ánh xạ danh mục thực thể từ Home Assistant, tự phân loại **Risk Tier** an toàn mặc định (`HIGH` cho khóa cửa, báo động, cửa gara; `LOW` cho chiếu sáng, điều hòa, quạt, rèm, cảm biến) và cầu nối sự kiện cảnh báo về **Assistant Core**.

## Testing Decisions

- **Biên kiểm thử Dịch vụ Cầu nối HTTP Độc lập**: Kiểm thử từng gói **Device Bridge** (`Custom Device Bridge SDK` mẫu và `Home Assistant Bridge`) ở biên giao thức HTTP công khai đối chiếu với hợp đồng **Open Device Bridge Protocol** của **Assistant Core** và máy chủ Home Assistant / thiết bị phần cứng giả lập, đảm bảo tính tương thích hợp đồng 100% mà không phụ thuộc nội bộ vào nhân **Assistant Core**.

## Out of Scope

- Thay đổi nhân **Assistant Core** hoặc giao diện ứng dụng di động `Aegis` (toàn bộ cổng chờ **Device Bridge** và giao diện thẻ điều khiển động đã thuộc phạm vi của đặc tả `.scratch/aegis-personal-companion/spec.md`).
- Phần mềm nhúng nạp trực tiếp lên vi điều khiển vật lý (C/C++ Arduino/ESP-IDF trên bo mạch).

## Further Notes

- Đặc tả này được triển khai độc lập sau (hoặc song song độc lập với) đặc tả nền tảng `.scratch/aegis-personal-companion/spec.md` thông qua hợp đồng **Open Device Bridge Protocol**.
