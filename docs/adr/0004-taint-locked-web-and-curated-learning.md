# Taint-Locked Web Lookup and Curated Learned Knowledge

Để bổ sung tri thức sau mốc huấn luyện `10/2023` và khả năng tích lũy tri thức mới ngoài luồng upload tệp thủ công mà không đánh mất an toàn của **Sandbox** trên máy thuần CPU, chúng tôi quyết định: (1) trang bị cặp công cụ tra cứu **Web Source** (`web_search`, `fetch_webpage` dùng `https://` chống SSRF cấp DNS và lọc bỏ HTML/CSS ẩn, mặc định tắt `ENABLE_WEB_SEARCH=false` và điều khiển bền vững từ **Owner Console**); (2) cưỡng chế **Taint Lock** tất định trong `RiskGateMiddleware` để bẻ gãy bộ ba *Lethal Trifecta* (nâng lên `Risk Tier = HIGH` yêu cầu **Approval Request** nếu gọi ra **Web Source** sau khi đã đọc dữ liệu nội bộ, hoặc nếu ghi vào kho cục bộ sau khi vừa nạp nội dung không tin cậy từ **Web Source**); và (3) thu nạp tri thức mới qua công cụ tường minh `learn_knowledge_note` thành tệp Markdown **Learned Knowledge** có truy vết nguồn (cô lập `private` trong **Sandbox** cho **User** thường, và chỉ **Owner** qua **Approval Request** mức `HIGH` mới được ghi vào **Knowledge Base** dùng chung `public`/`restricted`).

## Considered Options

- **Tự huấn luyện cập nhật trọng số liên tục lúc đang chạy (*Online Continual Fine-Tuning*)**: Bị loại bỏ vì bất khả thi trên phần cứng thuần CPU, gây quên thảm khốc (*catastrophic forgetting*) làm gãy kỹ năng gọi `@tool` của mô hình `3B` và làm rò rỉ dữ liệu riêng giữa các **User** dùng chung trọng số mô hình.
- **Mở công cụ lướt Web tự do và tự động lưu ngầm mọi kết quả tìm kiếm/trò chuyện vào `Knowledge Base`**: Bị loại bỏ vì tạo lỗ hổng *Indirect Prompt Injection* cho phép trang web độc hại tuồn bí mật từ **Sandbox** ra ngoài qua tham số URL hoặc đầu độc kho vector dùng chung bằng dữ liệu rác.
- **Khóa hoàn toàn khả năng tra cứu trực tuyến của `Assistant`, chỉ dùng script thu thập RSS/URL cố định**: Bị loại bỏ vì không giải quyết được các câu hỏi tra cứu đột xuất ngoài danh sách nguồn định trước của người dùng.

## Consequences

- Khi `ENABLE_WEB_SEARCH=false` (mặc định), hai công cụ `web_search` và `fetch_webpage` không được gắn vào danh sách công cụ gửi cho LLM (tiết kiệm cửa sổ ngữ cảnh `8K` trên CPU và giữ nguyên chế độ offline 100%); ngay khi **Owner** bật trên **Owner Console**, chính sách được lưu vào bảng `system_settings` kèm biên nhận **Receipt** `owner.admin.v1` và có hiệu lực tức thì ở lượt chat kế tiếp.
- Mọi bản **Learned Knowledge** dùng chung xuất hiện trực tiếp trong danh sách **Knowledge Base** trên **Owner Console**, cho phép **Owner** kiểm tra nguồn gốc, chỉnh sửa **Access Policy** hoặc thu hồi/xóa bất cứ lúc nào (tự động kích hoạt `kb_fingerprint` làm mới các **Session** đang mở).
- Đi kèm bộ lọc tất định `Secret & Connection-String Guard` (`app/security/secret_guard.py`): tự che mật khẩu trong URI kết nối Database / API key ngay tại cổng vào chat trước khi lưu phiên SQLite và khóa cứng không cho gửi ra **Web Source** hay ghi vào **Memory** / **Knowledge Base**, giữ vững nguyên tắc Zero-Trust không bao giờ thực thi SQL qua connection string động từ khung chat.

