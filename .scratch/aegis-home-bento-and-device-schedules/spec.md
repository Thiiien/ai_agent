# Giao Diện Trang Chủ Bento, Thanh Điều Hướng Nút Trợ Lý Trung Tâm & Thiết Lập Lịch Device Schedule Cho Aegis Companion

Status: ready-for-agent

## Problem Statement

Ứng dụng đồng hành **Companion Device** hiện tại của `Aegis` mở thẳng vào màn hình hội thoại phẳng với 3 tab truyền thống và gom toàn bộ **Connected Device** thành danh sách dài trong tab *Kết nối & Tiện ích*. Khi **User** sử dụng hàng ngày với nhiều thiết bị đồng bộ qua **Device Bridge** (như Home Assistant) kèm công việc và cảnh báo từ **Assistant**:

1. **Thiếu một màn hình Trang chủ tổng quan tức thì**: **User** không thấy ngay trong một cái nhìn các nhắc nhở quan trọng từ **Assistant** (**Task** đến hạn, **Approval Request** chờ duyệt, cảnh báo **Device Bridge**) cùng các **Connected Device** hay dùng để thao tác 1 chạm.
2. **Trải nghiệm chuyển sang **Assistant** chưa nổi bật như hành động trung tâm**: Nút vào **Assistant** bị đặt ngang hàng như một tab thường thay vì điểm nhấn trung tâm dễ chạm bằng ngón cái.
3. **Thiếu thao tác thiết lập lịch hẹn (**Device Schedule**) cho từng **Connected Device****: Khi chạm vào một thiết bị điều khiển (đèn, điều hòa, quạt, rèm, công tắc), **User** mới chỉ bật/tắt thủ công chứ chưa xem được chi tiết thiết bị và hẹn giờ chạy tự động theo khung giờ/ngày lặp lại tận dụng chính bộ tự động hóa của hệ sinh thái đích (Home Assistant).

## Solution

Thiết kế lại cấu trúc điều hướng và màn hình Trang chủ của ứng dụng **Companion Device** (giữ nguyên bảng màu Midnight Slate Dark + Indigo + Cyan hiện có kèm Light Mode đồng bộ), đồng thời mở rộng hợp đồng **Open Device Bridge Protocol** và **Assistant Core** để hỗ trợ **Device Schedule** ủy thác về **Device Bridge**:

1. **Thanh điều hướng dưới đáy 4 tab + nút tròn `+` Trợ lý lồng vào vết lõm (notch) ở giữa**:
   - **Tab 1 — Trang chủ**: Lời chào cá nhân hóa theo thời điểm trong ngày + avatar/biểu tượng người dùng, thẻ Hero **Home Briefing** (hiển thị lời nhắc ưu tiên nhất từ **Assistant** và 4 chỉ số dữ liệu thật: số **Task** hôm nay, số **Approval Request** chờ duyệt, số **Connected Device** đang bật và nhiệt độ cảm biến môi trường nếu có), thanh lọc ngang (*Yêu thích*, *Tất cả*, các phòng `area` từ cầu nối hoặc nhóm loại thiết bị tự động nếu thiết bị chưa gán phòng) và lưới 2 cột thẻ vuông Bento cho **Connected Device**.
   - **Tab 2 — Công việc & Phiên**: Quản lý **Task** (thêm, đánh dấu hoàn thành, xóa) và lịch sử **Session** (tiếp tục, xóa).
   - **Nút `+` ở giữa — Trợ lý**: Chạm để mở màn hình chat toàn khung với **Assistant** (giữ nguyên **Session** đang mở); nhấn giữ để kích hoạt ngay chế độ giọng nói **Quick-Assist**.
   - **Tab 3 — Thông báo & Phê duyệt**: Trung tâm xử lý **Approval Request** (xác thực sinh trắc học + cảnh báo **Taint Lock**) và luồng cảnh báo thời gian thực từ **Device Bridge** có huy hiệu đếm số lượng.
   - **Tab 4 — Cá nhân & Thiết bị**: Trạng thái kết nối **Assistant Core**, hủy ghép nối, công tắc các năng lực **Device Action** của **Companion Device** và chế độ *Chạy nền gom thông báo*.
