# Aegis — Personal AI Assistant

Hệ thống trợ lý AI cá nhân (`Aegis`) quản lý hội thoại, trí nhớ, kho tri thức có kiểm soát truy cập, ứng dụng đồng hành trên thiết bị di động và các cầu nối thiết bị mở rộng an toàn, vận hành qua **Assistant Core**, **Companion Device**, giao diện lập trình và **Owner Console**.

## Language

### Actors & Access Control

**Owner**:
Chủ thể quản trị tối cao sở hữu hệ thống **Assistant**, có toàn quyền cấu hình **Assistant Core**, nạp tài liệu chung, gắn kết các **Device Bridge**, thiết lập **Access Policy** và phê duyệt các hành động nhạy cảm.
_Avoid_: Admin, Superuser, Root

**Owner Console**:
Không gian điều hành dành riêng cho **Owner** để giám sát toàn bộ trạng thái **Assistant Core**, quản lý **User**, **Companion Device**, **Device Bridge**, **Connected Device**, **Session**, **Memory**, **Task**, **Scheduled Routine**, **Sandbox**, **Knowledge Base**, **Approval Request**, **Receipt** và kiểm thử **Assistant** dưới tư cách bất kỳ **User** nào.
_Avoid_: Admin UI, Admin panel, Backoffice, Dashboard

**User**:
Chủ thể đã định danh tương tác với **Assistant** qua các **Session** và **Companion Device** của riêng mình (trong đó **Owner** là **User** mặc định); mỗi **User** có không gian dữ liệu cá nhân cô lập và chỉ tiếp cận được tài liệu hoặc **Connected Device** nằm trong phạm vi **Access Policy** cho phép.
_Avoid_: Account, Client, Caller

**Access Policy**:
Quy tắc phân định quyền của từng **User** khi đọc **Knowledge Document** (riêng tư, chia sẻ giới hạn theo danh sách **User**, hoặc công khai) và khi xem hoặc điều khiển các **Connected Device**, luôn được **Assistant Core** kiểm định tất định ngoài tầng suy luận của **Assistant**.
_Avoid_: Prompt restriction, Model permission, RBAC role tree

### Conversation, Memory & Work

**Assistant Core**:
Dịch vụ nhân trung tâm điều phối suy luận của **Assistant**, quản lý **Session**, **Memory**, **Task**, **Scheduled Routine**, **Sandbox**, **Knowledge Base**, **External Connector**, cưỡng chế **Access Policy**, **Risk Tier**, **Approval Request**, **Taint Lock**, ghi sổ cái **Receipt** và kết nối với các **Companion Device** cùng các **Device Bridge** mở rộng.
_Avoid_: Home Brain, Smart home server, Cloud relay

**Assistant**:
Tác tử trợ lý trung tâm tiếp nhận yêu cầu của **User** trong một **Session**, kết hợp **Memory**, **Knowledge Base** và công cụ để phản hồi trong phạm vi **Access Policy**.
_Avoid_: Bot, Model, LLM

**Session**:
Một mạch hội thoại liên tục của một **User** với **Assistant**, lưu giữ lịch sử trao đổi và tóm tắt ngữ cảnh làm việc hiện hành.
_Avoid_: Thread, Chat room, Conversation log

**Memory**:
Thông tin cá nhân hóa bền vững gắn với từng **User** xuyên qua các **Session** (gồm hồ sơ cốt lõi, sở thích, quy tắc làm việc và sự kiện đáng nhớ), tách biệt với tài liệu tham khảo trong **Knowledge Base**.
_Avoid_: Knowledge, RAG data, Chat history

**Task**:
Đầu việc cần thực hiện của một **User** (có trạng thái hoàn thành và hạn dự kiến), được lưu trữ thụ động để tra cứu hoặc cập nhật khi tương tác mà bản thân nó không tự động kích hoạt chạy nền (việc chạy chủ động theo lịch được khai báo tường minh bằng **Scheduled Routine**).
_Avoid_: Reminder, Todo, Alarm, Cron job

**Home Briefing**:
Bản tổng hợp nhắc nhở theo yêu cầu hiển thị trên trang chủ **Companion Device** cho một **User**, kết hợp các **Task** sắp đến hạn, **Approval Request** đang chờ, cảnh báo **Device Bridge**, thông số **Connected Device** và tùy chọn ngữ cảnh thời tiết ngoài trời chỉ-đọc, tách biệt với các bản tin chạy theo lịch như **Morning Digest**.
_Avoid_: Push reminder, Cron digest, Static widget

