# 04: Ứng dụng Flutter Aegis Chia Cứng 3 Tầng: Ghép nối Mã QR, Đường dẫn aegis://assist & Hội thoại SSE / Giọng nói

**What to build:** Khởi tạo ứng dụng di động Trợ lý Cá nhân `Aegis` trên **Companion Device** bằng Flutter tuân thủ nghiêm ngặt kiến trúc chia cứng 3 tầng (`companion_core` 100% Dart thuần không phụ thuộc giao diện hay hệ điều hành, `companion_ui` 100% Flutter dùng chung xoay quanh **Trợ lý Cá nhân** và không rẽ nhánh cứng theo nền tảng, và `platform_adapters` tách riêng Android / iOS ở rìa ngoài): cho phép **User** ghép nối 1 chạm bằng cách quét **Mã QR Ghép nối** từ **Owner Console** (hoặc nhập tay dự phòng) và lưu khóa định danh vào kho bảo mật phần cứng (`SecureVaultPort`), hội thoại trực tiếp với `Aegis` qua luồng truyền phát chữ SSE thời gian thực đồng bộ **Session** cùng **Task**, hỗ trợ thu nhận giọng nói thành chữ và đọc phản hồi bằng giọng nói gốc ngay trên điện thoại (`VoicePort` hỗ trợ tiếng Việt & tiếng Anh, tốn `0%` CPU của **Assistant Core**), và xử lý thống nhất đường dẫn gọi nhanh `aegis://assist?mode=voice` dùng chung cho cả lối tắt trợ lý hệ thống trên Android lẫn `App Intents` / `Action Button` / Widget trên iOS.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Mã nguồn ứng dụng `Aegis` phân tách rạch ròi 3 tầng `companion_core`, `companion_ui` và `platform_adapters`, kèm bài kiểm thử kiến trúc tĩnh tự động xác nhận `companion_core` và `companion_ui` hoàn toàn không chứa lệnh nhập phụ thuộc trực tiếp vào mã riêng của Android hay iOS, và bố cục giao diện đặt Trợ lý Cá nhân làm trung tâm (không gắn cứng tab nhà thông minh).
- [x] Màn hình ghép nối giải mã chính xác gói dữ liệu **Mã QR Ghép nối** từ **Owner Console** (kèm chế độ quét camera và chế độ nhập tay dự phòng), xác thực với **Assistant Core**, lưu khóa vào `SecureVaultPort` (Keystore trên Android / Keychain trên iOS) và hỗ trợ hủy ghép nối sạch khi đăng xuất.
- [x] Màn hình hội thoại truyền phát trực tiếp từng mảnh phản hồi qua luồng SSE theo thời gian thực, hiển thị công cụ đã gọi cùng nguồn trích dẫn, cho phép quản lý **Session** / **Task** và hiển thị biểu ngữ trạng thái minh bạch khi **Assistant Core** tạm thời ngoại tuyến.
- [x] Tương tác giọng nói sử dụng trực tiếp bộ nhận diện và đọc giọng nói gốc trên thiết bị qua `VoicePort` (tiếng Việt `vi-VN` & tiếng Anh `en-US`, xử lý an toàn khi chưa cấp quyền micro), và khi ứng dụng nhận đường dẫn gọi nhanh `aegis://assist?mode=voice` thì tự động bật thẳng vào chế độ sẵn sàng nghe lệnh giọng nói.
- [x] Toàn bộ luồng ghép nối Mã QR, đường dẫn gọi nhanh `aegis://assist`, hội thoại SSE, tương tác giọng nói và xử lý ngoại tuyến được kiểm thử tự động qua `flutter test` ở biên ứng dụng.

## Comments

- Đã hoàn tất triển khai và kiểm thử TDD tại `aegis_companion/lib/companion_core/`, `aegis_companion/lib/companion_ui/`, `aegis_companion/lib/platform_adapters/`, `aegis_companion/android/`, `aegis_companion/ios/`, cùng bộ kiểm thử `aegis_companion/test/` trên nhánh tích hợp `feat/aegis-personal-companion` (commits `11d60e6` và `3d8f047`).