2. **Màn hình chi tiết `Connected Device` & thiết lập `Device Schedule` ủy thác qua `Device Bridge`**:
   - Chạm vào nút gạt nhanh trên thẻ Bento thực thi bật/tắt tức thì (hoặc bật **Approval Request** nếu `HIGH`); chạm vào phần thân thẻ mở màn hình/tấm chi tiết **Connected Device** gồm điều khiển đầy đủ (công tắc, thanh trượt giá trị, nút kích hoạt), nút ghim vào *Yêu thích* và khu vực **Device Schedule** (tạo mới, xem danh sách, bật/tắt nhanh, xóa từng lịch).
   - **Assistant Core** kiểm định **Access Policy**, chặn tất định lịch tự chạy cho thiết bị **Risk Tier** `HIGH`, ghi sổ cái **Receipt** rồi chuyển tiếp yêu cầu sang **Device Bridge** hỗ trợ lịch.
   - `Home Assistant Bridge` biên dịch **Device Schedule** thành tự động hóa gốc trong Home Assistant dưới không gian tên cô lập `aegis_sched_` (chạy bền vững ngay cả khi **Assistant Core** tắt và không bao giờ đụng tới automation viết tay sẵn có của **User**).

## User Stories

1. Là một **User**, tôi muốn mở ứng dụng và thấy ngay màn hình Trang chủ với lời chào theo buổi (sáng/chiều/tối) kèm tên định danh của mình, để có cảm giác đây là trợ lý cá nhân dành riêng cho tôi.
2. Là một **User**, tôi muốn thấy một thẻ **Home Briefing** nổi bật ở đầu Trang chủ hiển thị lời nhắc quan trọng nhất từ **Assistant** cùng các chỉ số thật (**Task** đến hạn, **Approval Request** đang chờ, **Connected Device** đang bật, nhiệt độ cảm biến nếu có), để nắm toàn bộ tình hình trong 2 giây mà không phải mở từng mục.
3. Là một **User**, tôi muốn khi có **Approval Request** đang chờ hoặc **Task** quá hạn/đến hạn hôm nay, thẻ **Home Briefing** ưu tiên nhắc đúng mục đó và cho phép chạm trực tiếp để nhảy tới xử lý ngay.
4. Là một **User**, tôi muốn nếu không có cảm biến nhiệt độ nào từ **Connected Device**, thẻ **Home Briefing** tự động thay ô chỉ số đó bằng một chỉ số thật khác (như số cảnh báo mới hoặc trạng thái kênh **Assistant Core**) thay vì hiển thị dữ liệu thời tiết giả lập.
5. Là một **User**, tôi muốn thanh điều hướng dưới đáy có 4 tab rõ ràng (Trang chủ, Công việc & Phiên, Thông báo & Phê duyệt, Cá nhân & Thiết bị) bao quanh nút tròn `+` nổi bật ở giữa lồng vào vết lõm mềm, để thao tác một tay thoải mái.
6. Là một **User**, tôi muốn chạm vào nút `+` ở giữa sẽ mở thẳng màn hình **Assistant** toàn khung và giữ nguyên **Session** đang trao đổi, để nhắn tin hoặc đọc câu trả lời dài rõ ràng không bị chật.
7. Là một **User**, tôi muốn nhấn giữ nút `+` ở giữa sẽ mở **Assistant** và tự động kích hoạt chế độ nghe giọng nói ngay lập tức, để ra lệnh rảnh tay nhanh hơn.
8. Là một **User**, tôi muốn thanh lọc ngang phía trên lưới Trang chủ có dấu chỉ mục nổi bật (kiểu điểm nhấn hình thoi dưới nhãn đang chọn) gồm *Yêu thích*, *Tất cả*, các phòng (`area`) đồng bộ từ **Device Bridge** và tự động nhóm theo loại thiết bị (Đèn, Điều hòa & Quạt, Rèm & Cổng, Công tắc, An ninh, Cảm biến) cho các thiết bị chưa gán phòng.
9. Là một **User**, tôi muốn có thể ghim hoặc bỏ ghim bất kỳ **Connected Device** nào vào mục *Yêu thích* (bằng nhấn giữ thẻ hoặc nút sao trong màn hình chi tiết) và danh sách *Yêu thích* được lưu bền vững trên máy.
10. Là một **User**, tôi muốn các **Connected Device** trên Trang chủ hiển thị dạng lưới 2 cột thẻ vuông gọn đẹp gồm biểu tượng thiết bị trong khung tròn, công tắc gạt nhanh góc trên phải (đối với thiết bị bật/tắt), tên thiết bị, khu vực/nhóm phụ và trạng thái/giá trị hiện tại in đậm ở đáy thẻ.
11. Là một **User**, tôi muốn khi gạt nhanh công tắc trên thẻ Bento của một thiết bị `LOW`/`MEDIUM` thì lệnh thực thi ngay lập tức, còn nếu là thiết bị mức `HIGH` thì chuyển sang quy trình **Approval Request** xác thực sinh trắc học như hiện hành.
12. Là một **User**, tôi muốn khi chạm vào thân thẻ của bất kỳ **Connected Device** nào thì mở màn hình/tấm chi tiết thiết bị hiển thị điều khiển đầy đủ (bao gồm thanh trượt nhiệt độ/độ mở rèm với `slider` hoặc nút kích hoạt với `button`) và mục **Thiết lập lịch (`Device Schedule`)**.
13. Là một **User**, tôi muốn tạo mới một **Device Schedule** ngay trong màn hình chi tiết của thiết bị mức `LOW`/`MEDIUM` bằng cách chọn giờ:phút, chế độ lặp (*Một lần* hoặc các ngày trong tuần `T2..CN`) và hành động tương ứng với loại thiết bị (`Bật`/`Tắt` cho `toggle`, giá trị cụ thể cho `slider`, `Kích hoạt` cho `button`).
14. Là một **User**, tôi muốn thiết lập nhiều **Device Schedule** độc lập trên cùng một **Connected Device** (ví dụ 18:30 tự bật đèn và 23:00 tự tắt đèn), xem rõ danh sách lịch của thiết bị đó, bật/tắt nhanh từng lịch hoặc xóa lịch khi không còn dùng.
15. Là một **User**, tôi muốn các **Device Schedule** mức `LOW`/`MEDIUM` sau khi tạo sẽ được lưu và chạy trực tiếp trong hệ thống tự động hóa của Home Assistant thông qua `Home Assistant Bridge`, để lịch vẫn chạy đúng giờ ngay cả khi **Assistant Core** tạm tắt.
16. Là một **User**, tôi muốn khi bấm vào một **Connected Device** mức `HIGH` (khóa cửa, cổng gara, báo động), giao diện hiển thị rõ cảnh báo an ninh vật lý và **không** cho đặt lịch tự chạy tự động, để tránh rủi ro cửa tự mở khi không có người giám sát.
17. Là một **User**, tôi muốn khi bấm vào một **Connected Device** chỉ đọc dạng `sensor`, giao diện hiển thị rõ giá trị và thông số cảm biến mà không hiện biểu mẫu đặt lịch điều khiển không hợp lệ.
18. Là một **Owner**, tôi muốn mọi thao tác tạo, sửa, bật/tắt hoặc xóa **Device Schedule** đều bắt buộc đi qua **Assistant Core** để kiểm định **Access Policy** (không cho **User** tạo hay xóa lịch trên thiết bị ngoài quyền của họ) và ghi **Receipt** kiểm toán bất biến.
19. Là một **Owner** đang dùng Home Assistant với nhiều automation viết tay có sẵn, tôi muốn `Home Assistant Bridge` chỉ đọc, sửa, bật/tắt và xóa các lịch có tiền tố định danh `aegis_sched_`, tuyệt đối không sửa hay xóa nhầm automation có sẵn của tôi.
20. Là một **User** chưa được cấp quyền **Connected Device** nào (0 thiết bị), tôi muốn màn hình Trang chủ vẫn hiển thị gọn đẹp với thẻ **Home Briefing** và thông báo hướng dẫn gọn thay vì màn hình trống hay lỗi, còn tab Thông báo & Phê duyệt và Công việc & Phiên vẫn vận hành bình thường.
21. Là một **User**, tôi muốn toàn bộ giao diện mới tiếp tục giữ bảng màu Midnight Slate Dark + Indigo + Cyan hiện tại (kèm Light Mode đồng bộ), đảm bảo độ tương phản chữ `>= 4.5:1`, vùng chạm `>= 48dp` và không bị cắt chữ khi điện thoại bật cỡ chữ lớn.
22. Là một **User**, tôi muốn khi kéo xuống trên Trang chủ, Công việc & Phiên, Thông báo & Phê duyệt hoặc Cá nhân & Thiết bị đều có thể làm mới dữ liệu đồng bộ từ **Assistant Core**.

