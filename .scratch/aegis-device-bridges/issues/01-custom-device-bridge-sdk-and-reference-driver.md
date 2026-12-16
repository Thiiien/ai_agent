# 01: Bộ Khung Aegis Custom Device Bridge SDK & Cầu nối Tham chiếu cho Thiết bị Phần cứng Tự Phát triển

**What to build:** Xây dựng bộ khung phát triển cầu nối thiết bị độc lập hoàn toàn bên ngoài nhân **Assistant Core** và ứng dụng di động `Aegis`, cho phép người phát triển tự tạo trình kết nối cho bất kỳ thiết bị phần cứng, mạch vi điều khiển hoặc cảm biến chuyên dụng mới nào chưa từng được tích hợp sẵn trong Home Assistant. Người phát triển chỉ cần khai báo danh sách **Connected Device**, lược đồ điều khiển động (công tắc, thanh trượt giá trị, cảm biến chỉ đọc, nút hành động), mức **Risk Tier** (`LOW`, `MEDIUM`, `HIGH`), hàm đọc trạng thái / thực thi lệnh và hàm phát sự kiện cảnh báo là bộ SDK tự động đăng ký cầu nối vào cổng **Open Device Bridge Protocol** của **Assistant Core**, xác thực lệnh điều khiển hai chiều và bắn cảnh báo Webhook để `Aegis` nhận diện, phân quyền **Access Policy** và hiển thị thẻ điều khiển động trên điện thoại ngay lập tức mà không sửa một dòng mã nào của nhân trợ lý.

**Blocked by:** aegis-personal-companion / 02: Giao thức Cổng Mở Open Device Bridge Protocol & Phân quyền Connected Device trên Assistant Core

**Status:** resolved

- [x] Bộ khung `Custom Device Bridge SDK` nằm tách biệt hoàn toàn khỏi nhân **Assistant Core**, cung cấp giao diện khai báo gọn nhẹ để đăng ký **Device Bridge** và danh mục **Connected Device** chuẩn hóa sang **Assistant Core**.
- [x] Bộ SDK tự động kiểm tra hợp lệ lược đồ điều khiển động và mức **Risk Tier**, xác thực khóa cầu nối trên mọi yêu cầu điều khiển đến từ **Assistant Core**, duy trì báo cáo trạng thái trực tuyến và cung cấp hàm tiện ích bắn sự kiện cảnh báo có mã bí mật về cổng Webhook của **Assistant Core**.
- [x] Đi kèm một gói cầu nối thiết bị tự phát triển mẫu (gồm cả cảm biến/công tắc mức `LOW` và cơ cấu khóa/an ninh mức `HIGH`) chứng minh khi cắm vào **Assistant Core** thì **Owner** phân quyền **Access Policy** được ngay, **Assistant** điều khiển được bằng ngôn ngữ tự nhiên và ứng dụng `Aegis` tự dựng được thẻ điều khiển động cùng cổng duyệt **Approval Request** mức `HIGH`.
- [x] Toàn bộ hợp đồng đăng ký, nhận lệnh điều khiển và bắn cảnh báo Webhook của SDK cùng cầu nối mẫu được kiểm thử tự động đầu-cuối ở biên giao thức HTTP.

## Comments

- Đã hoàn tất triển khai và kiểm thử TDD tại `bridges/sdk/`, `bridges/reference_custom_bridge/`, cùng `tests/test_custom_device_bridge_sdk.py` trên nhánh tích hợp `feat/aegis-device-bridges` (commits `31d15e0` và `23e33cf`).
