# Bridge-Delegated Device Schedules and High-Risk Scheduling Guard

Để **User** có thể thiết lập **Device Schedule** (hẹn giờ bật/tắt hoặc đặt giá trị một lần/lặp theo ngày trong tuần) ngay khi chạm vào thẻ một **Connected Device** trên **Companion Device** mà không phải dựng bộ lập lịch chạy nền thứ hai làm trùng lặp với hệ sinh thái đích, chúng tôi mở rộng **Open Device Bridge Protocol** bằng nhóm điểm cuối quản lý lịch tùy chọn trên **Device Bridge** và để `Home Assistant Bridge` ủy thác trực tiếp việc lưu trữ và thực thi lịch sang bộ tự động hóa gốc của Home Assistant dưới không gian tên cô lập `aegis_sched_`. **Assistant Core** đóng vai trò cổng kiểm định **Access Policy** và ghi sổ cái **Receipt** cho mọi thao tác tạo, sửa, bật/tắt hoặc xóa **Device Schedule**, đồng thời chặn tất định việc tạo lịch tự chạy đối với các **Connected Device** có **Risk Tier** mức `HIGH` (như khóa cửa, cổng gara, hệ thống báo động) để các cơ cấu an ninh vật lý luôn đòi hỏi **Approval Request** xác thực sinh trắc học trực tiếp.

## Considered Options

- **Lưu và chạy bộ lập lịch **Device Schedule** trong tiến trình **Assistant Core** (SQLite + vòng lặp `asyncio`)**: Bị loại bỏ vì lịch sẽ ngừng chạy mỗi khi máy chủ **Assistant Core** tạm tắt hoặc bảo trì, đồng thời nhân đôi chức năng lập lịch vốn đã rất bền vững của Home Assistant mà người dùng đang vận hành sẵn.
- **Cho phép đặt lịch tự động trên **Connected Device** mức `HIGH` qua webhook ngược từ Home Assistant về **Assistant Core** để phát **Approval Request****: Bị loại bỏ vì đòi hỏi người dùng tự chỉnh tay tệp cấu hình `configuration.yaml` (`rest_command`) của Home Assistant (phá vỡ trải nghiệm cắm-là-chạy) hoặc phải duy trì song song kiến trúc lai hai bộ lập lịch khác nhau.

## Consequences

- Mọi **Device Schedule** của thiết bị mức `LOW`/`MEDIUM` tiếp tục chạy đúng giờ trực tiếp bên trong Home Assistant ngay cả khi **Assistant Core** ngoại tuyến.
- Các **Device Bridge** khác không hỗ trợ quản lý lịch chỉ cần không khai báo khả năng lịch trong `/health`; ứng dụng **Companion Device** tự động ẩn biểu mẫu đặt lịch mà không báo lỗi và vẫn giữ nguyên tính trung lập giao diện (không gắn cứng tên Home Assistant vào tầng UI).
- Bản cài Home Assistant kết nối với `Home Assistant Bridge` cần giữ cấu hình mặc định `automation: !include automations.yaml` để Config API lưu trữ lịch bền vững; cầu nối chỉ tác động lên các bản ghi mang tiền tố `aegis_sched_` để không bao giờ ghi đè hay xóa nhầm automation viết tay của **User**.
