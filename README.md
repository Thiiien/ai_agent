# `ai_agent` — Personal AI Assistant + Owner Console (Local LLM + Hybrid RAG + Pre-LLM ACL)

Backend API trợ lý AI cá nhân chạy cục bộ đi kèm **Owner Console** tại `/ui` (FastAPI + Microsoft Agent Framework v1.26 + Ollama + SQLite WAL/FTS5 + ChromaDB), hỗ trợ:
- **CPU-First Local AI**: Mặc định tối ưu tốc độ cho máy thuần CPU với `qwen2.5:3b` (`num_ctx = 4096`, `num_predict = 512`), bộ đệm câu trả lời gắn với `kb_fingerprint` (`< 50 ms` khi tài liệu chưa đổi) và model embedding đa ngôn ngữ `bge-m3` qua cổng `/v1` của Ollama (xem [ADR 0002](docs/adr/0002-cpu-first-llm-and-hybrid-multilingual-rag.md)).
- **Phân quyền tất định trước LLM (`Access Policy`)**: Cô lập `Session`, `Memory`, `Task` và `Sandbox` theo từng `User` (`owner` mặc định trên localhost), lọc cứng quyền đọc tài liệu (`private` | `restricted` | `public`) ở tầng dữ liệu trước khi chạm tới LLM (xem [ADR 0001](docs/adr/0001-pre-llm-access-control-and-user-seam.md)).
- **3-Tier Memory & Nén ngữ cảnh cuốn chiếu**: `Profile` cố định + `Episodic Facts` (SQLite FTS5) + `RollingContextMiddleware` tự nén lịch sử ở ngưỡng `2.200 tokens / 16 messages`.
- **Đường ống RAG 4 khớp cắm-rút (`Parent-Child` + `Pluggable Reranker`) & Tự học có kiểm soát (`Learned Knowledge` + `Web Source`)**: Cắt tài liệu `Parent-Child` tự bảo toàn tiêu đề phân cấp và tiêu đề cột bảng biểu (`.md`/`.csv`), kết hợp ChromaDB Vector + SQLite FTS5 (`RRF`) với cổng `Reranker` cắm-rút (CPU `heuristic` `< 2 ms` → GPU `cross_encoder` `/v1/rerank` theo [ADR 0005](docs/adr/0005-modular-four-slot-rag-pipeline.md)), tự làm mới giữa phiên (`kb_fingerprint`), hỗ trợ tra cứu Web trực tuyến chống SSRF có khóa luồng **Taint Lock** và thu nạp **Learned Knowledge** theo [ADR 0004](docs/adr/0004-taint-locked-web-and-curated-learning.md).
- **Quản trị tin cậy & Owner Console (`/ui`)**: Đồ thị `Planner → Executor (≤ 4 bước) → Reviewer`, cổng phê duyệt HITL 3 mức tự giải phóng phiên, sổ cái biên nhận mật mã `RFC 8785 JCS + Ed25519` (`audit_receipts.jsonl`), và giao diện điều hành **Owner Console** cho phép **Owner** đăng nhập, quản lý `User` động, kiểm soát Model/Session/Knowledge/Database và chat kiểm thử dưới tư cách bất kỳ `User` nào (xem [ADR 0003](docs/adr/0003-owner-console-dynamic-auth-and-impersonation.md)).

Tài liệu thiết kế, vận hành & lộ trình mở rộng về sau: [Hồ sơ Kiến trúc & Lộ trình Nâng cấp (`docs/TECHNICAL_ARCHITECTURE.md`)](docs/TECHNICAL_ARCHITECTURE.md) · [Cẩm nang Tích hợp API & MCP (`docs/INTEGRATION_AND_MCP_GUIDE.md`)](docs/INTEGRATION_AND_MCP_GUIDE.md) · [Cẩm nang Triển khai Máy chủ (Linux / Windows Service + IIS) & Nâng cấp GPU (`docs/GPU_UPGRADE_AND_MODEL_GUIDE.md`)](docs/GPU_UPGRADE_AND_MODEL_GUIDE.md) · [GLOSSARY.md](GLOSSARY.md) · [docs/adr/](docs/adr/) · [AI_AGENT_PLAN.md](AI_AGENT_PLAN.md) · [TASKS.md](TASKS.md).

---

## 1. Khởi chạy nhanh từ con số 0 (Windows PowerShell)

