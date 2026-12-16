# 03: Khung điều hướng 4 tab + nút + Trợ lý trung tâm, Trang chủ Bento & thẻ Home Briefing trên Companion Device

**What to build:** Thiết kế lại giao diện chính của ứng dụng **Companion Device** (giữ nguyên bảng màu Midnight Slate Dark + Indigo + Cyan hiện tại kèm Light Mode đồng bộ) sang thanh điều hướng đáy có vết lõm trung tâm gồm 4 tab (*Trang chủ*, *Công việc & Phiên*, *Thông báo & Phê duyệt*, *Cá nhân & Thiết bị*) bao quanh nút tròn `+` ở giữa dành cho **Assistant**. Chạm nút `+` mở màn hình hội thoại **Assistant** toàn khung (bảo toàn **Session** đang mở); nhấn giữ nút `+` kích hoạt ngay chế độ giọng nói **Quick-Assist**. Màn hình *Trang chủ* mở mặc định sau khi ghép nối với lời chào theo buổi + tên **User**, thẻ Hero **Home Briefing** tổng hợp nhắc nhở thật từ **Assistant Core** (**Task** đến hạn/quá hạn, **Approval Request** chờ duyệt, cảnh báo **Device Bridge**, số thiết bị đang bật và nhiệt độ cảm biến môi trường nếu có — chạm vào lời nhắc để nhảy thẳng tới xử lý), thanh lọc ngang có dấu chỉ mục (*Yêu thích* lưu bền vững cục bộ, *Tất cả*, các phòng `area` từ cầu nối và nhóm loại thiết bị trực quan cho thiết bị chưa gán `area`) cùng lưới 2 cột thẻ vuông Bento có nút gạt nhanh (tôn trọng **Approval Request** sinh trắc học cho thiết bị `HIGH`). Mọi tab hỗ trợ kéo để làm mới và tuân thủ tuyệt đối kiến trúc 3 lớp không chứa tên nền tảng cầu nối cụ thể.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Thanh điều hướng đáy có vết lõm hiển thị 4 tab (*Trang chủ*, *Công việc & Phiên*, *Thông báo & Phê duyệt* có huy hiệu đếm, *Cá nhân & Thiết bị*) cùng nút tròn `+` nổi ở giữa; chạm nút `+` mở màn hình **Assistant** toàn khung giữ nguyên **Session**, nhấn giữ nút `+` bật thẳng chế độ nghe giọng nói **Quick-Assist**.
- [x] Màn hình *Trang chủ* hiển thị lời chào theo thời điểm trong ngày kèm mã **User** và thẻ **Home Briefing** tổng hợp 100% dữ liệu thật (**Task** đến hạn, **Approval Request** chờ duyệt, cảnh báo **Device Bridge**, số **Connected Device** đang bật, nhiệt độ cảm biến nếu có — không dùng dữ liệu giả), cho phép chạm vào mục nhắc ưu tiên để chuyển thẳng tới màn hình xử lý.
- [x] Thanh lọc ngang trên *Trang chủ* gồm *Yêu thích* (cho phép ghim/bỏ ghim và lưu cục bộ trên thiết bị), *Tất cả*, các tab theo `area` của **Connected Device** và tự động gom theo nhóm loại thiết bị (*Đèn*, *Điều hòa & Quạt*, *Rèm & Cổng*, *Công tắc*, *An ninh*, *Cảm biến*) với thiết bị chưa có `area`.
- [x] Lưới Bento 2 cột (tự mở rộng trên màn hình rộng) hiển thị thẻ vuông gồm biểu tượng thiết bị, nút gạt nhanh cho thiết bị `toggle`, tên, nhóm phụ và trạng thái/giá trị hiện tại; thao tác trên thiết bị mức `HIGH` vẫn kích hoạt **Approval Request** xác thực sinh trắc học; khi **User** có `0` **Connected Device**, Trang chủ vẫn gọn gàng không hiển thị khung trống lỗi.
- [x] Toàn bộ giao diện giữ bảng màu Midnight Slate + Indigo + Cyan (Light/Dark Mode), độ tương phản đạt chuẩn, vùng chạm tối thiểu `48dp`, không tràn chữ ở cỡ chữ lớn và toàn bộ bộ kiểm thử Widget cùng kiểm thử ranh giới kiến trúc 3 lớp vượt qua đầy đủ.

## Comments

- Hoàn tất trên nhánh `feat/aegis-home-bento-and-device-schedules` qua commit `09bcb99`, `7fe5572` và bản xử lý review `0174a40` (ẩn thanh đáy để **Assistant** toàn khung thật sự, đảm bảo vùng chạm `>= 48dp` + tooltip, sửa bộ đếm thiết bị bật cho `climate`/`lock`, tích hợp `calendar.read` vào **Home Briefing**).
- Xác minh: `flutter analyze` (0 lỗi), `flutter test` (40/40 xanh) và cài đặt + chụp kiểm tra trực quan trên `SM_A166P`.