## Implementation Decisions

1. **Điều hướng 4 tab + nút `+` Trợ lý ở giữa trên `Companion Device`**:
   - Chuyển cấu trúc điều hướng chính của ứng dụng đồng hành từ 3 `NavigationDestination` sang thanh điều hướng đáy có vết lõm trung tâm (**Notched Bottom App Bar**) gồm 4 mục (`Trang chủ`, `Công việc & Phiên`, `Thông báo & Phê duyệt`, `Cá nhân & Thiết bị`) và 1 nút tròn `+` ở giữa (**Floating Action Button**).
   - Chạm nút `+` chuyển sang màn hình **Assistant** toàn khung (dạng trang trung tâm hoặc chỉ số màn hình riêng trong cùng shell để giữ trọn trạng thái **Session** đang mở và nút quay lại Trang chủ); nhấn giữ nút `+` gọi thẳng luồng kích hoạt giọng nói **Quick-Assist**.
   - Bảo toàn ranh giới 3 lớp kiến trúc: tầng `companion_ui` tuyệt đối không chứa tên nền tảng cầu nối cụ thể (như `Home Assistant`), không chứa `MethodChannel` hay rẽ nhánh hệ điều hành, và giữ nguyên bảng màu ngữ nghĩa Midnight Slate + Indigo + Cyan ở cả Light/Dark Mode.
