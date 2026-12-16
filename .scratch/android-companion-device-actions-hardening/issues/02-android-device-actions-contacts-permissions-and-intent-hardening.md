# 02: Gia cố tìm kiếm danh bạ tiếng Việt, vòng đời xin quyền runtime & thông báo lỗi rõ cho các Device Action còn lại

**What to build:** Hoàn thiện độ tin cậy và trải nghiệm phản hồi cho các **Device Action** còn lại trên **Companion Device** Android (`contacts.search`, `calendar.read`, `calendar.write`, `alarms.set`, `apps.launch` và nhận diện giọng nói). Việc tra cứu danh bạ cục bộ hỗ trợ khớp tên tiếng Việt có dấu không phân biệt hoa/thường và khớp số điện thoại thông qua cơ chế lọc danh bạ chuẩn của Android mà vẫn chỉ truy vấn theo từ khóa (tuyệt đối không tải toàn bộ danh bạ lên **Assistant Core**). Vòng đời xin quyền runtime (Lịch, Danh bạ, Micro) xử lý an toàn khi **User** bấm nhiều lần liên tiếp hoặc thoát màn hình để không làm treo lời gọi chờ kết quả. Các thao tác đặt báo thức, hẹn giờ, mở ứng dụng hoặc mở bản đồ trả thông báo lỗi tiếng Việt rõ ràng khi thiết bị không có ứng dụng đích tương thích thay vì lỗi kỹ thuật thô.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Truy vấn `contacts.search` trên **Companion Device** Android tìm đúng liên hệ theo tên tiếng Việt có dấu không phân biệt hoa/thường và theo đoạn số điện thoại, đồng thời vẫn từ chối từ khóa rỗng và giới hạn số kết quả cục bộ theo yêu cầu.
- [x] Khi **User** bấm yêu cầu cấp quyền runtime liên tiếp (Lịch, Danh bạ, Micro) hoặc đóng màn hình trong lúc hộp thoại quyền đang mở, mọi yêu cầu chờ kết quả trước đó đều được kết thúc sạch sẽ, không gây treo trạng thái hoặc rò rỉ tài nguyên.
- [x] Khi thực thi `alarms.set` hoặc `apps.launch` trên thiết bị không có ứng dụng đồng hồ, bản đồ hoặc trình duyệt xử lý tương ứng, **Companion Device** trả về thông báo lỗi tiếng Việt dễ hiểu cho **Assistant Core** mà không làm sập ứng dụng.
- [x] Các **Device Action** hiện có (lịch, danh bạ, báo thức, mở ứng dụng) vẫn tuân thủ đúng ranh giới quyền hệ thống, mức **Risk Tier** và toàn bộ bộ kiểm thử ứng dụng đồng hành vượt qua đầy đủ trên bản cài thực tế.

## Comments

- Đã hoàn tất trên nhánh tích hợp `feat/android-companion-device-actions-hardening` qua các commit `068ba10`, `d569a27` và bản xử lý code review `4b76338` (bao gồm gỡ vỏ `PlatformException` qua `DeviceActionException` và chuẩn hóa khớp số `+84`/`0`).
- Xác minh: `flutter analyze` (0 lỗi), `flutter test` (31/31 xanh), `.\gradlew.bat :app:testDebugUnitTest --offline` (xanh), cài thực tế lên Samsung Galaxy A16 5G (`SM_A166P`, tất cả 6 năng lực đang trực tuyến).