**Scheduled Routine**:
Tác vụ tự động theo lịch biểu (`cron`, định kỳ hoặc một lần) gắn với một **User** và được **Assistant Core** chủ động thực thi trong ngữ cảnh cô lập theo **Access Policy**, **Risk Tier**, khung giờ yên tĩnh và ghi sổ cái **Receipt**, tách biệt với **Device Schedule** do **Device Bridge** vận hành cho thiết bị vật lý.
_Avoid_: Background task, Cron job, Auto-reminder, Device schedule

**Morning Digest**:
Một dạng **Scheduled Routine** tổng hợp bản tin buổi sáng cho **User** (kết hợp thời tiết, trạng thái **Connected Device** dùng chung, tin tức công khai từ **Web Source** dưới **Taint Lock**, tùy chọn dữ liệu từ **External Connector**, và chỉ đưa các **Task** hoặc **Home Briefing** cá nhân vào lời đọc trên **Voice Station** khi có sự cho phép tường minh).
_Avoid_: Morning alarm, Daily broadcast, Shared personal readout

### Files & Knowledge

**Sandbox**:
Phân vùng tệp tin làm việc được cô lập riêng cho từng **User**, giới hạn phạm vi mà **Assistant** được phép đọc, ghi hoặc xóa tệp trực tiếp khi phục vụ **User** đó.
_Avoid_: Temp folder, Workspace root, Shared drive

**Sandbox Note**:
Tệp tin làm việc nằm trong **Sandbox** của một **User**, mặc định mang **Access Policy** riêng tư cho **User** đó và được tự động đồng bộ vào **Knowledge Base** khi tạo, sửa hoặc xóa.
_Avoid_: Raw file, Scratch file

**Knowledge Document**:
Đơn vị tài liệu tham khảo gắn kèm **Access Policy** để phục vụ tra cứu ngữ nghĩa và trích dẫn nguồn, bao gồm tư liệu chỉ-đọc nạp từ bên ngoài, các **Sandbox Note** đồng bộ tự động và các bản **Learned Knowledge**.
_Avoid_: Memory, Prompt file

**Learned Knowledge**:
Một **Knowledge Document** được **Assistant** tổng hợp và lưu lại theo yêu cầu tường minh từ nội dung được dạy trong **Session** hoặc từ kết quả tra cứu **Web Source**, luôn gắn kèm nguồn gốc, thời điểm thu nạp và **Access Policy**.
_Avoid_: Fine-tuned weight, Auto-scraped dump, Unverified memory

**Web Source**:
Nguồn thông tin bên ngoài không gian lưu trữ cục bộ được **Assistant** truy xuất trực tuyến khi **Owner** bật cho phép, luôn được đối xử như dữ liệu không tin cậy và chịu sự kiểm soát của **Taint Lock**.
_Avoid_: Trusted website, Live internet, Raw HTML

**Knowledge Base**:
Tập hợp các **Knowledge Document** đã được lập chỉ mục để **Assistant** tra cứu có trích dẫn trong phạm vi **Access Policy** của **User** đang gọi.
_Avoid_: Vector DB, Chroma, Knowledge graph

### Devices & External Integrations

**Companion Device**:
Thiết bị cá nhân (như điện thoại thông minh) được ghép nối định danh với một **User** duy nhất, vừa là kênh giao tiếp trực tiếp với **Assistant** vừa là cầu nối thực thi các **Device Action** cục bộ trên ứng dụng và dữ liệu của chính thiết bị đó.
_Avoid_: Edge server, Shared terminal, Anonymous handset

**Device Action**:
Thao tác do **Companion Device** thực thi trực tiếp trên các năng lực hoặc ứng dụng cài đặt sẵn trên máy của **User** (như thông báo, lịch, danh bạ, báo thức, cuộc gọi, tin nhắn hoặc mở ứng dụng), hoàn toàn cô lập theo **User** sở hữu thiết bị và chịu sự chi phối của **Risk Tier**, **Approval Request** cùng **Taint Lock**.
_Avoid_: Server tool, Cross-user remote control, Unaudited background hook

