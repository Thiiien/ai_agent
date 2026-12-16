# 01: Hợp đồng Open Device Bridge Protocol cho Device Schedule & cổng quản trị lịch trên Assistant Core

**What to build:** Mở rộng hợp đồng **Open Device Bridge Protocol** để các **Device Bridge** có thể công bố khả năng quản lý **Device Schedule** (`supports_schedules` trên kiểm tra sức khỏe cầu nối kèm 4 điểm cuối CRUD chuẩn hóa cho từng thiết bị), đồng thời bổ sung cổng quản trị **Device Schedule** trên **Assistant Core** cho **User** đã định danh. Khi đồng bộ hoặc liệt kê **Connected Device**, **Assistant Core** gắn cờ `supports_schedules` theo năng lực thực tế của cầu nối sở hữu thiết bị. Mọi thao tác liệt kê, tạo, sửa, bật/tắt hoặc xóa **Device Schedule** đều đi qua **Assistant Core** để kiểm định tất định **Access Policy** của **User**, kiểm tra tính hợp lệ của giờ/phút, chế độ lặp (`once`/`weekly`), ngày trong tuần và hành động khớp với loại điều khiển thiết bị, chặn tất định việc tạo hoặc bật **Device Schedule** đối với **Connected Device** mức **Risk Tier** `HIGH` và thiết bị chỉ đọc `sensor`, xử lý gọn khi cầu nối không hỗ trợ lịch, và ghi sổ cái **Receipt** bất biến cho mọi lần thực thi hoặc từ chối.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] Bộ khung **Device Bridge** công bố cờ `supports_schedules` (mặc định `false`) trên `/health` và hỗ trợ đăng ký tùy chọn các handler CRUD **Device Schedule** xác thực bằng khóa cầu nối; các cầu nối không bật tính năng này vẫn vận hành nguyên vẹn như trước.
- [ ] **Assistant Core** lưu trữ cờ `supports_schedules` của từng **Device Bridge** và trả kèm cờ này trên danh sách **Connected Device** của **User**.
- [ ] Các điểm cuối quản lý **Device Schedule** trên **Assistant Core** (`GET/POST/PATCH/DELETE` theo `device_id`) cưỡng chế đầy đủ **Access Policy** (từ chối `403` và ghi **Receipt** `denied` khi **User** thao tác trên thiết bị ngoài quyền).
- [ ] **Assistant Core** chặn tất định việc tạo hoặc bật **Device Schedule** trên **Connected Device** có **Risk Tier** hiệu lực mức `HIGH` (trả `403` kèm thông điệp tiếng Việt rõ ràng và ghi **Receipt** `denied`), trong khi vẫn cho phép xem và xóa lịch cũ nếu mức rủi ro mới bị nâng lên `HIGH`.
- [ ] **Assistant Core** từ chối `400` với thiết bị chỉ đọc `sensor` hoặc dữ liệu lịch không hợp lệ (giờ/phút sai định dạng, `weekly` thiếu ngày trong tuần, `set_value` thiếu giá trị) và từ chối gọn khi cầu nối đích không hỗ trợ lịch.
- [ ] Mọi thao tác tạo, sửa, bật/tắt, xóa hoặc từ chối **Device Schedule** đều ghi **Receipt** hợp lệ trong chuỗi kiểm toán; bộ kiểm thử HTTP API của **Assistant Core** và bộ khung **Device Bridge** vượt qua đầy đủ.