2. **Thành phần Trang chủ Bento & `Home Briefing`**:
   - **Home Briefing** được tổng hợp thuần ở phía ứng dụng từ dữ liệu thật đã có của **Assistant Core** (`tasks`, `approvals/pending`, `devices/alerts`, `devices/connected`, trạng thái kết nối) kết hợp lịch thiết bị cục bộ nếu **User** đã bật `calendar.read`, không tạo cron gửi thông báo đẩy nền cho **Task** và không gọi mạng ngoài.
   - Lời chào tự chọn theo giờ cục bộ (*Chào buổi sáng*, *Chào buổi chiều*, *Chào buổi tối*) kèm mã/tên **User**.
   - Thanh lọc ngang Trang chủ luôn bắt đầu bằng *Yêu thích* (lưu danh sách `device_id` yêu thích bền vững trong bộ nhớ cục bộ của ứng dụng) và *Tất cả*; tiếp theo là các nhóm `area` không rỗng từ **Connected Device**; các thiết bị có `area` rỗng được phân vào các nhóm loại thiết bị trực quan (*Đèn*, *Điều hòa & Quạt*, *Rèm & Cổng*, *Công tắc*, *An ninh*, *Cảm biến*) dựa trên thuộc tính `domain`/`control_type` tổng quát.
   - Lưới Bento 2 cột hiển thị tối ưu theo độ rộng màn hình (tự mở rộng 3–4 cột trên máy tính bảng/màn hình ngang); nút gạt nhanh trên thẻ `toggle` gọi lệnh trực tiếp, còn chạm thân thẻ mở màn hình chi tiết thiết bị.
3. **Mở rộng hợp đồng Open Device Bridge Protocol cho `Device Schedule`**:
   - Bổ sung cờ khả năng tùy chọn `supports_schedules` (mặc định `false`) vào phản hồi kiểm tra sức khỏe cầu nối (`/health`) và lưu cờ này trên bản ghi **Device Bridge** của **Assistant Core** để hệ thống tự biết cầu nối nào hỗ trợ quản lý lịch.
   - Chuẩn hóa 4 điểm cuối quản lý lịch tùy chọn trên giao diện **Device Bridge** (xác thực cùng khóa cầu nối `bridge_token`):
     - Liệt kê lịch theo thiết bị: `GET /devices/{external_id}/schedules`
     - Tạo hoặc cập nhật lịch: `POST /devices/{external_id}/schedules`
     - Bật/tắt hoặc sửa lịch: `PATCH /devices/{external_id}/schedules/{schedule_id}`
     - Xóa lịch: `DELETE /devices/{external_id}/schedules/{schedule_id}`
   - Lược đồ dữ liệu chuẩn một **Device Schedule** trao đổi qua hợp đồng gồm: `schedule_id`, `device_id`, `label`, `enabled` (`bool`), `time` (`HH:MM`, 24 giờ), `repeat_mode` (`once` | `weekly`), `weekdays` (danh sách `mon`..`sun`, bắt buộc không rỗng khi `weekly`), `action` (`turn_on` | `turn_off` | `set_value` | `trigger`), `value` (tùy chọn, bắt buộc khi `set_value`), và `next_run_hint` (tùy chọn).
