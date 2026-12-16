# 02: Gói Cầu nối Độc lập Home Assistant Bridge trên nền Aegis Custom Device Bridge SDK

**What to build:** Xây dựng gói dịch vụ cầu nối độc lập dành riêng cho Home Assistant dựa trực tiếp trên nền `Aegis Custom Device Bridge SDK` và giao thức **Open Device Bridge Protocol** (tách rời hoàn toàn khỏi nhân **Assistant Core** và ứng dụng di động `Aegis`): tự kết nối tới hệ thống Home Assistant bằng khóa truy cập dài hạn, khám phá và ánh xạ các thiết bị/cảm biến nhà thông minh kèm khu vực phòng sang danh mục **Connected Device** chuẩn của `Aegis` (tự động gắn mức `LOW` cho chiếu sáng, công tắc tiện ích, quạt, điều hòa, rèm cửa, kịch bản phòng, cảm biến và gắn cứng mức `HIGH` cho khóa cửa thông minh, hệ thống báo động, cửa cổng/gara), biên dịch lệnh điều khiển hai chiều và chuyển tiếp sự kiện tự động hóa từ Home Assistant về cổng Webhook cảnh báo của **Assistant Core**. **Owner** có thể bật, tắt hoặc nâng cấp riêng gói cầu nối này bất cứ lúc nào mà không ảnh hưởng tới hoạt động của Trợ lý Cá nhân `Aegis`.

**Blocked by:** 01: Bộ Khung Aegis Custom Device Bridge SDK & Cầu nối Tham chiếu cho Thiết bị Phần cứng Tự Phát triển

**Status:** resolved

- [x] Gói `Home Assistant Bridge` vận hành như một **Device Bridge** độc lập bên ngoài nhân **Assistant Core**, kết nối tới API của Home Assistant mà không giữ hay phơi bày khóa truy cập dạng rõ ra đầu ra công khai.
- [x] Cầu nối tự động khám phá và biên dịch chính xác các miền thực thể phổ biến của Home Assistant sang lược đồ điều khiển động của **Connected Device** (công tắc cho đèn/ổ cắm/quạt, điều chỉnh giá trị cho điều hòa/rèm, cảm biến chỉ đọc cho nhiệt độ/độ ẩm/trạng thái cửa, và hành động mức `HIGH` bắt buộc **Approval Request** cho khóa cửa, hệ thống báo động, cửa cổng/gara).
- [x] Khi nhận lệnh điều khiển đã được **Assistant Core** kiểm quyền **Access Policy** (và phê duyệt **Approval Request** nếu ở mức `HIGH`), cầu nối gọi đúng dịch vụ tương ứng trên Home Assistant và trả về trạng thái cập nhật mới nhất.
- [x] Cầu nối tiếp nhận hoặc lắng nghe sự kiện cảnh báo quan trọng từ kịch bản tự động hóa của Home Assistant và chuyển tiếp chuẩn xác về cổng Webhook cảnh báo của **Assistant Core**.
- [x] Toàn bộ luồng đồng bộ thực thể, phân loại **Risk Tier**, biên dịch lệnh điều khiển hai chiều và chuyển tiếp cảnh báo được kiểm thử tự động ở biên HTTP với máy chủ Home Assistant giả lập và cổng **Open Device Bridge Protocol**.

## Comments

- Đã hoàn tất triển khai và kiểm thử TDD tại `bridges/home_assistant/` cùng `tests/test_home_assistant_bridge.py` trên nhánh tích hợp `feat/aegis-device-bridges` (commits `45da7a6` và `23e33cf`).
