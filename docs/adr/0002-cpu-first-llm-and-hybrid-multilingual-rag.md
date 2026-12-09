# CPU-First Local LLM Sizing and Multilingual Hybrid Retrieval

Máy triển khai thực tế sử dụng CPU **Intel Core i7-6700 (32 GB RAM, không có GPU rời)** với tài liệu cá nhân song ngữ Việt–Anh. Thay vì giữ cấu hình mẫu của khóa học (`hermes3:8b`/`qwen2.5:7b` với `num_ctx = 16384`, tự động chạy đồ thị 3 tác tử và dùng embedding tiếng Anh mặc định `all-MiniLM-L6-v2` của ChromaDB), chúng tôi chọn mặc định model gọi hàm **`qwen2.5:3b`** với `num_ctx = 8192`, nén ngữ cảnh cuốn chiếu ở ngưỡng **3.500 tokens (8–10 lượt)**, ưu tiên **Agent đơn (`fast`)** trong chế độ `auto`, và dùng **Hybrid Search** kết hợp vector đa ngôn ngữ **`bge-m3` gọi qua cổng `/v1/embeddings` của Ollama** (khởi tạo ChromaDB với `embedding_function=None` để không kéo `onnxruntime`/PyTorch vào tiến trình Python) cùng chỉ mục từ khóa chính xác trên SQLite FTS5.

## Considered Options

- **Model 7B–8B với `num_ctx = 16384`, ngưỡng nén 10.000 tokens và tự động kích hoạt 3 tác tử (`Planner -> Executor -> Reviewer`)**: Bị loại bỏ làm mặc định vì trên CPU i7-6700, 3–5 vòng suy luận nối tiếp với ngữ cảnh lớn gây độ trễ tính bằng phút mỗi lượt chat (vượt ngưỡng timeout 120 giây). Ngoài ra, ngưỡng nén 10.000 tokens vượt quá cửa sổ 8K sẽ làm Ollama âm thầm cắt mất định nghĩa Tool Schema ở đầu prompt.
- **Embedding mặc định `all-MiniLM-L6-v2` đi kèm ChromaDB**: Bị loại bỏ vì chỉ được huấn luyện cho tiếng Anh, làm suy giảm nghiêm trọng khả năng tìm kiếm ngữ nghĩa trên ghi chú tiếng Việt và không bắt chính xác mã định danh kỹ thuật nếu thiếu lớp FTS5 đi kèm.