4. **Cổng quản trị `Device Schedule` trên `Assistant Core`**:
   - Mở 4 điểm cuối người dùng có xác thực Bearer Token trên **Assistant Core**:
     - `GET /api/v1/devices/connected/{device_id}/schedules`
     - `POST /api/v1/devices/connected/{device_id}/schedules`
     - `PATCH /api/v1/devices/connected/{device_id}/schedules/{schedule_id}`
     - `DELETE /api/v1/devices/connected/{device_id}/schedules/{schedule_id}`
   - Trước khi chuyển tiếp sang **Device Bridge**, **Assistant Core** bắt buộc kiểm định tất định:
     1. **Access Policy**: **User** phải có quyền với `device_id` đích (từ chối `403` + ghi **Receipt** `denied` nếu ngoài phạm vi).
     2. **Loại điều khiển**: từ chối `400` với thiết bị chỉ đọc `sensor` hoặc tham số hành động/giờ/thứ không hợp lệ.
     3. **Chính sách `Risk Tier` `HIGH`**: từ chối `403` với thông điệp tiếng Việt rõ ràng đối với mọi yêu cầu tạo hoặc bật **Device Schedule** trên thiết bị có **Risk Tier** hiệu lực mức `HIGH` (vẫn cho phép xem/xóa nếu có lịch cũ khi mức rủi ro vừa bị **Owner** nâng lên `HIGH`).
     4. **Khả năng cầu nối**: trả `501` hoặc danh sách rỗng kèm `supports_schedules: false` nếu **Device Bridge** không khai báo hỗ trợ lịch.
     5. **Kiểm toán `Receipt`**: ghi **Receipt** bất biến cho mọi thao tác tạo, sửa, bật/tắt, xóa hoặc bị từ chối.
   - Bổ sung cờ `supports_schedules` vào DTO trả về của danh sách **Connected Device** (`GET /api/v1/devices/connected`) để **Companion Device** tự hiển thị hoặc ẩn phần cài lịch theo năng lực thực tế của từng cầu nối.
5. **Triển khai `Device Schedule` trên `Home Assistant Bridge` bằng Home Assistant Automation Config API**:
   - `Home Assistant Bridge` khai báo `supports_schedules: true` và biên dịch **Device Schedule** sang Home Assistant Automation Config API (`/api/config/automation/config/{automation_id}` + `automation.turn_on`/`automation.turn_off`) mà không chỉnh sửa `configuration.yaml`.
   - Mọi lịch do `Aegis` tạo mang mã định danh bắt đầu bằng tiền tố `aegis_sched_`, kèm siêu dữ liệu gọn trong trường `description` (định dạng JSON có cấu trúc ghi `external_id`, `action`, `value`, `repeat_mode`, `weekdays`, `time`, `label`) để `GET /devices/{external_id}/schedules` đọc lại chính xác từ trạng thái thực của Home Assistant mà không cần cơ sở dữ liệu riêng trên cầu nối và tuyệt đối không chạm vào bất kỳ automation viết tay nào khác của **User**.
   - Với `repeat_mode = weekly`: sinh trigger `time` (`at: "HH:MM:00"`) kèm điều kiện `time.weekday` khớp danh sách ngày đã chọn và gọi service thiết bị tương ứng (`light.turn_on`, `climate.set_temperature`, `cover.set_cover_position`...).
   - Với `repeat_mode = once`: sinh trigger `time` (`at: "HH:MM:00"`) gọi service thiết bị và nối tiếp bước tự gọi `automation.turn_off` lên chính bản thân automation đó để chỉ chạy đúng một lần rồi tự tắt.
   - Nếu Home Assistant trả lỗi cấu hình chưa bật `automations.yaml` hoặc từ chối ghi, cầu nối trả lỗi rõ ràng qua HTTP `502`/`503` (được lọc sạch mọi bí mật token) để **Companion Device** hiển thị thân thiện cho **User**.

## Testing Decisions

Các điểm khớp kiểm thử (seams) đều tái sử dụng đúng **3 biên kiểm thử cấp cao sẵn có** của dự án, chỉ kiểm thử hành vi quan sát được ở biên ngoài mà không phụ thuộc chi tiết cài đặt nội bộ:

