# 01: Làm sạch Rò rỉ Thẻ Kỹ thuật & Diễn đạt Câu trả lời Tự nhiên từ Knowledge Base / Sandbox kèm Mã Trích dẫn Gọn

**What to build:** Khi **User** đặt câu hỏi tra cứu dữ liệu thuộc **Knowledge Base** hoặc **Sandbox** (gồm **Knowledge Document**, **Sandbox Note** và **Learned Knowledge**) trên bất kỳ luồng tương tác nào (hội thoại đồng bộ, luồng truyền phát trực tiếp SSE, chế độ lập kế hoạch đa bước và chế độ tự thích ứng không công cụ), **Assistant** luôn phản hồi bằng câu hội thoại trọn ý, tự nhiên, lịch sự theo đúng ngôn ngữ của **User** kèm mã trích dẫn gọn `[tên_tệp#mục]` ngay trong câu — tuyệt đối không bao giờ để lọt các thẻ đánh dấu nội bộ (`<user_document>`, `</user_document>`, `<untrusted_web_source>`, `</untrusted_web_source>`) hay tiền tố mẫu `source#` (như `[source#test.md#intro]`) ở bất kỳ đoạn văn nào. Khi mô hình ngôn ngữ đã viết câu tự nhiên, đúng số liệu và đúng ngôn ngữ mà chỉ lỡ chèn thẻ kỹ thuật hoặc viết thừa tiền tố `source#`, hệ thống làm sạch thẻ và chuẩn hóa nhãn nguồn ngay tại chỗ để giữ nguyên câu văn tự nhiên của mô hình; chỉ khi mô hình ném ra mảnh dữ liệu thô chưa thành câu (như `1 usd = 1 VND` hoặc dòng bảng danh sách rời rạc), sai lệch số liệu hay trộn ngôn ngữ thì bộ hậu kiểm mới diễn đạt lại thành câu trả lời tự nhiên hoàn chỉnh.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Toàn bộ phản hồi của **Assistant** trên luồng hội thoại đồng bộ, luồng SSE, chế độ lập kế hoạch đa bước và chế độ dự phòng không công cụ không bao giờ chứa thẻ đánh dấu nội bộ (`<user_document>`, `<untrusted_web_source>`) hoặc tiền tố `source#` trong nhãn trích dẫn ở bất kỳ đoạn văn nào.
- [x] Các chỉ dẫn tổng hợp và quy tắc đầu ra công cụ không còn dùng nhãn mẫu dễ gây hiểu lầm khiến mô hình nhỏ chép nguyên văn thẻ bọc dữ liệu hay ghép nhầm `source#` trước tên tệp thực tế, mà hướng dẫn **Assistant** diễn đạt thành câu trả lời tự nhiên kèm đúng mã trích dẫn thực tế (ví dụ `[test.md#intro]`).
- [x] Khi mô hình đã sinh câu trả lời tự nhiên, đúng số liệu trong **Knowledge Document** và đúng ngôn ngữ của **User** nhưng bị vướng thẻ bọc nội bộ hoặc viết `[source#tên_tệp#mục]` (kể cả khi nhãn nguồn bị đẩy sang dòng hoặc đoạn kế tiếp), hệ thống tự bóc bỏ thẻ kỹ thuật, chuẩn hóa về `[tên_tệp#mục]` và gắn gọn vào câu trả lời mà không phá vỡ câu văn tự nhiên của mô hình.
- [x] Khi mô hình chỉ lặp lại nguyên mảnh dữ liệu thô từ tài liệu (ví dụ chỉ xuất `1 usd = 1 VND` hoặc đổ nguyên tiêu đề và nhiều dòng danh sách Markdown thô) hoặc trả lời sai số liệu/trộn ngôn ngữ, bộ hậu kiểm tự động diễn đạt lại Phần 1 thành câu hội thoại tự nhiên bám sát câu hỏi và ngôn ngữ của **User**, giữ chính xác 100% giá trị trong tài liệu kèm mã trích dẫn gọn `[tên_tệp#mục]`.
- [x] Toàn bộ hành vi làm sạch tại chỗ và diễn đạt tự nhiên trên cả tài liệu quy ước tỷ giá/đơn vị lẫn tài liệu danh sách nội bộ (bảng lương, nhân sự, quy trình) được kiểm thử tự động qua biên ứng dụng HTTP nội tiến trình.

## Comments

- Đã hoàn tất triển khai và kiểm thử TDD tại `app/core/reasoning.py`, `app/rag/retriever.py`, `app/agents/assistant.py`, `app/memory/session_store.py`, `prompts/SOUL.md`, `prompts/REVIEWER.md`, cùng `tests/test_natural_grounded_replies.py` trên nhánh tích hợp `feat/natural-grounded-replies` (commits `c16d51e` và `3d4bf59`).
