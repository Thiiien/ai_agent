# Personal AI Assistant (`ai_agent`)

Hệ thống trợ lý AI cục bộ quản lý hội thoại, trí nhớ cá nhân, kho tri thức có kiểm soát truy cập và thực thi công cụ an toàn, vận hành qua giao diện lập trình và **Owner Console**.

## Language

### Actors & Access Control

**Owner**:
Chủ thể quản trị tối cao sở hữu hệ thống **Assistant**, có toàn quyền cấu hình, nạp tài liệu chung, thiết lập **Access Policy** và phê duyệt các hành động nhạy cảm.
_Avoid_: Admin, Superuser, Root

**Owner Console**:
Không gian điều hành dành riêng cho **Owner** để giám sát toàn bộ trạng thái hệ thống, quản lý **User**, **Session**, **Memory**, **Task**, **Sandbox**, **Knowledge Base**, **Approval Request**, **Receipt** và kiểm thử **Assistant** dưới tư cách bất kỳ **User** nào.
_Avoid_: Admin UI, Admin panel, Backoffice, Dashboard

**User**:
Chủ thể đã định danh tương tác với **Assistant** qua các **Session** (trong đó **Owner** là **User** mặc định); mỗi **User** có không gian ngữ cảnh riêng và chỉ tiếp cận được tài nguyên nằm trong phạm vi **Access Policy** cho phép.
_Avoid_: Account, Client, Caller

**Access Policy**:
Quy tắc phân định quyền đọc và tra cứu trên **Knowledge Document** (riêng tư của người tạo, chia sẻ giới hạn cho danh sách **User** chỉ định, hoặc công khai cho mọi **User**), luôn được hệ thống lọc tất định trước khi dữ liệu đi vào ngữ cảnh suy luận của **Assistant**.
_Avoid_: Prompt restriction, Model permission, RBAC role tree

### Conversation, Memory & Work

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
Đầu việc cần thực hiện của một **User** (có trạng thái hoàn thành và hạn dự kiến), được lưu trữ thụ động để tra cứu hoặc cập nhật khi tương tác mà không tự phát thông báo đẩy chạy nền.
_Avoid_: Reminder, Todo, Alarm, Cron job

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

### Governance & Trust

**Risk Tier**:
Mức phân loại độ nhạy cảm của một hành động công cụ (`LOW`, `MEDIUM`, `HIGH`), quyết định hành động đó được thực thi tự động hay phải chờ **Approval Request**.
_Avoid_: Permission level, Priority, Severity

**Approval Request**:
Yêu cầu tạm dừng một hành động công cụ có **Risk Tier** mức `HIGH` trong **Session** để chờ quyết định chấp thuận hoặc từ chối tường minh, tự động hủy nếu hết hạn hoặc khi **User** chuyển sang yêu cầu mới.
_Avoid_: Confirmation popup, Lock, Pending job

**Taint Lock**:
Quy tắc cô lập luồng dữ liệu trong một lượt tương tác: khi **Assistant** đã đọc dữ liệu riêng tư từ **Sandbox**, **Memory** hoặc **Knowledge Base** thì không được tự động gửi truy vấn ra **Web Source**, và khi đã nạp nội dung từ **Web Source** thì không được tự động ghi vào kho cục bộ nếu chưa qua **Approval Request**.
_Avoid_: Firewall, Prompt warning, Model self-censorship

**Receipt**:
Bằng chứng kiểm toán bất biến ghi nhận một lần thực thi công cụ, một quyết định trên **Approval Request**, hoặc một lần từ chối truy cập theo **Access Policy** gắn với **User** thực hiện, liên kết nối tiếp để phát hiện mọi sự can thiệp hậu kiểm.
_Avoid_: Log line, Debug trace, Event record