# 04: Màn hình chi tiết Connected Device & thiết lập Device Schedule đầu cuối trên Companion Device

**What to build:** Khi **User** chạm vào thân thẻ của bất kỳ **Connected Device** nào trên lưới Bento ở *Trang chủ* (tách biệt với thao tác gạt nhanh công tắc góc thẻ), ứng dụng **Companion Device** mở màn hình hoặc tấm chi tiết của thiết bị đó gồm: thông tin trạng thái, nút ghim vào *Yêu thích*, điều khiển đầy đủ tương ứng với loại thiết bị (`toggle`, `slider` kéo giá trị, `button` kích hoạt, hoặc hiển thị thông số với `sensor`) và khu vực quản lý **Device Schedule** kết nối trực tiếp tới các điểm cuối lịch của **Assistant Core**. Với thiết bị mức **Risk Tier** `LOW`/`MEDIUM` thuộc cầu nối hỗ trợ lịch (`supports_schedules: true`), **User** có thể xem danh sách nhiều lịch trên thiết bị, tạo lịch mới (chọn giờ:phút, chọn *Một lần* hoặc lặp theo các ngày `T2..CN`, chọn hành động/giá trị phù hợp), bật/tắt nhanh hoặc xóa từng lịch. Với thiết bị mức `HIGH`, màn hình chi tiết hiển thị rõ cảnh báo an ninh vật lý và khóa biểu mẫu tạo/bật lịch tự chạy; với thiết bị chỉ đọc `sensor` hoặc cầu nối không hỗ trợ lịch, biểu mẫu đặt lịch được ẩn gọn gàng.

**Blocked by:** 01: Hợp đồng Open Device Bridge Protocol cho Device Schedule & cổng quản trị lịch trên Assistant Core, 03: Khung điều hướng 4 tab + nút + Trợ lý trung tâm, Trang chủ Bento & thẻ Home Briefing trên Companion Device

**Status:** resolved

- [x] Chạm vào thân thẻ bất kỳ **Connected Device** nào trên lưới *Trang chủ* sẽ mở màn hình/tấm chi tiết thiết bị với đầy đủ điều khiển theo `control_type` (`toggle`, `slider`, `button`, `sensor`) và nút ghim/bỏ ghim *Yêu thích*.
- [x] Đối với thiết bị mức `LOW`/`MEDIUM` có `supports_schedules: true`, màn hình chi tiết tải danh sách **Device Schedule** từ **Assistant Core** và cho phép tạo nhiều lịch mới (giờ:phút, `once` hoặc `weekly` với `T2..CN`, hành động/giá trị khớp `control_type`), bật/tắt từng lịch và xóa lịch kèm phản hồi tải/lỗi rõ ràng.
- [x] Đối với thiết bị mức `HIGH` (khóa cửa, cổng gara, báo động), màn hình chi tiết hiển thị cảnh báo an ninh và không cho phép tạo hoặc bật **Device Schedule** tự chạy (vẫn cho điều khiển trực tiếp thông qua **Approval Request** sinh trắc học).
- [x] Đối với thiết bị `sensor` hoặc thiết bị thuộc **Device Bridge** có `supports_schedules: false`, màn hình chi tiết không hiển thị biểu mẫu đặt lịch và không phát sinh lỗi khi mở.
- [x] Bộ kiểm thử Widget và Transport của ứng dụng đồng hành bao phủ đầy đủ luồng mở chi tiết thiết bị, CRUD **Device Schedule**, ràng buộc `HIGH`/`sensor`/`supports_schedules: false` và vượt qua toàn bộ cùng kiểm thử ranh giới kiến trúc 3 lớp.

## Comments

- Hoàn tất trên nhánh `feat/aegis-home-bento-and-device-schedules` qua commit `112133f`, `1b33ac0` và bản xử lý review `0174a40`.
- Xác minh: `flutter analyze` (0 lỗi), `flutter test` (40/40 xanh, bao gồm `connected_device_detail_and_schedules_test.dart` và `http_assistant_transport_test.dart`) và cài thực tế lên `SM_A166P`.