**Device Bridge**:
Mô-đun hoặc dịch vụ cầu nối độc lập cắm rời vào **Assistant Core** theo một hợp đồng giao tiếp chuẩn để tích hợp các hệ sinh thái thiết bị bên ngoài (như cầu nối Home Assistant hoặc cầu nối cho thiết bị phần cứng tự phát triển), hoàn toàn tách biệt khỏi mã nguồn nhân trợ lý.
_Avoid_: Smart Home Hub, Hardcoded IoT driver, Monolithic plugin

**Connected Device**:
Một thiết bị vật lý, cảm biến hoặc cơ cấu chức năng bên ngoài được công bố thông qua một **Device Bridge**, được phân quyền truy cập theo **Access Policy** và phân loại mức độ nhạy cảm theo **Risk Tier**.
_Avoid_: Home Entity, Raw topic, Unprotected actuator

**Device Schedule**:
Lịch hẹn tự động thực thi một thao tác điều khiển theo khung giờ và chu kỳ lặp trên một **Connected Device** có **Risk Tier** mức `LOW` hoặc `MEDIUM`, do **Device Bridge** quản lý bền vững ở hệ sinh thái đích dưới sự kiểm định **Access Policy** và ghi sổ cái **Receipt** của **Assistant Core**.
_Avoid_: Task reminder, Raw YAML automation, Unaudited cron job

**Device Onboarding**:
Quy trình phát hiện và kết nối thiết bị mới (qua mạng Wi-Fi cục bộ hoặc Bluetooth LE) do **Owner** khởi xướng và ủy thác thực thi theo từng bước sang một **Device Bridge** phù hợp qua `discovery_hints`, được **Assistant Core** kiểm soát quyền dành riêng cho **Owner**, ghi sổ cái **Receipt** và tự động đồng bộ danh mục **Connected Device** (cùng phạm vi **Access Policy**) ngay khi hoàn tất.
_Avoid_: Auto-pairing daemon, Raw Config Flow proxy, Hardcoded vendor wizard

**Home Node**:
Thiết bị phần cứng dạng máy tính đặt cố định tại nhà vận hành đồng bộ **Assistant Core**, **Home Assistant**, các **Device Bridge** cùng dịch vụ suy luận và giọng nói cục bộ liên tục 24/7 để phục vụ cả **Companion Device** lẫn các **Voice Station** trong nhà.
_Avoid_: Smart hub box, Windows dev PC, Cloud gateway

**Desktop Node**:
Tiến trình tác tử cài đặt trên máy tính cá nhân do **Owner** sở hữu (Windows, macOS hoặc Linux) chủ động mở kết nối WebSocket đi ra tới **Assistant Core** bằng thông tin xác thực gắn riêng cho từng máy (được cấp sau khi đổi mã ghép nối dùng một lần có hạn dùng), dùng để chuyển tiếp an toàn tập công cụ điều khiển giao diện đồ họa cục bộ qua `agent-desktop` dưới sự kiểm soát của danh sách ứng dụng cho phép tùy chọn (`app allowlist` — để trống khi **Owner** cấp toàn quyền điều khiển mọi ứng dụng trên PC), **Taint Lock**, **Approval Request** mức `HIGH` **Risk Tier**, công tắc ngắt khẩn cấp từ xa và sổ cái **Receipt**.
_Avoid_: Remote desktop agent, RDP server, VNC daemon, Unpaired local MCP

**Voice Station**:
Điểm thu âm và phát loa đặt trực tiếp trong không gian sinh hoạt của ngôi nhà (tích hợp trên **Home Node** hoặc mở rộng đa phòng qua **Home Assistant**), kích hoạt bằng tên đánh thức do **Owner** cấu hình tại **Owner Console** và mặc định vận hành trong phạm vi không gian chung tách biệt với **Companion Device** cá nhân.
_Avoid_: Smart speaker bot, Always-recording mic, Shared companion device

**Proactive Announcement**:
Phản hồi bằng giọng nói do **Assistant** chủ động phát ra **Voice Station** khi sự kiện hiện diện hoặc cảm biến từ **Connected Device** vượt qua bộ lọc quy tắc tất định (chuyển trạng thái hiện diện, thời gian giãn cách chống lặp và khung giờ yên tĩnh) trong đúng giới hạn **Access Policy** và quyền riêng tư của không gian chung.
_Avoid_: Sensor spam TTS, Unfiltered LLM alert, Push notification