```powershell
# 1. Tạo môi trường ảo Python 3.13 và cài đặt gói
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"

# 2. Tải model trên Ollama và đóng gói cấu hình cửa sổ 8K
ollama pull qwen2.5:3b
ollama pull bge-m3
ollama create ai-agent-llm -f Modelfile.ai-agent

# 3. Tạo file cấu hình .env từ mẫu
Copy-Item .env.example .env

# 4. Bật Backend API & Owner Console (tự đọc BACKEND_HOST / BACKEND_PORT và tự theo dõi .env)
#    - Owner Console: http://127.0.0.1:8000/ui/ (hoặc cổng bạn đặt ở BACKEND_PORT)
#    - Swagger API:   http://127.0.0.1:8000/docs
.\.venv\Scripts\python -m app.main --reload
```

---

## 2. Đăng nhập `Owner Console`, Quản lý Đa người dùng & Hàng rào Nạp Tri thức

- **Thiết lập & đăng nhập `Owner Console` (`http://127.0.0.1:8000/ui/`)**:
  - Lần đầu mở `/ui/` trên máy cục bộ, giao diện sẽ cho phép bạn khởi tạo **Owner Access Key** (băm `SHA-256` lưu trong bảng `users` của SQLite). Ngay sau khi có khóa, toàn bộ `/api/v1/*` chuyển sang bắt buộc xác thực `Authorization: Bearer <token>`. Hệ thống không bao giờ nhận `user_id` từ JSON body.
  - **Phân tách rõ cấu hình**: Các thiết lập vận hành động (**Users & Access Keys**, **Model Chat đang dùng**, **Bật/Tắt Web Source & Tên miền cho phép**) được quản lý 100% trên **Owner Console** (`/ui/` → lưu bền vững vào SQLite `system_settings` / `users`), trong khi tệp `.env` chỉ chứa **26 biến hạ tầng & giới hạn phần cứng khởi động** (`BACKEND_HOST`, `BACKEND_PORT`, `DATA_DIR`, `LOCAL_LLM_BASE_URL`, `RAG_*`, `MAX_*`...).
  - Nếu quên khóa `Owner`, chạy lệnh khôi phục cục bộ trên máy chủ:
    ```powershell
    .\.venv\Scripts\python -m app.security.reset_owner_key
    ```
- **Thư mục được phép nạp RAG**: Khai báo trong `ALLOWED_INGEST_DIRS="./data/knowledge_uploads"` (chỉ `Owner` mới được gọi `/api/v1/knowledge/ingest` và `/api/v1/knowledge/upload`).

---

## 3. Ví dụ Gọi API Nhanh (`curl`)

```bash
# Kiểm tra sức khỏe hệ thống & kết nối Ollama
curl http://127.0.0.1:8000/health

# Chat đồng bộ (mode: "auto" | "fast" | "plan")
curl -X POST http://127.0.0.1:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "Tạo Task Ôn lại MCP cho ngày mai và ghi chú ideas.md", "session_id": "demo_01", "mode": "auto"}'

# Chat SSE Streaming thời gian thực
curl -N -X POST http://127.0.0.1:8000/api/v1/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"message": "Tổng hợp tiến độ công việc hiện tại", "session_id": "demo_01", "mode": "plan"}'

# Phê duyệt hành động mức HIGH (ví dụ xóa tệp trong sandbox)
curl -X POST http://127.0.0.1:8000/api/v1/approvals/appr_xxxxxxxx/decide \
  -H "Content-Type: application/json" \
  -d '{"decision": "approve"}'

# Kiểm chứng toàn vẹn chuỗi chữ ký số Ed25519 trên toàn bộ lịch sử thực thi tool
curl http://127.0.0.1:8000/api/v1/audit/verify
```

---

## 4. Kiểm thử Tự động & Cổng Đánh giá Chất lượng (`Evaluation Gate`)

```powershell
# Chạy toàn bộ 75+ bài Unit & Full-Stack In-Process Contract Tests (không cần bật Ollama)
.\.venv\Scripts\pytest -v

# Chạy kiểm thử khói trực tiếp với Ollama thật
.\.venv\Scripts\pytest -v -m live_llm tests/test_live_smoke.py

# Chạy bộ 13 kịch bản nghiệm thu thực chiến với Ollama thật (ngưỡng đạt >= 85%)
.\.venv\Scripts\python tests/eval_suite.py
```
