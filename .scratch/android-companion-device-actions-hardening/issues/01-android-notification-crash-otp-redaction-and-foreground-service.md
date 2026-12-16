# 01: Khắc phục crash đọc thông báo, che mã OTP chuẩn Android & an toàn dịch vụ gom thông báo nền

**What to build:** Khi **User** bật quyền đọc thông báo (`notifications.read`) hoặc chế độ *Chạy nền gom thông báo* trên **Companion Device** Android (bao gồm Android 13/14), mọi thông báo đến từ ứng dụng hệ thống hay bên thứ ba đều được xử lý ổn định mà không gây sập ứng dụng. Bộ lọc che mã OTP trên thiết bị hoạt động tương thích hoàn toàn với trình xử lý biểu thức chính quy Unicode của Android, luôn thay thế mã OTP tiếng Việt và tiếng Anh thành `[REDACTED-OTP]` trước khi dữ liệu rời khỏi **Companion Device** để lên **Assistant Core** (giữ nguyên cờ dữ liệu không tin cậy dưới **Taint Lock**). Đồng thời, mọi thông báo có cấu trúc bất thường đều được cô lập an toàn không làm sập dịch vụ lắng nghe, và dịch vụ gom thông báo chạy nền xin quyền hiển thị thông báo trạng thái minh bạch cùng cơ chế khởi chạy an toàn trên Android 14.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Khi bật quyền đọc thông báo trên **Companion Device** Android 14 và có thông báo mới đến (kể cả thông báo chứa mã OTP tiếng Việt/tiếng Anh), ứng dụng không bị crash (xác nhận không phát sinh lỗi nghiêm trọng trong nhật ký hệ thống trên thiết bị thật).
- [x] Các mã xác thực OTP 4–8 chữ số đi kèm từ khóa tiếng Việt (có dấu và không dấu) hoặc tiếng Anh trong tiêu đề hoặc nội dung thông báo luôn bị thay bằng `[REDACTED-OTP]` ngay trên thiết bị trước khi gửi sang **Assistant Core**.
- [x] Khi nhận thông báo bất thường hoặc lỗi đọc dữ liệu từ một ứng dụng bên thứ ba, dịch vụ lắng nghe bỏ qua bản ghi lỗi một cách an toàn và tiếp tục hoạt động bình thường thay vì làm sập tiến trình ứng dụng.
- [x] Khi **User** bật chế độ *Chạy nền gom thông báo* trên Android 13/14, ứng dụng xin quyền hiển thị thông báo hệ thống nếu chưa được cấp và khởi chạy/dừng dịch vụ nền an toàn mà không ném ngoại lệ vòng đời dịch vụ nền.
- [x] Kiểm thử tự động hiện có của ứng dụng đồng hành vẫn vượt qua đầy đủ và kết quả kiểm chứng thực tế trên thiết bị Android xác nhận đọc được thông báo đã che OTP ổn định.

## Comments

- Đã hoàn tất trên nhánh tích hợp `feat/android-companion-device-actions-hardening` qua các commit `0f88193`, `da11727` và bản xử lý code review `4b76338`.
- Xác minh: `flutter analyze` (0 lỗi), `flutter test` (31/31 xanh), `.\gradlew.bat :app:testDebugUnitTest --offline` (`OtpRedactorTest` 4/4 xanh), và cài thực tế lên Samsung Galaxy A16 5G (Android 14) bắn thông báo OTP thật xác nhận `0` crash trong `adb logcat -b crash`.