1. **Biên HTTP API của `Assistant Core`**:
   - Kiểm thử các điểm cuối `/api/v1/devices/connected/{device_id}/schedules` thông qua HTTP client kiểm thử của **Assistant Core** kết hợp với một **Device Bridge** giả lập ở tầng transport (tương tự bộ kiểm thử cầu nối thiết bị hiện có của dự án): xác minh **Access Policy** cô lập giữa các **User**, chặn tạo/bật lịch cho thiết bị `HIGH` và `sensor`, từ chối mềm khi cầu nối không hỗ trợ lịch, và xác minh toàn vẹn chuỗi **Receipt** cho mọi hành động tạo/sửa/xóa/từ chối.
2. **Biên giao thức HTTP của `Home Assistant Bridge` và `Custom Device Bridge SDK`**:
   - Kiểm thử các điểm cuối `/health` (`supports_schedules`) và `/devices/{external_id}/schedules` của `Home Assistant Bridge` với HTTP transport giả lập API Home Assistant (tương tự bộ kiểm thử cầu nối Home Assistant hiện có): xác minh biên dịch đúng payload `weekly` và `once` (tự tắt sau 1 lần), cô lập tuyệt đối theo tiền tố `aegis_sched_` (bỏ qua mọi automation viết tay khác trong HA), bật/tắt/xóa thành công và che bí mật khi HA báo lỗi.
3. **Biên Widget & Transport giả lập của ứng dụng `Companion Device`**:
   - Kiểm thử toàn bộ luồng điều hướng 4 tab + nút `+` ở giữa (chạm mở **Assistant**, nhấn giữ bật giọng nói **Quick-Assist**), **Home Briefing**, thanh lọc ngang (*Yêu thích* / *Tất cả* / `area` / nhóm loại thiết bị), lưới 2 cột Bento, màn hình chi tiết **Connected Device**, tạo/bật-tắt/xóa **Device Schedule** trên thiết bị `LOW`/`MEDIUM`, hiển thị chặn an ninh trên thiết bị `HIGH` và ẩn biểu mẫu lịch trên `sensor` bằng bộ kiểm thử Widget với transport giả lập sẵn có, đồng thời cập nhật các bài test điều hướng cũ và giữ xanh 100% kiểm thử ranh giới kiến trúc 3 lớp.

## Out of Scope

- Tạo bộ lập lịch chạy nền (`Reminder` / cron push notification) cho **Task** trên **Assistant Core** (giữ nguyên định nghĩa **Task** thụ động trong **GLOSSARY.md**).
- Tích hợp nguồn dự báo thời tiết bên ngoài qua Internet / **Web Source** lên thẻ **Home Briefing**.
- Đặt lịch tự động mở khóa/tắt báo động trên **Connected Device** mức `HIGH` hoặc chỉnh sửa `configuration.yaml` của Home Assistant để cài `rest_command`.
- Biểu diễn hay chỉnh sửa các automation phức tạp viết tay sẵn có của **User** trong Home Assistant (nhiều điều kiện cảm biến, kịch bản đa bước không có tiền tố `aegis_sched_`).
- Đổi bảng màu ứng dụng sang tông vàng hổ phách (giữ nguyên bảng màu Midnight Slate Dark + Indigo + Cyan hiện tại kèm Light Mode đồng bộ).

## Further Notes

- Thuật ngữ miền **`Home Briefing`** và **`Device Schedule`** đã được đồng bộ vào từ điển miền của dự án, và quyết định kiến trúc ủy thác **Device Schedule** sang **Device Bridge** + chặn đặt lịch tự chạy ở **Risk Tier** `HIGH` đã được ghi nhận thành ADR `0006`.
- Khi chuyển sang bước chia ticket (`/to-tickets`), có thể tách tự nhiên thành các lát cắt dọc theo thứ tự phụ thuộc: (1) Mở rộng hợp đồng **Open Device Bridge Protocol** + cổng quản trị **Device Schedule** trên **Assistant Core**, (2) Hiện thực quản lý lịch trên `Home Assistant Bridge` qua Home Assistant Automation Config API (`aegis_sched_`), (3) Thiết kế lại khung điều hướng 4 tab + nút `+` Trợ lý + màn hình Trang chủ Bento & **Home Briefing** trên **Companion Device**, và (4) Màn hình chi tiết **Connected Device** + biểu mẫu quản lý **Device Schedule** tích hợp đầu cuối.
