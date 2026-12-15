# 04: Phân vùng Không gian Vector theo Mô hình Nhúng kèm Tự động Đồng bộ Ngầm Dữ liệu Cũ & Quay lui Tức thì

**What to build:** Khi **Owner** giữ nguyên mô hình nhúng mặc định hiện tại, hệ thống tiếp tục dùng đúng phân vùng vector sẵn có mà không thay đổi hay nhúng lại bất kỳ dữ liệu nào. Khi **Owner** nâng cấp cấu hình khởi động sang một mô hình nhúng mới (kể cả khác hẳn số chiều vector), hệ thống tự động mở phân vùng vector riêng theo định danh của mô hình nhúng mới (chấm dứt hoàn toàn lỗi lệch số chiều vector), đồng thời ngay lúc khởi động sẽ tự động chạy ngầm việc đọc toàn bộ các đoạn **Knowledge Document**, **Sandbox Note** và **Learned Knowledge** đã có từ cơ sở dữ liệu quan hệ để nhúng bổ sung vào phân vùng mới mà **Owner** không cần bấm nút thủ công. Trong suốt thời gian đồng bộ ngầm, **User** vẫn hội thoại và tìm kiếm từ khóa không gián đoạn, toàn bộ **Access Policy** được bảo toàn tuyệt đối 100%, **Owner Console** hiển thị rõ tiến độ đồng bộ phân vùng vector, và nếu **Owner** đổi cấu hình quay lại mô hình nhúng cũ thì phân vùng cũ sẵn sàng phục vụ tức thì với `0` lượt nhúng lại.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Với mô hình nhúng mặc định hiện hành (`bge-m3`), hệ thống giữ nguyên tên phân vùng vector lịch sử (`knowledge_base`) để toàn bộ dữ liệu đang vận hành tiếp tục hoạt động tức thì mà không phải nhúng lại.
- [x] Với bất kỳ định danh mô hình nhúng mới nào khác, hệ thống tự động ánh xạ sang tên phân vùng vector chuẩn hóa riêng biệt theo mô hình đó, không bao giờ gây lỗi xung đột số chiều vector với dữ liệu của mô hình cũ.
- [x] Khi ứng dụng khởi động và phát hiện cơ sở dữ liệu quan hệ đang có các đoạn **Knowledge Document** chưa tồn tại trong phân vùng vector của mô hình nhúng hiện hành, một tác vụ nền không chặn cổng HTTP tự động nhúng theo lô toàn bộ các đoạn còn thiếu sang phân vùng mới (và tự dừng gọn khi ứng dụng tắt).
- [x] Trong lúc phân vùng mới chưa đồng bộ xong (hoặc nếu máy chủ nhúng tạm thời gián đoạn), truy vấn tìm kiếm trên **Knowledge Base** không văng lỗi mà tự động trả kết quả an toàn từ chỉ mục từ khóa toàn văn.
- [x] Sau khi tác vụ đồng bộ ngầm hoàn tất trên mô hình nhúng mới, tìm kiếm ngữ nghĩa trả về đúng các đoạn tài liệu cũ theo không gian chiều vector mới và bảo toàn nghiêm ngặt 100% **Access Policy** (`private`, `restricted` theo danh sách **User**, `public`) mà không rò rỉ tài liệu trái quyền.
- [x] Tổng quan trên **Owner Console** hiển thị minh bạch tên phân vùng vector đang kích hoạt cùng trạng thái đồng bộ giữa số đoạn trong cơ sở dữ liệu quan hệ và số vector trong phân vùng hiện hành.
- [x] Khi đổi cấu hình khởi động quay trở lại mô hình nhúng cũ đã từng lập chỉ mục trước đó, hệ thống kết nối lại ngay với phân vùng cũ và phục vụ tìm kiếm tức thì với `0` lượt gọi nhúng lại dữ liệu cũ.
- [x] Toàn bộ vòng đời giữ tương thích mặc định, đổi sang mô hình nhúng khác số chiều tự đồng bộ ngầm bảo toàn **Access Policy**, và quay lui tức thì được kiểm thử tự động qua biên ứng dụng HTTP nội tiến trình.

## Comments

- Đã hoàn tất triển khai và kiểm thử TDD tại `app/rag/ingestor.py`, `app/rag/pipeline.py`, `app/main.py`, `app/api/routes_owner.py`, `ui/index.html`, cùng `tests/test_embedding_collection_autosync.py` trên nhánh tích hợp `feat/seamless-model-upgrade` (commits `d7d58cc` và `9bffe24`).
