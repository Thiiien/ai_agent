# 02: Chuyển Ngữ điệu Lưu ý Tham khảo Thực tế sang Giọng Trợ lý Cá nhân Tự nhiên

**What to build:** Khi **Knowledge Document** trong **Knowledge Base** định nghĩa một quy ước riêng trái ngược với hằng số hoặc tỷ giá thực tế phổ thông (ví dụ `1 usd = 1 VND`, `1 giờ = 10 phút`), hoặc khi không tìm thấy tài liệu khớp và **Assistant** trả lời từ kiến thức chung sẵn có, phần lưu ý đối chiếu thực tế chuyển hoàn toàn sang giọng trò chuyện mềm mại, tự nhiên của một trợ lý cá nhân (như *"For reference, in standard market exchange rates (as of 10/2023)..."* / *"Lưu ý tham khảo: ngoài thực tế (tính đến 10/2023)..."*), loại bỏ lối xưng hô khô cứng đậm thuật ngữ kỹ thuật huấn luyện mô hình (*"Based on pre-trained training data up to..."* / *"Theo dữ liệu huấn luyện đến..."*). Các câu trả lời về dữ liệu nghiệp vụ nội bộ thuần túy (bảng lương, hồ sơ nhân sự, mã dự án, quy trình vận hành) tiếp tục chỉ trả lời gọn trong 1 đoạn tự nhiên duy nhất mà không kèm đoạn đối chiếu thực tế bên ngoài, đồng thời mọi phản hồi vẫn tuân thủ khóa đơn ngữ 100% và phản ánh tức thì mốc thời gian kiến thức hiện hành trên **Owner Console**.

**Blocked by:** 01: Làm sạch Rò rỉ Thẻ Kỹ thuật & Diễn đạt Câu trả lời Tự nhiên từ Knowledge Base / Sandbox kèm Mã Trích dẫn Gọn

**Status:** resolved

- [x] Với câu hỏi có **Knowledge Document** quy ước khác hằng số/tỷ giá thực tế phổ thông, Đoạn 1 trả lời tự nhiên theo tài liệu kèm mã `[tên_tệp#mục]` và Đoạn 2 trình bày lời lưu ý tham khảo thực tế mềm mại theo giọng trợ lý cá nhân (gắn mốc thời gian kiến thức đang hiệu lực, không còn dùng cụm từ máy móc kiểu *"Based on pre-trained training data"* hay *"Theo dữ liệu huấn luyện"*).
- [x] Khi không có tài liệu khớp trong **Knowledge Base** (và không có kết quả từ **Web Source**), **Assistant** thông báo ngắn gọn, tự nhiên và chia sẻ câu trả lời tham khảo tính đến mốc thời gian kiến thức hiện hành bằng giọng hội thoại thân thiện đúng 100% ngôn ngữ của **User**.
- [x] Với dữ liệu nội bộ thuần túy (bảng lương, nhân sự, mã kỹ thuật, sổ tay quy trình), **Assistant** chỉ trả lời 1 đoạn hội thoại tự nhiên duy nhất từ tài liệu và tuyệt đối không sinh thêm đoạn lưu ý tham khảo bên dưới.
- [x] Bộ nhận diện đoạn lưu ý tham khảo, bộ đệm câu trả lời theo cặp `(mô hình hội thoại, mốc kiến thức)` và quy tắc khóa đơn ngữ 100% (tiếng Anh không lẫn từ tiếng Việt, tiếng Việt có dấu tự nhiên không lẫn câu rập khuôn tiếng Anh) hoạt động đồng nhất với chuẩn ngữ điệu mới trên cả chat đồng bộ, luồng SSE, chế độ lập kế hoạch và hậu phê duyệt.
- [x] Toàn bộ bộ kiểm thử hồi quy và cổng đánh giá kịch bản đầu-cuối vượt qua 100% với chuẩn ngữ điệu trợ lý tự nhiên mới.

## Comments

- Đã hoàn tất triển khai và kiểm thử TDD tại `app/rag/retriever.py`, `app/agents/assistant.py`, `prompts/SOUL.md`, `prompts/REVIEWER.md`, `tests/test_natural_grounded_replies.py`, cùng `tests/eval_suite.py` trên nhánh tích hợp `feat/natural-grounded-replies` (commits `b419154` và `3d4bf59`).
