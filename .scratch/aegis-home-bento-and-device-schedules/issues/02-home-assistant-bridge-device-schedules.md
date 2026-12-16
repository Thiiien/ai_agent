# 02: Hiện thực Device Schedule trên Home Assistant Bridge qua Home Assistant Automation Config API

**What to build:** Hiện thực đầy đủ khả năng quản lý **Device Schedule** trên `Home Assistant Bridge` dựa trên hợp đồng mở rộng của **Open Device Bridge Protocol**, tận dụng trực tiếp hệ thống tự động hóa gốc của Home Assistant thông qua Automation Config API (`automations.yaml`, không chỉnh sửa `configuration.yaml`). Cầu nối công bố `supports_schedules: true`, dịch hai chiều **Device Schedule** của các thiết bị `toggle`, `slider` và `button` sang định dạng automation của Home Assistant (hỗ trợ cả chu kỳ `weekly` theo các ngày `T2..CN` và chu kỳ `once` tự tắt sau khi chạy đúng một lần), đồng thời cô lập tuyệt đối mọi bản ghi do `Aegis` tạo dưới tiền tố định danh `aegis_sched_` để chỉ đọc, sửa, bật/tắt và xóa lịch của `Aegis` mà không bao giờ ghi đè hay xóa nhầm automation viết tay sẵn có của **User**. Khi Home Assistant trả lỗi kết nối hoặc chưa bật `automations.yaml`, cầu nối trả lỗi rõ ràng đã che sạch mọi khóa bí mật.

**Blocked by:** 01: Hợp đồng Open Device Bridge Protocol cho Device Schedule & cổng quản trị lịch trên Assistant Core

**Status:** resolved

- [x] `Home Assistant Bridge` khai báo `supports_schedules: true` trên `/health` và phục vụ đủ 4 điểm cuối liệt kê, tạo, cập nhật/bật-tắt và xóa **Device Schedule** theo hợp đồng **Device Bridge**.
- [x] Lịch `weekly` được biên dịch thành automation kích hoạt theo đúng `HH:MM:00` kèm điều kiện ngày trong tuần tương ứng và gọi đúng dịch vụ thiết bị trên Home Assistant (`toggle`, `slider`, `button`).
- [x] Lịch `once` được biên dịch thành automation kích hoạt theo `HH:MM:00`, gọi dịch vụ thiết bị và tự động tắt chính automation đó sau khi chạy xong để chỉ thực thi đúng một lần.
- [x] `Home Assistant Bridge` gắn tiền tố `aegis_sched_` cho mọi lịch tạo mới, khôi phục chính xác danh sách lịch của từng thiết bị khi đọc lại từ Home Assistant và hoàn toàn bỏ qua (không sửa, không xóa, không lộ sang danh sách lịch) các automation viết tay khác trong Home Assistant.
- [x] Khi Home Assistant báo lỗi hoặc không hỗ trợ lưu `automations.yaml`, cầu nối trả phản hồi lỗi rõ ràng và tuyệt đối không để rò rỉ token truy cập trong thông điệp lỗi.
- [x] Bộ kiểm thử HTTP giả lập Home Assistant xác minh toàn bộ chu trình CRUD, `weekly`, `once`, cô lập `aegis_sched_` và xử lý lỗi vượt qua đầy đủ.

## Comments

- Hoàn tất trên nhánh `feat/aegis-home-bento-and-device-schedules` qua commit `58ece7d`, `6613cbb` và bản xử lý review `0174a40` (thêm vòng retry ngắn xử lý độ trễ reload automation bất đồng bộ của Home Assistant).
- Xác minh: 27/27 pytest xanh + chạy thật `POST` → `GET` → `PATCH(enabled=false)` → `DELETE` trên container Docker `aegis-home-assistant` (`aegis_sched_0e5dfabfd2cb`).