**External Connector**:
Kênh tích hợp ủy quyền gắn với từng **User** để kết nối **Assistant Core** với dịch vụ dữ liệu cá nhân bên ngoài (như lịch, đầu việc hoặc hộp thư) theo phạm vi quyền tối thiểu, luôn chịu sự kiểm soát của **Access Policy**, **Taint Lock**, **Risk Tier** và ghi sổ cái **Receipt**.
_Avoid_: Third-party plugin, Raw API key, Shared cloud account

### Governance & Trust

**Risk Tier**:
Mức phân loại độ nhạy cảm của một hành động công cụ, **Device Action** hoặc lệnh điều khiển **Connected Device** (`LOW`, `MEDIUM`, `HIGH`), quyết định hành động đó được thực thi tự động hay phải chờ **Approval Request**.
_Avoid_: Permission level, Priority, Severity

**Approval Request**:
Yêu cầu tạm dừng một hành động có **Risk Tier** mức `HIGH` trong **Session** (như xóa dữ liệu, gửi thông điệp thật ra bên ngoài từ **Companion Device**, hoặc thao tác an ninh vật lý trên **Connected Device**) để chờ quyết định chấp thuận tường minh của **User**, tự động hủy nếu hết hạn hoặc khi **User** chuyển sang yêu cầu mới.
_Avoid_: Confirmation popup, Lock, Pending job

**Taint Lock**:
Quy tắc cô lập luồng dữ liệu trong một lượt tương tác: khi **Assistant** đã đọc dữ liệu riêng tư từ **Sandbox**, **Memory**, **Knowledge Base** hoặc **Companion Device** thì không được tự động gửi truy vấn ra **Web Source**; ngược lại, khi vừa nạp nội dung không tin cậy từ **Web Source** hoặc thông báo/tin nhắn bên ngoài trên **Companion Device** thì không được tự động ghi vào kho cục bộ, gửi thông điệp ra ngoài hay điều khiển **Connected Device** nếu chưa qua **Approval Request**.
_Avoid_: Firewall, Prompt warning, Model self-censorship

**Receipt**:
Bằng chứng kiểm toán bất biến ghi nhận một lần thực thi công cụ, **Device Action**, lệnh hoặc sự kiện trên **Connected Device**, quyết định trên **Approval Request**, thay đổi quản trị trên **Experience Library** hoặc **Harness Proposal**, hoặc một lần từ chối theo **Access Policy** gắn với **User** (và **Companion Device** hoặc **Device Bridge** liên quan), liên kết nối tiếp để phát hiện mọi sự can thiệp hậu kiểm.
_Avoid_: Log line, Debug trace, Event record

**Experience Library**:
Kho bài học vận hành cấp hệ thống (`cue / lesson / evidence`) thuộc quyền quản trị của **Owner**, ghi nhận các lỗi hoặc từ chối công cụ không mang tính nhất thời dưới trạng thái chờ duyệt (`pending`) trước khi được **Owner** phê duyệt sang `active` để tiêm có giới hạn vào ngữ cảnh suy luận của **Assistant**; hoàn toàn tách biệt với **Memory** cá nhân theo từng **User**, tài liệu tham khảo trong **Knowledge Base** / **Learned Knowledge** và sổ cái kiểm toán **Receipt**.
_Avoid_: Agent memory, Learned knowledge, Error log, Auto-prompt cache

**Harness Surface**:
Tập các tệp hướng dẫn dạng Markdown có cấu trúc kiểm soát (prompt hệ thống và hướng dẫn sử dụng công cụ của **Assistant**) được phép tinh chỉnh bởi luồng tối ưu hóa, tách biệt hoàn toàn với mã nguồn Python và các rào chắn an toàn tất định của **Assistant Core** (**Access Policy**, **Risk Tier**, **Approval Request**, **Taint Lock**, **Receipt**).
_Avoid_: Source code patch, Policy override, Runtime hack

**Harness Proposal**:
Bản đề xuất chỉnh sửa có thể kiểm định và hoàn tác trên **Harness Surface** kèm kết quả đánh giá ngoại tuyến (`k=1`), luôn giữ ở trạng thái chờ duyệt và chỉ được áp dụng khi **Owner** trực tiếp phê duyệt có ghi sổ cái **Receipt**.
_Avoid_: Auto-deploy prompt, Unreviewed self-edit, Live hotfix
