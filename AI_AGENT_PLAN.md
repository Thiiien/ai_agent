# Kế Hoạch Chi Tiết Xây Dựng Dự Án `ai_agent` (Backend API + Local AI)

> **Mục tiêu dự án**: Xây dựng dự án **`ai_agent`** — một **Trợ lý AI Cá nhân (Personal AI Assistant)** dưới dạng **Headless Backend API Service** (chưa làm giao diện UI, sẵn sàng để call từ `curl`, Postman, Web/Mobile App, CLI, hoặc Bot Telegram/Discord sau này), kết nối hoàn toàn với **Local LLM** chạy cục bộ trên máy (như `hermes3:8b`, `qwen2.5:7b` qua Ollama / LM Studio / Foundry Local), vận dụng trọn vẹn kiến trúc chuẩn thực chiến từ khóa học **AI Agents for Beginners** (`Bài 00` – `Bài 18`).

---

## Mục Lục

1. [Tổng Quan Kiến Trúc & Ánh Xạ Kiến Thức Khóa Học](#1-tổng-quan-kiến-trúc--ánh-xạ-kiến-thức-khóa-học)
2. [Chuẩn Bị Hạ Tầng Local LLM (Không Cần Fine-Tuning)](#2-chuẩn-bị-hạ-tầng-local-llm-không-cần-fine-tuning)
3. [Cấu Trúc Thư Mục Dự Án `ai_agent`](#3-cấu-trúc-thư-mục-dự-án-ai_agent)
4. [Thiết Kế Đặc Tả REST & SSE Streaming API (Backend Contract)](#4-thiết-kế-đặc-tả-rest--sse-streaming-api-backend-contract)
5. [Lộ Trình Triển Khai Chi Tiết 7 Giai Đoạn (Phases)](#5-lộ-trình-triển-khai-chi-tiết-7-giai-đoạn-phases)
   - [Phase 1: Môi trường, Local LLM Server & MAF Client Adapter](#phase-1-môi-trường-local-llm-server--maf-client-adapter)
   - [Phase 2: Khung FastAPI Backend, Quản lý Session bền vững & Persona (`SOUL.md`)](#phase-2-khung-fastapi-backend-quản-lý-session-bền-vững--persona-soulmd)
   - [Phase 3: Công cụ Cá nhân An toàn (Sandboxed Tools) & Kết nối Local MCP](#phase-3-công-cụ-cá-nhân-an-toàn-sandboxed-tools--kết-nối-local-mcp)
   - [Phase 4: Bộ nhớ Dài hạn 3 Tầng & Kỹ thuật Ngữ cảnh (Context Engineering)](#phase-4-bộ-nhớ-dài-hạn-3-tầng--kỹ-thuật-ngữ-cảnh-context-engineering)
   - [Phase 5: Kho Tri thức Cá nhân với Local Agentic RAG (`ChromaDB`)](#phase-5-kho-tri-thức-cá-nhân-với-local-agentic-rag-chromadb)
   - [Phase 6: Điều phối Đa bước (Planner → Executor → Reviewer) & Tự phản tư](#phase-6-điều-phối-đa-bước-planner--executor--reviewer--tự-phản-tư)
   - [Phase 7: Bảo mật HITL 3 Mức, Biên nhận Mật mã Ed25519 & Bộ Đánh giá Offline](#phase-7-bảo-mật-hitl-3-mức-biên-nhận-mật-mã-ed25519--bộ-đánh-giá-offline)
6. [Các Rủi Ro Thực Tế Khi Chạy Local AI & Giải Pháp Kỹ Thuật](#6-các-rủi-ro-thực-tế-khi-chạy-local-ai--giải-pháp-kỹ-thuật)
7. [Lộ Trình Cắt Lát Dọc: Đạt Bản MVP Chạy Được Ngay Trong Ngày Đầu](#7-lộ-trình-cắt-lát-dọc-đạt-bản-mvp-chạy-được-ngay-trong-ngày-đầu)

---

## 1. Tổng Quan Kiến Trúc & Ánh Xạ Kiến Thức Khóa Học

### 1.1. Triết lý thiết kế dự án `ai_agent`
- **Tách biệt hoàn toàn Backend (Headless Agent Engine)**: Toàn bộ trí tuệ, trạng thái hội thoại, bộ nhớ, kho tài liệu, công cụ và cổng phê duyệt bảo mật nằm gọn sau một lớp **REST + Server-Sent Events (SSE) API** viết bằng **FastAPI + Uvicorn**. Sau này bạn muốn gắn Web UI, Desktop App, VS Code Extension hay Telegram Bot đều chỉ cần gọi HTTP vào Backend `ai_agent` mà không phải sửa một dòng logic Agent nào.
- **Độc lập mô hình (Model-Agnostic Local AI)**: Dự án kết nối với bất kỳ Local LLM nào phát cổng chuẩn OpenAI (`/v1/chat/completions`), ưu tiên các model mở đã được huấn luyện sẵn khả năng **Function Calling** mạnh như **Nous Hermes 3 (`hermes3:8b`)** hoặc **Qwen 2.5 (`qwen2.5:7b`)**. Áp dụng nguyên tắc thiết kế từ **Bài 17**: *"Để Local LLM đảm nhận việc hiểu ý định và chọn công cụ; để code Python, SQLite và ChromaDB gánh phần tra cứu & xử lý dữ liệu nặng"*.
- **Tái sử dụng tối đa hệ sinh thái thư viện có sẵn**: Tận dụng trực tiếp `agent-framework-core==1.26.0`, `agent-framework-openai==1.18.2`, `agent-framework-orchestrations==1.4.2`, `chromadb`, `mcp[cli]==2.3.0`, `uvicorn`, `httpx`, `pynacl`, `jcs` từ `requirements.txt` (chỉ cần cài bổ sung `fastapi` và `pydantic-settings`).

### 1.2. Sơ đồ kiến trúc hệ thống `ai_agent`

```mermaid
flowchart TD
    Clients["Clients tương lai (cURL / Postman / Web UI / Telegram / CLI)"]

    subgraph BE["Dự án ai_agent Backend (FastAPI + Uvicorn)"]
        API["REST & SSE Endpoints (/api/v1/chat, /sessions, /memory, /knowledge, /approvals)"]
        MW["Middleware Layer: OpenTelemetry Tracing + HITL Risk Gate + Cryptographic Receipts"]
        Router["Complexity Router: Chat nhanh 1 bước vs. Multi-Step Workflow"]

        subgraph MAFCore["Microsoft Agent Framework (MAF v1.26 Core)"]
            MainAgent["PersonalAssistant Agent (SOUL.md Persona)"]
            WF["WorkflowBuilder: Planner -> Executor -> Reviewer"]
            Adapter["OpenAIChatCompletionClient (Local /v1 Adapter)"]
        end

        subgraph Capabilities["4 Trụ Cột Năng Lực Cục Bộ"]
            Mem["3-Tier Memory (AgentSession + USER_PROFILE + SQLite FTS5)"]
            RAG["Local Agentic RAG (ChromaDB Persistent + Maker-Checker)"]
            Tools["Sandboxed Personal Tools (Notes, Files, Tasks, Time)"]
            MCP["Local MCP Client Bridge (stdio / Streamable HTTP)"]
        end

        Audit["Tamper-Evident Audit Log (RFC 8785 JCS + Ed25519 Hash Chain)"]
    end

    subgraph LocalRuntime["Local AI Inference Server (On-Device)"]
        LLM["Local LLM (hermes3:8b / qwen2.5:7b qua Ollama / LM Studio / Foundry Local)"]
    end

    Clients -->|"HTTP JSON / SSE"| API
    API --> Router
    Router --> MainAgent
    Router --> WF
    MainAgent --> MW
    WF --> MW
    MW --> Tools
    MW --> MCP
    MW --> Mem
    MW --> RAG
    MW --> Audit
    MainAgent --> Adapter
    WF --> Adapter
    Adapter -->|"POST http://localhost:11434/v1/chat/completions"| LLM
```

### 1.3. Bảng ánh xạ từ các bài học trong khóa sang dự án `ai_agent`

| Thành phần trong `ai_agent` | Áp dụng từ Bài học | Kỹ thuật / API cụ thể được sử dụng |
|---|---|---|
| Kết nối Local LLM cục bộ | Bài 00, 02, 14, 17 | `OpenAIChatCompletionClient(base_url=..., api_key="local", model=...)` + `as_agent()` |
| Định hình tính cách & độ tin cậy | Bài 03, 06 | Meta-Prompt System Message tách thành `SOUL.md`; ép kiểu đầu ra bằng `pydantic.BaseModel` |
| Hệ thống công cụ cá nhân an toàn | Bài 04, 17 | `@tool` + `Annotated[..., Field(...)]` + khóa đường dẫn sandbox `resolve_sandbox_path()` |
| Hỏi đáp tài liệu cá nhân offline | Bài 05, 09, 17 | `chromadb.PersistentClient` + vòng lặp truy xuất kiểm chứng **Maker-Checker / Corrective RAG** |
| Cổng phê duyệt hành động nhạy cảm | Bài 06, 14, 16 | Phân loại rủi ro 3 tầng (`LOW`/`MEDIUM`/`HIGH`), tạm dừng chờ API `/approvals/{id}/decide` |
| Giải quyết yêu cầu phức tạp nhiều bước | Bài 07, 08, 09, 14 | `WorkflowBuilder` (`Planner` → `Executor` → `Reviewer`), tự bắt lỗi tool để fallback |
| Mở rộng công cụ chuẩn mở | Bài 11, 17 | Kết nối Local MCP Server qua `mcp.client.stdio.stdio_client` hoặc `MCPStreamableHTTPTool` |
| Quản lý cửa sổ ngữ cảnh của model local | Bài 12 | Tóm tắt cuốn chiếu hội thoại dài (Chat Summarization), cập nhật Scratchpad trạng thái |
| Trí nhớ ngắn hạn & dài hạn xuyên phiên | Bài 13, 14 | `AgentSession.to_dict()` / `from_dict()` lưu SQLite + hồ sơ `USER_PROFILE` + tìm kiếm sự kiện FTS5 |
| Giám sát, định tuyến & kiểm thử chất lượng | Bài 10, 16 | OpenTelemetry spans (`get_tracer`), Complexity Router, bộ `eval_suite.py` chặn lỗi hồi quy |
| Chống giả mạo lịch sử thực thi tool | Bài 18 | Bọc công cụ bằng `ReceiptedTool`: chuẩn hóa JSON `jcs` + ký số `Ed25519` (`pynacl`) + nối băm |

---

## 2. Chuẩn Bị Hạ Tầng Local LLM (Không Cần Fine-Tuning)

Để chạy AI 100% cục bộ trên máy của bạn, chúng ta kéo một **mô hình LLM đã được huấn luyện sẵn (Instruction & Tool-Use Tuned)** về chạy qua **Ollama** (khuyến nghị vì gọn nhẹ trên Windows), **LM Studio**, hoặc **Foundry Local**.

> **Lưu ý quan trọng — Không cần Fine-Tuning**: Bạn **không cần** huấn luyện lại trọng số mô hình (fine-tune). Các model như `hermes3:8b` hay `qwen2.5:7b` đã được huấn luyện sẵn kỹ năng gọi hàm (`Function Calling`). Mọi kiến thức, tài liệu và thói quen cá nhân của bạn sẽ được dạy cho `ai_agent` tức thì thông qua 4 tầng: **System Prompt (`SOUL.md`)**, **Agent Memory (SQLite)**, **Local RAG (`ChromaDB`)**, và **Tools/MCP**.

### 2.1. Chọn Local LLM theo cấu hình phần cứng máy bạn

| Cấu hình phần cứng | Model khuyến nghị (Ollama / GGUF) | Lượng tử hóa (Quant) | Đặc điểm vận hành |
|---|---|---|---|
| **RAM 8 GB** (Không GPU rời / VRAM ≤ 4 GB) | `hermes3:3b` hoặc `qwen2.5:3b` | `Q4_K_M` / `Q8_0` | Rất nhanh, nhẹ, đủ gọi 3–6 công cụ đơn giản và tra cứu RAG gọn. |
| **RAM 16 GB+** hoặc **GPU 6–8 GB VRAM** *(Khuyến nghị chuẩn)* | `hermes3:8b` hoặc `qwen2.5:7b` | `Q4_K_M` (~4.7–4.9 GB) | Cân bằng tốt nhất cho `ai_agent`: gọi tool chính xác, xuất JSON ổn định, suy luận đa bước tốt. |
| **RAM 32 GB+** và **GPU 12–16 GB VRAM** | `hermes3:8b-llama3.1-q8_0` hoặc `qwen2.5:14b` | `Q8_0` / `Q4_K_M` | Độ chính xác cao, cực ít lỗi cú pháp JSON khi truyền tham số phức tạp. |
| **Workstation ≥ 48 GB VRAM / 64 GB Unified RAM** | `hermes3:70b` hoặc `qwen2.5:32b` | `Q4_K_M` | Năng lực suy luận tương đương model đám mây cỡ lớn. |

### 2.2. Cấu hình tham số Runtime trên Ollama (Mở rộng Context Window)

> **Lưu ý sống còn khi làm Agent với Local LLM**: Mặc định Ollama giới hạn `num_ctx = 2048` hoặc `4096` tokens. Khi truyền System Prompt + 6–10 Tool JSON Schemas + kết quả RAG + lịch sử chat, ngữ cảnh sẽ vượt 4096 tokens khiến model bị cắt mất định nghĩa công cụ ở đầu prompt. Hãy cấu hình tham số runtime `num_ctx = 16384` (mất 1 giây, không phải fine-tune):

1. **Kéo model gốc về máy** (ví dụ dùng `hermes3:8b`; nếu máy đã có sẵn model hỗ trợ tool-calling khác, có thể dùng lại luôn):
   ```powershell
   ollama pull hermes3:8b
   ```
2. **Tạo file `ai_agent/Modelfile.ai-agent`** để cấu hình tham số chạy cho Backend:
   ```dockerfile
   FROM hermes3:8b
   # Mở rộng cửa sổ ngữ cảnh lên 16K tokens cho Tool Schemas + RAG + Memory
   PARAMETER num_ctx 16384
   # Giảm temperature để Function Calling và JSON output ổn định, ít bịa tham số
   PARAMETER temperature 0.2
   ```
3. **Tạo alias model cho dự án `ai_agent`**:
   ```powershell
   ollama create ai-agent-llm -f ai_agent/Modelfile.ai-agent
   ```
4. **Thông số kết nối chuẩn OpenAI `/v1`**:
   - Base URL: `http://localhost:11434/v1`
   - Model ID: `ai-agent-llm`
   *(Nếu bạn dùng **LM Studio**: bật Local Server ở `http://localhost:1234/v1` và chỉnh Context Length = `16384`; nếu dùng **Foundry Local**: dùng cổng `http://127.0.0.1:<port>/v1` như Bài 17).*

---

## 3. Cấu Trúc Thư Mục Dự Án `ai_agent`

Dự án được đặt gọn trong thư mục `ai_agent/` tách biệt hoàn toàn với 19 bài học tham khảo của khóa học (để bạn có thể phát triển ngay tại đây hoặc tách thành Git repository độc lập bất cứ lúc nào):

```text
ai_agent/
├── .env.example                    # Mẫu biến môi trường cho Local LLM & Backend ai_agent
├── .env                            # Cấu hình chạy thật (thêm vào .gitignore)
├── Modelfile.ai-agent              # Cấu hình runtime num_ctx 16K & temperature 0.2 cho Ollama
├── pyproject.toml                  # (Hoặc requirements-backend.txt) khai báo dependencies của ai_agent
├── README.md                       # Hướng dẫn chạy Backend & tài liệu gọi API
│
├── prompts/                        # Tách biệt Prompt & Hồ sơ khỏi code Python (Bài 06, 12)
│   ├── SOUL.md                     # Tính cách cốt lõi, nguyên tắc ứng xử, giới hạn an toàn của ai_agent
│   ├── PLANNER.md                  # System prompt cho tác tử lập kế hoạch đa bước
│   └── REVIEWER.md                 # System prompt cho tác tử tự kiểm định (Metacognition)
│
├── data/                           # Toàn bộ dữ liệu cục bộ của ai_agent (không commit lên Git)
│   ├── ai_agent.db                 # SQLite: lưu AgentSession, Long-term Memory (FTS5), Tasks, Approvals
│   ├── chroma/                     # ChromaDB Persistent: lưu vector kho tài liệu cá nhân
│   ├── workspace_sandbox/          # Thư mục vùng an toàn mà ai_agent được phép đọc/ghi file
│   ├── keys/                       # Cặp khóa Ed25519 để ký và kiểm chứng biên nhận thực thi tool
│   └── audit_receipts.jsonl        # Nhật ký chuỗi biên nhận mật mã bất biến (Bài 18)
│
├── app/
│   ├── __init__.py
│   ├── main.py                     # Điểm khởi chạy FastAPI, lifespan, CORS, đăng ký routers
│   │
│   ├── core/
│   │   ├── config.py               # Quản lý cấu hình từ .env bằng Pydantic BaseSettings
│   │   ├── llm_client.py           # Khởi tạo OpenAIChatCompletionClient kết nối Local LLM (+ healthcheck)
│   │   └── telemetry.py            # Cấu hình OpenTelemetry spans, đếm latency & tool calls (Bài 10)
│   │
│   ├── api/                        # Tầng giao tiếp HTTP / SSE (không chứa logic nghiệp vụ sâu)
│   │   ├── schemas.py              # Pydantic Request/Response DTOs chuẩn hóa cho mọi API
│   │   ├── routes_health.py        # GET /health (kiểm tra cả Backend lẫn Local LLM Server)
│   │   ├── routes_chat.py          # POST /api/v1/chat (đồng bộ) & POST /api/v1/chat/stream (SSE)
│   │   ├── routes_sessions.py      # CRUD phiên trò chuyện (/api/v1/sessions)
│   │   ├── routes_memory.py        # CRUD bộ nhớ dài hạn & hồ sơ chủ nhân (/api/v1/memory)
│   │   ├── routes_knowledge.py     # Nạp & tra cứu tài liệu RAG (/api/v1/knowledge)
│   │   └── routes_security.py      # Duyệt yêu cầu HITL (/api/v1/approvals) & kiểm tra chữ ký (/audit)
│   │
│   ├── agents/                     # Lõi điều phối Microsoft Agent Framework (MAF)
│   │   ├── assistant.py            # Khởi tạo Agent chính + lắp ghép Tools & Middleware
│   │   ├── router.py               # Phân loại yêu cầu đơn giản vs. phức tạp (Bài 16)
│   │   └── workflows.py            # Đồ thị WorkflowBuilder: Planner -> Executor -> Reviewer (Bài 07-09, 14)
│   │
│   ├── memory/                     # Quản trị Ngữ cảnh & Trí nhớ 3 tầng (Bài 12, 13)
│   │   ├── db.py                   # Kết nối SQLite + khởi tạo bảng & chỉ mục FTS5
│   │   ├── session_store.py        # Serialize/Deserialize MAF AgentSession + tóm tắt cuốn chiếu
│   │   └── memory_store.py         # Quản lý hồ sơ chủ nhân & ký ức sự kiện (remember/recall/forget)
│   │
│   ├── rag/                        # Local Agentic RAG (Bài 05, 17)
│   │   ├── ingestor.py             # Đọc & chia nhỏ (chunking) Markdown/TXT/PDF kèm metadata nguồn
│   │   └── retriever.py            # ChromaDB PersistentClient + công cụ tra cứu Maker-Checker
│   │
│   ├── tools/                      # Kho công cụ của ai_agent (Bài 04, 11, 17)
│   │   ├── sandbox.py              # Hàm resolve_sandbox_path() khóa chặt phạm vi đọc/ghi file
│   │   ├── notes_files.py          # Công cụ đọc/ghi ghi chú Markdown, tìm kiếm file cá nhân
│   │   ├── tasks_time.py           # Công cụ quản lý Todo/Reminders cá nhân & thời gian hệ thống
│   │   └── mcp_bridge.py           # Cầu nối động tới các Local MCP Servers (stdio / HTTP)
│   │
│   └── security/                   # Lớp Tin cậy, Phê duyệt & Chống giả mạo (Bài 06, 14, 18)
│       ├── risk_gate.py            # Phân loại rủi ro 3 mức + MAF Function Middleware chặn HIGH risk
│       └── receipts.py             # Ký số RFC 8785 JCS + Ed25519 & kiểm chứng chuỗi băm
│
└── tests/                          # Kiểm thử tự động & Đánh giá chất lượng (Bài 10, 16, 18)
    ├── test_sandbox_and_receipts.py # Unit test bảo mật đường dẫn & chữ ký số (chạy không cần LLM)
    ├── test_api_contracts.py       # Kiểm thử FastAPI endpoints với mock LLM
    └── eval_suite.py               # Bộ 12 kịch bản đánh giá chất lượng Local LLM thực tế (Evaluation Gate)
```

---

## 4. Thiết Kế Đặc Tả REST & SSE Streaming API (Backend Contract)

Vì giai đoạn đầu `ai_agent` hoạt động ở dạng **Backend để call**, hợp đồng API (API Contract) được chuẩn hóa rõ ràng ngay từ đầu.

### 4.1. Danh mục Endpoints

| Nhóm | Method & Đường dẫn | Chức năng chính |
|---|---|---|
| **Hệ thống** | `GET /health` | Kiểm tra trạng thái SQLite/Chroma cục bộ, kết nối tới Local LLM Server (`/v1/models`), tên model đang chạy và độ trễ ping. |
| **Hội thoại** | `POST /api/v1/chat` | Gửi tin nhắn tới `ai_agent` và nhận phản hồi JSON đầy đủ (gồm câu trả lời, danh sách tool đã dùng, nguồn RAG, mã phiên `session_id`, hoặc yêu cầu phê duyệt nếu bị chặn bởi HITL). |
| **Hội thoại (Stream)** | `POST /api/v1/chat/stream` | Trả về luồng **Server-Sent Events (`text/event-stream`)** theo thời gian thực: từng token văn bản, sự kiện bắt đầu/kết thúc gọi tool, và sự kiện hoàn tất. |
| **Phiên (Sessions)** | `GET /api/v1/sessions` | Liệt kê danh sách các cuộc hội thoại đã lưu kèm tiêu đề và thời gian cập nhật. |
| **Phiên (Sessions)** | `GET /api/v1/sessions/{session_id}` | Xem toàn bộ lịch sử tin nhắn và bản tóm tắt ngữ cảnh hiện tại của một phiên. |
| **Phiên (Sessions)** | `DELETE /api/v1/sessions/{session_id}` | Xóa sạch một phiên trò chuyện. |
| **Trí nhớ (Memory)** | `GET /api/v1/memory` | Xem hồ sơ chủ nhân và các ký ức dài hạn mà `ai_agent` đang ghi nhớ (hỗ trợ lọc theo từ khóa `?q=...`). |
| **Trí nhớ (Memory)** | `POST /api/v1/memory` | Chủ động nạp thêm một sự thật/sở thích cố định (ví dụ: *"Tôi thích code Python dùng type hints và FastAPI"*). |
| **Trí nhớ (Memory)** | `DELETE /api/v1/memory/{memory_id}` | Xóa một ký ức cụ thể (**Quyền được quên — Right to Forget**, Bài 03). |
| **Tri thức (RAG)** | `POST /api/v1/knowledge/ingest` | Nạp một file hoặc toàn bộ thư mục tài liệu cá nhân (`.md`, `.txt`, `.pdf`) vào ChromaDB local. |
| **Tri thức (RAG)** | `POST /api/v1/knowledge/search` | Gọi thử trực tiếp bộ truy xuất ChromaDB (hữu ích để debug chất lượng chunking độc lập với LLM). |
| **Phê duyệt (HITL)** | `GET /api/v1/approvals/pending` | Danh sách các hành động rủi ro cao (`HIGH`) đang tạm dừng chờ bạn xác nhận. |
| **Phê duyệt (HITL)** | `POST /api/v1/approvals/{approval_id}/decide` | Gửi quyết định `{"decision": "approve"}` (thực thi và tiếp tục trả lời) hoặc `{"decision": "reject", "reason": "..."}` (yêu cầu Agent lập kế hoạch thay thế — Bài 06). |
| **Kiểm toán (Audit)** | `GET /api/v1/audit/verify` | Chạy kiểm tra chữ ký Ed25519 và tính liên tục chuỗi băm trên toàn bộ `audit_receipts.jsonl` (Bài 18). |

### 4.2. Mẫu Payload JSON chuẩn cho `/api/v1/chat`

**Request (`POST /api/v1/chat`)**:
```json
{
  "message": "Kiểm tra ghi chú tuần này của tôi và lên kế hoạch 3 việc ưu tiên cho ngày mai.",
  "session_id": "sess_20261209_01",
  "mode": "auto"
}
```
*(Trong đó `mode` nhận `"auto"` để Router tự chọn, `"fast"` để chạy Agent đơn 1 vòng, hoặc `"plan"` để ép chạy đồ thị `Planner -> Executor -> Reviewer`).*

**Response thành công (`200 OK`)**:
```json
{
  "session_id": "sess_20261209_01",
  "status": "completed",
  "reply": "Dựa trên ghi chú tuần này của bạn, đây là 3 việc ưu tiên cho ngày mai...",
  "execution_mode": "workflow_plan",
  "tool_calls": [
    {
      "tool_name": "search_personal_knowledge",
      "risk_tier": "low",
      "receipt_seq": 14
    },
    {
      "tool_name": "manage_todo_task",
      "risk_tier": "low",
      "receipt_seq": 15
    }
  ],
  "citations": [
    {"source": "notes/weekly-2026-w50.md", "chunk_id": "weekly-2026-w50#2"}
  ],
  "metrics": {
    "latency_ms": 3420,
    "model": "ai-agent-llm"
  }
}
```

**Response khi gặp hành động rủi ro cao cần phê duyệt (`202 Accepted` / `status: "pending_approval"`)**:
```json
{
  "session_id": "sess_20261209_01",
  "status": "pending_approval",
  "approval_request": {
    "approval_id": "appr_9f82c1",
    "tool_name": "delete_sandbox_file",
    "arguments": {"path": "drafts/old_notes.md"},
    "risk_tier": "high",
    "expires_at": "2026-12-09T14:00:00Z"
  },
  "reply": "Hành động xóa file 'drafts/old_notes.md' yêu cầu xác nhận của bạn. Hãy gọi POST /api/v1/approvals/appr_9f82c1/decide để phê duyệt hoặc từ chối."
}
```

---

## 5. Lộ Trình Triển Khai Chi Tiết 7 Giai Đoạn (Phases)

Thực hiện tuần tự từng Phase. Kết thúc mỗi Phase đều có một mốc kiểm chứng bằng `curl` hoặc script test rõ ràng trước khi bước sang Phase kế tiếp.

---

### Phase 1: Môi trường, Local LLM Server & MAF Client Adapter
*(Áp dụng kiến thức: Bài 00, Bài 01, Bài 02, Bài 14, Bài 17)*

#### Công việc cần thực hiện
- [ ] **1.1. Khởi tạo môi trường ảo Python 3.12+**:
  ```powershell
  python -m venv .venv
  .\.venv\Scripts\Activate.ps1
  pip install -r requirements.txt
  pip install "fastapi>=0.115.0" "pydantic-settings>=2.6.0"
  ```
- [ ] **1.2. Thiết lập file `ai_agent/.env`**:
  ```dotenv
  # Kết nối Local LLM chuẩn OpenAI /v1 (Ollama: 11434 | LM Studio: 1234 | Foundry Local: cổng động)
  LOCAL_LLM_BASE_URL="http://localhost:11434/v1"
  LOCAL_LLM_API_KEY="local-not-required"
  LOCAL_LLM_MODEL_ID="ai-agent-llm"
  LOCAL_LLM_TIMEOUT_SECONDS=120

  # Tùy chọn nâng cao (Hybrid Routing theo Bài 16 & 17): bật fallback lên Cloud nếu cần
  ENABLE_CLOUD_FALLBACK=false

  # Đường dẫn dữ liệu cục bộ của dự án ai_agent
  DATA_DIR="./ai_agent/data"
  SANDBOX_DIR="./ai_agent/data/workspace_sandbox"
  BACKEND_HOST="127.0.0.1"
  BACKEND_PORT=8000
  ```
- [ ] **1.3. Viết Adapter kết nối MAF với Local LLM (`ai_agent/app/core/llm_client.py`)**:
  > **Điểm kỹ thuật quan trọng từ Bài 00 & Bài 14**: Các server chạy model local (Ollama, LM Studio, llama.cpp, Foundry Local) phục vụ chuẩn **Chat Completions API** (`/v1/chat/completions`), không phải stateful Responses API của Azure. Do đó trong `agent-framework-openai`, bạn **phải dùng `OpenAIChatCompletionClient`** thay vì `OpenAIChatClient`!

  ```python
  import httpx
  from agent_framework.openai import OpenAIChatCompletionClient
  from app.core.config import Settings

  def build_local_chat_client(settings: Settings) -> OpenAIChatCompletionClient:
      """Tạo MAF Chat Client trỏ thẳng vào Local LLM endpoint."""
      return OpenAIChatCompletionClient(
          base_url=settings.local_llm_base_url,
          api_key=settings.local_llm_api_key,
          model=settings.local_llm_model_id,
      )

  async def check_local_llm_health(settings: Settings) -> dict:
      """Kiểm tra server Local AI đang bật và đã tải model cấu hình chưa."""
      async with httpx.AsyncClient(timeout=5.0) as client:
          resp = await client.get(f"{settings.local_llm_base_url.rstrip('/')}/models")
          resp.raise_for_status()
          models = [m.get("id") for m in resp.json().get("data", [])]
          return {
              "reachable": True,
              "configured_model": settings.local_llm_model_id,
              "available_models": models,
          }
  ```

#### Tiêu chí hoàn thành Phase 1
- Chạy một script test 10 dòng tạo `agent = build_local_chat_client(settings).as_agent(name="PersonalAssistant", instructions="Trả lời ngắn gọn bằng tiếng Việt.")` và gọi `await agent.run("Xin chào, bạn đang chạy ở đâu?")` nhận được phản hồi từ model trên máy bạn, hoàn toàn không phát sinh kết nối Internet.

---

### Phase 2: Khung FastAPI Backend, Quản lý Session bền vững & Persona (`SOUL.md`)
*(Áp dụng kiến thức: Bài 02, Bài 03, Bài 06, Bài 14)*

#### Công việc cần thực hiện
- [ ] **2.1. Xây dựng nhân cách cốt lõi trong `ai_agent/prompts/SOUL.md`** (theo khung System Message 4 bước ở Bài 06):
  - Xác định rõ vai trò: *Trợ lý cá nhân riêng tư (`ai_agent`), chạy cục bộ trên máy chủ nhân*.
  - Quy tắc vàng: (1) Ưu tiên tra cứu công cụ/bộ nhớ/tài liệu trước khi suy đoán; (2) Nếu không chắc chắn, nói rõ giới hạn thông tin (*Transparency* — Bài 03); (3) Không bao giờ tự ý thực hiện thao tác phá hủy dữ liệu khi chưa được phép (*Control* — Bài 03); (4) Trả lời súc tích, đúng trọng tâm, mặc định bằng ngôn ngữ người dùng đang hỏi.
- [ ] **2.2. Lưu trữ bền vững `AgentSession` vào SQLite (`ai_agent/app/memory/session_store.py`)**:
  - Sử dụng tính năng serialize gốc của MAF v1.26 (Bài 14):
    ```python
    import json
    from agent_framework import AgentSession

    def serialize_session(session: AgentSession) -> str:
        return json.dumps(session.to_dict(), ensure_ascii=False)

    def deserialize_session(raw_json: str) -> AgentSession:
        return AgentSession.from_dict(json.loads(raw_json))
    ```
  - Lưu vào bảng `sessions(session_id TEXT PRIMARY KEY, title TEXT, state_json TEXT, summary TEXT, updated_at TEXT)` trong `ai_agent.db`. Nhờ vậy khi tắt/bật lại Backend Uvicorn, cuộc trò chuyện của bạn vẫn nối tiếp liền mạch!
- [ ] **2.3. Mở các endpoints nền tảng trên FastAPI (`app/main.py`, `routes_health.py`, `routes_chat.py`, `routes_sessions.py`)**:
  - Hỗ trợ cả `POST /api/v1/chat` (`await agent.run(prompt, session=session)`) lẫn `POST /api/v1/chat/stream` sử dụng `StreamingResponse(..., media_type="text/event-stream")` bọc vòng lặp `async for update in agent.run(prompt, session=session, stream=True):`.

#### Tiêu chí hoàn thành Phase 2
- Từ thư mục `ai_agent/`, khởi động server: `uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload`.
- Mở trang Swagger OpenAPI có sẵn của FastAPI tại `http://127.0.0.1:8000/docs` hoặc dùng `curl`:
  - Gửi lượt chat 1 kèm `session_id="test1"` giới thiệu tên bạn.
  - Tắt hoàn toàn tiến trình `uvicorn`, bật lại, gửi lượt chat 2 với cùng `session_id="test1"` hỏi *"Tôi tên là gì?"* → `ai_agent` trả lời chính xác!

---

### Phase 3: Công cụ Cá nhân An toàn (Sandboxed Tools) & Kết nối Local MCP
*(Áp dụng kiến thức: Bài 04, Bài 11, Bài 17)*

#### Công việc cần thực hiện
- [ ] **3.1. Lớp khóa vùng an toàn `ai_agent/app/tools/sandbox.py`** (bắt buộc theo Bài 17):
  - Mọi công cụ thao tác file chạy với quyền user Windows của bạn. Cần chặn tuyệt đối Path Traversal (`../../`) và chặn truy cập các mẫu tên file nhạy cảm (`.env`, `.ssh`, `*.pem`, `keys/`):
    ```python
    from pathlib import Path

    BLOCKED_NAMES = {".env", ".git", "keys", "ai_agent.db"}

    def resolve_sandbox_path(sandbox_root: Path, relative_path: str) -> Path:
        root = sandbox_root.resolve()
        target = (root / relative_path).resolve()
        if target != root and root not in target.parents:
            raise PermissionError(f"Truy cập bị từ chối: '{relative_path}' nằm ngoài vùng sandbox.")
        if any(part in BLOCKED_NAMES for part in target.relative_to(root).parts):
            raise PermissionError(f"Truy cập bị từ chối tới tài nguyên được bảo vệ: '{relative_path}'.")
        return target
    ```
- [ ] **3.2. Bộ công cụ cốt lõi của `ai_agent` (`notes_files.py` & `tasks_time.py`)**:
  - Khai báo bằng `@tool` + `Annotated[type, Field(description=...)]` với tên hàm rõ nghĩa, đầu vào đơn giản để Local LLM 7B–8B gọi chuẩn xác 100%:
    1. `get_current_datetime()` — Lấy ngày, giờ, thứ hiện tại theo múi giờ máy.
    2. `list_sandbox_files(sub_dir: str = ".")` — Liệt kê tài liệu/ghi chú trong vùng làm việc.
    3. `read_sandbox_file(path: str)` — Đọc nội dung file văn bản (giới hạn số ký tự trả về để bảo vệ context window).
    4. `write_personal_note(filename: str, content: str, append: bool = True)` — Tạo hoặc ghi nối vào sổ tay Markdown cá nhân.
    5. `delete_sandbox_file(path: str)` — Xóa file trong sandbox *(đánh dấu mức rủi ro `HIGH` để Phase 7 chặn hỏi phê duyệt)*.
    6. `manage_todo_task(action: str, title: str = "", task_id: int = 0, due_date: str = "")` — Thêm / liệt kê / đánh dấu hoàn thành công việc cá nhân trong SQLite.
- [ ] **3.3. Cầu nối mở rộng Local MCP (`ai_agent/app/tools/mcp_bridge.py`)**:
  - Cho phép cấu hình trong `.env` danh sách MCP servers chạy cục bộ qua `stdio` (như `@modelcontextprotocol/server-git` để hỏi lịch sử Git của một repo trên máy, hoặc custom Python `MCPServer` dùng SDK `mcp==2.3.0` của Bài 11) hoặc kết nối qua `MCPStreamableHTTPTool` của MAF. Nếu không cấu hình MCP nào, hệ thống tự bỏ qua êm ái như mẫu Bài 17.

#### Tiêu chí hoàn thành Phase 3
- Gọi `POST /api/v1/chat` với câu lệnh: *"Hôm nay là thứ mấy? Hãy tạo giúp tôi một việc cần làm 'Ôn lại kiến trúc MCP' cho ngày mai và ghi một file ghi chú `ideas.md` tóm tắt 3 ý chính."* → `ai_agent` tự động chuỗi hóa 3 lần gọi tool (`get_current_datetime` → `manage_todo_task` → `write_personal_note`) và báo cáo kết quả.
- Thử truyền yêu cầu đọc `../../.env` → Tool từ chối an toàn, không làm sập server.

---

### Phase 4: Bộ nhớ Dài hạn 3 Tầng & Kỹ thuật Ngữ cảnh (Context Engineering)
*(Áp dụng kiến thức: Bài 12, Bài 13)*

Đây là phần biến một chatbot gọi hàm thông thường thành một **Trợ lý Riêng thực thụ** hiểu bạn qua thời gian dài sử dụng mà không cần fine-tune model.

#### Công việc cần thực hiện
- [ ] **4.1. Thiết kế Bộ nhớ 3 Tầng (`ai_agent/app/memory/memory_store.py`)**:
  1. **Tầng 1 — Hồ sơ Cố định của Chủ nhân (`USER_PROFILE`)**: Lưu các thuộc tính cốt lõi (Tên, vai trò/công việc, ngôn ngữ, phong cách giải thích ưa thích, công nghệ đang dùng). Được ghép gọn (~150–250 tokens) vào đầu ngữ cảnh mỗi phiên.
  2. **Tầng 2 — Trí nhớ Sự kiện & Sở thích Dài hạn (SQLite FTS5)**: Bảng ảo `CREATE VIRTUAL TABLE memories_fts USING fts5(category, fact, tags, created_at)` hỗ trợ tìm kiếm toàn văn siêu tốc không cần gọi mạng. Cung cấp 3 `@tool`:
     - `remember_user_fact(category: str, fact: str)` — Lưu thông tin đáng nhớ về chủ nhân (có bước lọc kiểm tra độ dài & tránh trùng lặp để chống *Context Poisoning* — Bài 12).
     - `recall_user_facts(query: str)` — Tìm lại ký ức liên quan trước khi tư vấn cá nhân hóa.
     - `forget_user_fact(memory_id: int)` — Xóa ký ức lỗi thời.
  3. **Tầng 3 — Working Memory & Nén Ngữ cảnh Cuốn chiếu (`session_store.py`)**:
     - Theo dõi ước lượng số lượt chat / tổng ký tự trong một `session_id`. Khi một phiên vượt quá ngưỡng (ví dụ > 16 lượt hoặc > 10.000 tokens), kích hoạt tác vụ nền gọi Local LLM tóm tắt các lượt cũ thành bản `Rolling Scratchpad Summary` (theo mẫu `vacation_agent_scratchpad.md` của Bài 12) để giữ cửa sổ ngữ cảnh luôn nhẹ, sắc bén, chống *Context Distraction*.
- [ ] **4.2. Mở API quản trị trực tiếp `routes_memory.py`** (`GET / POST / DELETE /api/v1/memory`) để bạn luôn kiểm soát minh bạch những gì `ai_agent` đang nhớ về mình.

#### Tiêu chí hoàn thành Phase 4
- Ở `session_A`, bạn nói: *"Hãy nhớ rằng tôi là Backend Developer, đang làm việc trên Windows và thích ví dụ bằng FastAPI."* → `ai_agent` gọi `remember_user_fact`.
- Sang một phiên hoàn toàn mới `session_B`, bạn hỏi: *"Gợi ý cho tôi cách tổ chức cấu trúc project mới."* → `ai_agent` tự tra cứu hồ sơ/ký ức và gợi ý cấu trúc chuẩn FastAPI trên Windows.

---

### Phase 5: Kho Tri thức Cá nhân với Local Agentic RAG (`ChromaDB`)
*(Áp dụng kiến thức: Bài 05, Bài 09, Bài 17)*

#### Công việc cần thực hiện
- [ ] **5.1. Bộ nạp & băm tài liệu thông minh (`ai_agent/app/rag/ingestor.py`)**:
  - Đọc các file `.md`, `.txt` (và tùy chọn `.pdf` với `pypdf`) từ thư mục tài liệu cá nhân của bạn.
  - Chia đoạn (chunking) theo cấu trúc tiêu đề Markdown (`#`, `##`, `###`) kết hợp kích thước trượt ~600–800 ký tự (overlap 100 ký tự), lưu kèm metadata `{"source_file": ..., "section": ..., "ingested_at": ...}` vào `chromadb.PersistentClient(path=str(settings.data_dir / "chroma"))` (dùng mô hình embedding cục bộ đi kèm ChromaDB, 100% offline như Bài 17).
  - Dùng `asyncio.to_thread(...)` khi gọi nạp/truy vấn ChromaDB để không làm nghẽn event loop của FastAPI.
- [ ] **5.2. Công cụ truy xuất theo mẫu Agentic RAG Maker-Checker (`ai_agent/app/rag/retriever.py`)**:
  - Cung cấp công cụ `@tool def search_personal_knowledge(query: str, top_k: int = 4) -> str` trả về cả nội dung đoạn trích lẫn định danh nguồn `[source_file#section]` và điểm khoảng cách tương đồng (`distance`).
  - Huấn luyện trong System Prompt (theo Bài 05 & Bài 09 Corrective RAG): Nếu lần tìm đầu tiên trả về kết quả có độ liên quan thấp hoặc thiếu khía cạnh, Agent phải **tự viết lại truy vấn (query rewriting)** và gọi `search_personal_knowledge` lần 2 với từ khóa cụ thể hơn trước khi tổng hợp câu trả lời có trích dẫn nguồn.
- [ ] **5.3. Mở API `/api/v1/knowledge/ingest` và `/api/v1/knowledge/search`**.

#### Tiêu chí hoàn thành Phase 5
- Gọi `POST /api/v1/knowledge/ingest` trỏ vào tài liệu cá nhân của bạn (ví dụ nạp các file ghi chú kỹ thuật hoặc `STUDY_GUIDE.md`).
- Hỏi câu hỏi chuyên sâu qua `/api/v1/chat`: `ai_agent` tự động tra cứu ChromaDB, tổng hợp câu trả lời chính xác và đính kèm trích dẫn file nguồn trong mảng `citations`.

---

### Phase 6: Điều phối Đa bước (Planner → Executor → Reviewer) & Tự phản tư
*(Áp dụng kiến thức: Bài 07, Bài 08, Bài 09, Bài 14, Bài 16)*

Mô hình Local 7B–8B chạy đơn lẻ rất tốt cho tác vụ 1–2 bước, nhưng với yêu cầu lớn (ví dụ: *"Đọc toàn bộ ghi chú dự án X, đối chiếu với danh sách task đang tồn đọng và lập kế hoạch chi tiết cho tuần tới"*), việc tách vai trò qua **MAF Workflow** sẽ tăng chất lượng đầu ra vượt bậc.

#### Công việc cần thực hiện
- [ ] **6.1. Bộ định tuyến độ phức tạp (`ai_agent/app/agents/router.py` — Bài 16)**:
  - Nếu `mode == "fast"` hoặc câu hỏi ngắn, đơn giản → chuyển thẳng vào `PersonalAssistant` đơn (tiết kiệm thời gian phản hồi trên máy local).
  - Nếu `mode == "plan"` hoặc câu hỏi chứa tín hiệu đa bước (*"lập kế hoạch"*, *"phân tích và đối chiếu"*, *"tổng hợp từ nhiều..."*, độ dài lớn) → chuyển sang đồ thị `WorkflowBuilder`.
- [ ] **6.2. Đồ thị 3 tác tử trên cùng một Local LLM (`ai_agent/app/agents/workflows.py`)**:
  - Cùng dùng chung `local_chat_client`, khởi tạo 3 `AgentExecutor` nhẹ với System Prompt chuyên biệt (Single Responsibility — Bài 03 & Bài 07):
    1. **`PlannerAgent`**: Không gắn tool thực thi; phân rã yêu cầu của bạn thành schema Pydantic `AssistantPlan(goal: str, steps: list[PlanStep])` (Bài 07).
    2. **`ExecutorAgent`**: Gắn toàn bộ bộ công cụ (Memory, RAG, Sandbox Files, Tasks, MCP), lần lượt thực hiện từng `PlanStep`.
    3. **`ReviewerAgent` (Metacognition — Bài 09)**: Kiểm tra xem kết quả của `ExecutorAgent` đã trả lời đủ mọi ý trong yêu cầu gốc chưa, có bịa nguồn trích dẫn nào không, rồi xuất câu trả lời hoàn chỉnh cuối cùng cho người dùng.
  - Kết nối bằng `WorkflowBuilder(start_executor=planner).add_edge(planner, executor_agent).add_edge(executor_agent, reviewer).build()` và phát sự kiện tiến độ qua SSE (`/api/v1/chat/stream`) để client biết đang ở bước `planning`, `executing`, hay `reviewing`.
- [ ] **6.3. Xử lý lỗi công cụ tự phục hồi (Self-Healing Tool Wrapper — Bài 09)**:
  - Bắt mọi ngoại lệ bên trong `@tool` (hoặc qua MAF Function Middleware) và trả về chuỗi mô tả lỗi rõ ràng (`"ToolError: File 'abc.md' không tồn tại. Gợi ý: hãy gọi list_sandbox_files() để xem tên file đúng."`) thay vì quăng Exception làm đứt HTTP request — giúp Local LLM tự nhận ra lỗi và gọi lại công cụ đúng!

#### Tiêu chí hoàn thành Phase 6
- Gửi một yêu cầu phức tạp với `"mode": "plan"` vào `/api/v1/chat/stream`: quan sát luồng SSE lần lượt xuất kế hoạch có cấu trúc từ `PlannerAgent`, các bước gọi tool từ `ExecutorAgent`, và bản tổng hợp đã kiểm duyệt từ `ReviewerAgent`.

---

### Phase 7: Bảo mật HITL 3 Mức, Biên nhận Mật mã Ed25519 & Bộ Đánh giá Offline
*(Áp dụng kiến thức: Bài 06, Bài 10, Bài 14, Bài 16, Bài 18)*

#### Công việc cần thực hiện
- [ ] **7.1. Cổng phê duyệt Human-in-the-Loop 3 tầng rủi ro (`ai_agent/app/security/risk_gate.py`)**:
  - Gắn nhãn mức độ rủi ro cho từng công cụ (Bài 06):
    - `LOW` (`get_current_datetime`, `read_sandbox_file`, `search_personal_knowledge`, `recall_user_facts`): Tự động thực thi.
    - `MEDIUM` (`write_personal_note`, `manage_todo_task`, `remember_user_fact`): Tự động thực thi + đánh dấu cần hiển thị trong nhật ký hoạt động.
    - `HIGH` (`delete_sandbox_file`, công cụ ghi từ MCP bên ngoài, hoặc bất kỳ công cụ chưa định danh nào — *fail-safe* về mức hạn chế): Sử dụng **MAF `FunctionInvocationContext` Middleware** (Bài 14) để chặn trước khi hàm chạy, lưu yêu cầu vào bảng `pending_approvals` trong SQLite và trả ngay mã `approval_id` về API response.
  - Khi bạn gọi `POST /api/v1/approvals/{approval_id}/decide`:
    - Nếu `approve`: thực thi công cụ đó, đưa kết quả vào lại `session` của Agent để hoàn tất câu trả lời.
    - Nếu `reject` kèm `reason`: đưa lý do từ chối vào `session` để Agent đề xuất phương án thay thế an toàn hơn (Revision Loop — Bài 06).
- [ ] **7.2. Chuỗi biên nhận mật mã chống sửa đổi (`ai_agent/app/security/receipts.py` — Bài 18)**:
  - Khi khởi động lần đầu, sinh cặp khóa Ed25519 bằng `pynacl` (`nacl.signing.SigningKey.generate()`), lưu khóa công khai để đối chiếu độc lập.
  - Mọi lần gọi tool và mọi quyết định `approve`/`reject` của bạn đều đi qua hàm tạo biên nhận:
    1. Băm tham số đầu vào và kết quả đầu ra thành `sha256` của bản chuẩn hóa **RFC 8785 (`jcs.canonicalize`)** (bảo vệ quyền riêng tư, không lộ nội dung nhạy cảm dạng thô trong log kiểm toán).
    2. Ghi kèm số thứ tự `sequence` và mã băm của biên nhận liền trước `previous_receipt_hash`.
    3. Ký trực tiếp bằng **PureEdDSA (Ed25519)** và ghi nối vào `data/audit_receipts.jsonl`.
  - API `GET /api/v1/audit/verify` đọc toàn bộ chuỗi và kiểm chứng offline tính toàn vẹn 100%.
- [ ] **7.3. Giám sát OpenTelemetry & Bộ kiểm thử chất lượng (`telemetry.py` & `tests/eval_suite.py` — Bài 10 & 16)**:
  - Bọc mỗi request bằng `agent_framework.observability.get_tracer()` để đo thời gian suy luận của Local LLM, số vòng gọi tool và tỷ lệ lỗi.
  - Xây dựng script `ai_agent/tests/eval_suite.py` gồm 12 kịch bản chuẩn (chào hỏi, nhớ thông tin chủ nhân, tra cứu RAG có trích dẫn, gọi chuỗi 2 tools, từ chối đọc file ngoài sandbox, kích hoạt cổng phê duyệt khi xóa file). Chạy script này như một **Offline Evaluation Gate** mỗi khi bạn đổi sang model local khác (ví dụ đổi giữa `hermes3:8b`, `qwen2.5:7b` hoặc nâng phiên bản).

#### Tiêu chí hoàn thành Phase 7
- Yêu cầu `ai_agent` xóa một file nháp trong sandbox → API trả về `status: "pending_approval"` kèm `approval_id`, file trên ổ cứng vẫn còn nguyên.
- Gọi API phê duyệt `approve` → File được xóa, biên nhận phê duyệt của người dùng và biên nhận hành động của Agent được liên kết mật mã trong `audit_receipts.jsonl`.
- Gọi `GET /api/v1/audit/verify` → Trả về `{"valid": true, "verified_receipts": ...}`.
- Chạy `pytest` và `python ai_agent/tests/eval_suite.py` đạt tỷ lệ vượt qua ≥ 85%.

---

## 6. Các Rủi Ro Thực Tế Khi Chạy Local AI & Giải Pháp Kỹ Thuật

| Vấn đề thường gặp với Local AI | Nguyên nhân gốc | Giải pháp thiết kế trong dự án `ai_agent` |
|---|---|---|
| **Model trả lời văn bản thường thay vì gọi Tool khi chat dài** | Cửa sổ ngữ cảnh mặc định của local server (2K–4K) bị đầy, cắt mất phần định nghĩa Tool Schema ở đầu prompt. | Cố định `PARAMETER num_ctx 16384` trong `Modelfile.ai-agent` **kết hợp** cơ chế tóm tắt cuốn chiếu lịch sử chat (Phase 4) và giới hạn độ dài đầu ra của mỗi tool (≤ 2000 ký tự). |
| **Quá nhiều công cụ (> 20–30 tools) làm model 7B–8B chọn nhầm** | Hiện tượng *Context Confusion* đã phân tích ở **Bài 12**. | Giữ bộ công cụ cốt lõi tinh gọn **6–10 công cụ** có docstring thật sắc nét; nếu kết nối nhiều MCP servers, lọc chỉ nạp nhóm công cụ liên quan theo ý định câu hỏi. |
| **Model sinh JSON tham số tool bị sai kiểu dữ liệu** | Model lượng tử hóa (Q4) đôi khi truyền `"5"` (string) thay vì `5` (int) hoặc gọi thiếu tham số tùy chọn. | Sử dụng kiểu dữ liệu Pydantic linh hoạt trên `@tool`, đặt giá trị mặc định rõ ràng, và dùng Middleware bắt `ValidationError` trả ngược thông báo sửa lỗi cho Local LLM tự gọi lại (Phase 6.3). |
| **Request đầu tiên bị chậm (Cold Start 5–15 giây)** | Ollama/LM Studio cần nạp trọng số model từ SSD lên RAM/VRAM sau thời gian nghỉ. | Cấu hình `keep_alive: "30m"` (hoặc ping nhẹ khi khởi động FastAPI `lifespan`) và luôn cung cấp endpoint SSE `/api/v1/chat/stream` để client nhận sự kiện ngay lập tức. |
| **Nghẽn luồng (Blocking Event Loop) trên FastAPI** | Thư viện `chromadb` và `sqlite3` mặc định chạy đồng bộ (synchronous I/O). | Bọc các thao tác ghi đĩa/truy vấn ChromaDB & SQLite trong `await asyncio.to_thread(...)` (kỹ thuật chuẩn từ `PersistentEventStore` ở **Bài 11**). |

---

## 7. Lộ Trình Cắt Lát Dọc: Đạt Bản MVP Chạy Được Ngay Trong Ngày Đầu

Để triển khai nhanh và thấy kết quả ngay, hãy chia dự án `ai_agent` thành **2 vòng lặp ngắn**:

### Vòng 1 — Bản MVP Cốt Lõi (Khoảng 60–90 phút)
1. Kéo model local (`ollama pull hermes3:8b` hoặc `qwen2.5:7b`) và đóng gói alias `ai-agent-llm` với `num_ctx 16384` (**Mục 2.2**).
2. Dựng bộ khung tối giản trong thư mục `ai_agent/` gồm 5 file: `app/core/config.py`, `app/core/llm_client.py`, `prompts/SOUL.md`, `app/tools/tasks_time.py` (2 công cụ đầu tiên), và `app/main.py` với 2 endpoints `GET /health` + `POST /api/v1/chat` (**Phase 1 + nửa đầu Phase 2 & 3**).
3. Mở terminal test ngay bằng `curl` hoặc trang `http://127.0.0.1:8000/docs` để thấy Backend **`ai_agent`** của riêng bạn trả lời và tự động gọi công cụ trên máy cục bộ!

### Vòng 2 — Hoàn Thiện `ai_agent` Thực Chiến (Theo thứ tự ưu tiên)
1. Gắn SQLite (`ai_agent.db`) lưu `AgentSession` + Bộ nhớ 3 tầng để Trợ lý nhớ mọi thứ về bạn (**Phase 2.2 & Phase 4**).
2. Gắn Sandbox File Tools + Local Agentic RAG với `ChromaDB` để Trợ lý đọc hiểu kho ghi chú/tài liệu riêng (**Phase 3 & Phase 5**).
3. Bổ sung SSE Streaming `/api/v1/chat/stream`, Cổng phê duyệt HITL + Biên nhận chữ ký số Ed25519 và đồ thị lập kế hoạch đa bước (**Phase 6 & Phase 7**).
