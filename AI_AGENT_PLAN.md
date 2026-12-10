# Kế Hoạch Chi Tiết Xây Dựng Dự Án `ai_agent` (Backend API + Local AI)

> **Mục tiêu dự án**: Xây dựng dự án **`ai_agent`** — một **Trợ lý AI Cá nhân & Nhóm nhỏ có Kiểm soát Truy cập** gồm **Backend API Service** kết hợp **Owner Console** gọn nhẹ tại `/ui` (sẵn sàng để điều hành trực quan trên trình duyệt hoặc call từ `curl`, Postman, Web/Mobile App, CLI, Bot Telegram/Discord), kết nối hoàn toàn với **Local LLM** chạy cục bộ trên máy (tối ưu mặc định CPU-first với `qwen2.5:3b` / `hermes3:3b` qua Ollama, dễ dàng nâng lên `7b`/`8b` hoặc trỏ sang endpoint `/v1` khác qua `.env`), vận dụng trọn vẹn kiến trúc chuẩn thực chiến từ khóa học **AI Agents for Beginners** (`Bài 00` – `Bài 18`) kết hợp nguyên tắc code tối giản **Ponytail** ([AGENTS.md](AGENTS.md)), từ điển miền ([GLOSSARY.md](GLOSSARY.md)) và các quyết định kiến trúc ([docs/adr/](docs/adr/)).

---

## Mục Lục

1. [Tổng Quan Kiến Trúc & Ánh Xạ Kiến Thức Khóa Học](#1-tổng-quan-kiến-trúc--ánh-xạ-kiến-thức-khóa-học)
2. [Chuẩn Bị Hạ Tầng Local LLM (Không Cần Fine-Tuning)](#2-chuẩn-bị-hạ-tầng-local-llm-không-cần-fine-tuning)
3. [Cấu Trúc Thư Mục Dự Án `ai_agent`](#3-cấu-trúc-thư-mục-dự-án-ai_agent)
4. [Thiết Kế Đặc Tả REST & SSE Streaming API (Backend Contract)](#4-thiết-kế-đặc-tả-rest--sse-streaming-api-backend-contract)
5. [Lộ Trình Triển Khai Chi Tiết 8 Giai Đoạn (Phases)](#5-lộ-trình-triển-khai-chi-tiết-8-giai-đoạn-phases)
   - [Phase 1: Môi trường, Local LLM Server & MAF Client Adapter](#phase-1-môi-trường-local-llm-server--maf-client-adapter)
   - [Phase 2: Khung FastAPI Backend, Quản lý Session bền vững & Persona (`SOUL.md`)](#phase-2-khung-fastapi-backend-quản-lý-session-bền-vững--persona-soulmd)
   - [Phase 3: Công cụ Cá nhân An toàn (Sandboxed Tools) & Kết nối Local MCP](#phase-3-công-cụ-cá-nhân-an-toàn-sandboxed-tools--kết-nối-local-mcp)
   - [Phase 4: Bộ nhớ Dài hạn 3 Tầng & Kỹ thuật Ngữ cảnh (Context Engineering)](#phase-4-bộ-nhớ-dài-hạn-3-tầng--kỹ-thuật-ngữ-cảnh-context-engineering)
   - [Phase 5: Kho Tri thức Cá nhân với Local Agentic RAG (`ChromaDB`)](#phase-5-kho-tri-thức-cá-nhân-với-local-agentic-rag-chromadb)
   - [Phase 6: Điều phối Đa bước (Planner → Executor → Reviewer) & Tự phản tư](#phase-6-điều-phối-đa-bước-planner--executor--reviewer--tự-phản-tư)
   - [Phase 7: Bảo mật HITL 3 Mức, Biên nhận Mật mã Ed25519 & Bộ Đánh giá Offline](#phase-7-bảo-mật-hitl-3-mức-biên-nhận-mật-mã-ed25519--bộ-đánh-giá-offline)
   - [Phase 8: Owner Console (`/ui`), Quản trị User Động & Giả lập Kiểm thử](#phase-8-owner-console-ui-quản-trị-user-động--giả-lập-kiểm-thử)
   - [Phase 9: Tra cứu Web Source Chống SSRF, Taint Lock, Learned Knowledge & Secret Guard](#phase-9-tra-cứu-web-source-chống-ssrf-taint-lock-learned-knowledge--secret-guard)
   - [Phase 10: Đường ống RAG 4 Khớp Cắm-Rút (`Parent-Child`), Tối ưu CPU & Lộ trình Mở rộng](#phase-10-đường-ống-rag-4-khớp-cắm-rút-parent-child-tối-ưu-cpu--lộ-trình-mở-rộng)
6. [Các Rủi Ro Thực Tế Khi Chạy Local AI & Giải Pháp Kỹ Thuật](#6-các-rủi-ro-thực-tế-khi-chạy-local-ai--giải-pháp-kỹ-thuật)
7. [Trình Tự Thực Thi Tuần Tự Không Đập Đi Xây Lại & Cột Mốc MVP](#7-trình-tự-thực-thi-tuần-tự-không-đập-đi-xây-lại--cột-mốc-mvp)

---

## 1. Tổng Quan Kiến Trúc & Ánh Xạ Kiến Thức Khóa Học

### 1.1. Triết lý thiết kế dự án `ai_agent`
- **Tách biệt lõi Agent Backend & Gắn kèm Owner Console 0-Build**: Toàn bộ trí tuệ, trạng thái hội thoại, bộ nhớ, kho tài liệu, công cụ và cổng phê duyệt bảo mật nằm gọn sau một lớp **REST + Server-Sent Events (SSE) API** viết bằng **FastAPI + Uvicorn**, đồng thời phục vụ trực tiếp **Owner Console** (`/ui/`) không bước build trên cùng tiến trình. Nhờ vậy cả **Owner Console**, Web/Desktop App, VS Code/Cursor MCP Wrapper hay Telegram Bot đều gọi chung vào một hợp đồng HTTP duy nhất mà không phải sửa logic Agent.
- **Độc lập mô hình & Tối ưu thực tế phần cứng (CPU-First Model-Agnostic Local AI)**: Dự án kết nối với bất kỳ Local LLM nào phát cổng chuẩn OpenAI (`/v1/chat/completions`). Trên máy chạy thuần CPU (như Intel Core i7-6700, 32 GB RAM, không GPU rời), hệ thống mặc định dùng model gọi hàm gọn nhẹ **`qwen2.5:3b`** hoặc **`hermes3:3b`** (`num_ctx = 8192`) để phản hồi nhanh hằng ngày, đồng thời chuyển sang `hermes3:8b` / `qwen2.5:7b` hoặc máy GPU khác chỉ bằng cấu hình `.env`. Áp dụng nguyên tắc thiết kế từ **Bài 17**: *"Để Local LLM đảm nhận việc hiểu ý định và chọn công cụ; để code Python, SQLite và ChromaDB gánh phần kiểm quyền, tra cứu & xử lý dữ liệu nặng"*.
- **Phân quyền tất định trước LLM (Deterministic Pre-LLM Access Control)**: Khởi đầu phục vụ một **Owner** mặc định (`user_id = "owner"`), nhưng đặt sẵn đường nối danh tính **User** và **Access Policy** (`private` | `restricted` | `public`) trên mọi bảng dữ liệu, phân vùng `Sandbox` và tài liệu RAG. Việc xét quyền luôn do tầng Python/SQLite/ChromaDB lọc cứng *trước khi* dữ liệu đi vào ngữ cảnh của LLM — tuyệt đối không giao việc xét quyền cho prompt của model (xem [ADR 0001](docs/adr/0001-pre-llm-access-control-and-user-seam.md)).
- **Quản lý phụ thuộc độc lập & Tinh gọn theo Ponytail**: Khai báo trực tiếp các gói thực dùng (`agent-framework-core`, `agent-framework-openai`, `agent-framework-orchestrations`, `fastapi`, `uvicorn`, `pydantic-settings`, `chromadb`, `mcp`, `httpx`, `pynacl`, `jcs`) trong `pyproject.toml` trên môi trường **Python 3.13**, loại bỏ hoàn toàn các SDK đám mây Azure không dùng tới; triển khai cuốn chiếu từng Phase, không viết code chờ hay lớp trừu tượng thừa.

### 1.2. Sơ đồ kiến trúc hệ thống `ai_agent`

```mermaid
flowchart TD
    Clients["Clients & Giao diện (Owner Console /ui · cURL · Web/Bot · MCP Wrapper)"]

    subgraph BE["Dự án ai_agent Backend (FastAPI + Uvicorn, Python 3.13)"]
        API["REST & SSE Endpoints (/api/v1/chat, /sessions, /memory, /knowledge, /approvals, /owner)"]
        Auth["Auth & Identity Seam: Bearer Token (.env + SQLite SHA-256) + Owner X-Act-As-User"]
        MW["Middleware Layer: Pre-LLM Access Policy + OTel Tracing + HITL Risk Gate + Receipts"]
        Router["CPU-Aware Router: Fast Single-Agent Default vs. Bounded Multi-Step Workflow"]

        subgraph MAFCore["Microsoft Agent Framework (MAF v1.26 Core)"]
            MainAgent["PersonalAssistant Agent (SOUL.md Persona)"]
            WF["WorkflowBuilder: Planner -> Executor (<=4 steps) -> Reviewer"]
            Adapter["OpenAIChatCompletionClient (Local /v1 Adapter)"]
        end

        subgraph Capabilities["4 Trụ Cột Năng Lực Cục Bộ (Cô lập theo User & Access Policy)"]
            Mem["Per-User 3-Tier Memory (AgentSession + Profile + SQLite FTS5)"]
            RAG["Hybrid Multilingual RAG (ChromaDB + FTS5 + Pre-LLM ACL Filter)"]
            Tools["Per-User Sandboxed Tools (workspace_sandbox/{user_id}/, Passive Tasks, Time)"]
            MCP["Owner-Only Local MCP Client Bridge (stdio / Streamable HTTP)"]
        end

        Audit["Tamper-Evident Audit Log (RFC 8785 JCS + Ed25519 + user_id & denied events)"]
    end

    subgraph LocalRuntime["Local AI Inference Server (On-Device)"]
        LLM["Local LLM & Multilingual Embeddings (qwen2.5:3b / hermes3:3b, num_ctx=8192 qua Ollama)"]
    end

    Clients -->|"HTTP JSON / SSE (+ Bearer Token)"| API
    API --> Auth
    Auth --> Router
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
| Hệ thống công cụ cá nhân an toàn | Bài 04, 17 | `@tool` + khóa phân vùng `resolve_sandbox_path(sandbox / user_id, ...)` + trần kết quả `≤ 1.500 ký tự` |
| Hỏi đáp kho tri thức đa ngôn ngữ có phân quyền | Bài 05, 09, 17 | Embedding đa ngôn ngữ cục bộ + **Hybrid Search (`ChromaDB` + `SQLite FTS5`)** + tự đồng bộ `Sandbox Note` + lọc cứng `Access Policy` trước LLM (tối đa 1 lần rewrite) |
| Cổng phê duyệt hành động nhạy cảm | Bài 06, 14, 16 | Phân loại rủi ro 3 tầng (`LOW`/`MEDIUM`/`HIGH`), đóng SSE ngay khi `approval_required`, tự hủy an toàn sau 15 phút hoặc khi có tin nhắn mới |
| Giải quyết yêu cầu phức tạp nhiều bước | Bài 07, 08, 09, 14 | Ưu tiên Agent đơn (`fast`); bật `WorkflowBuilder` (`Planner` → `Executor` ≤ 4 bước → `Reviewer`) khi `mode="plan"` hoặc tác vụ đa nguồn, tối đa 1 retry sửa lỗi tool |
| Mở rộng công cụ chuẩn mở | Bài 11, 17 | Kết nối Local MCP Server (`stdio` / `MCPStreamableHTTPTool`), khóa đặc quyền gọi MCP chỉ cho **Owner** |
| Quản lý cửa sổ ngữ cảnh 8K trên CPU | Bài 12 | `num_ctx = 8192`; nén cuốn chiếu (`Rolling Scratchpad Summary`) ngay ở ngưỡng **~3.500 tokens / 8–10 lượt** |
| Trí nhớ ngắn hạn & dài hạn theo `User` | Bài 13, 14 | `AgentSession.to_dict()` / `from_dict()` + hồ sơ `Profile` + `Episodic Facts` FTS5 tách biệt theo `user_id` |
| Giám sát, định tuyến & kiểm thử chất lượng | Bài 10, 16 | OpenTelemetry spans (`get_tracer`), CPU-aware Complexity Router, bộ `eval_suite.py` chặn lỗi hồi quy |
| Chống giả mạo lịch sử thực thi & từ chối quyền | Bài 18 | Chuỗi biên nhận `Receipt` (`jcs` + `Ed25519` + nối băm) ghi kèm `user_id` cho cả thực thi thành công, phê duyệt lẫn bị chặn quyền (`denied`) |

---

## 2. Chuẩn Bị Hạ Tầng Local LLM (Không Cần Fine-Tuning)

Để chạy AI 100% cục bộ trên máy của bạn, chúng ta kéo một **mô hình LLM đã được huấn luyện sẵn (Instruction & Tool-Use Tuned)** về chạy qua **Ollama** (khuyến nghị vì gọn nhẹ trên Windows), **LM Studio**, hoặc **Foundry Local**.

> **Lưu ý quan trọng — Không cần Fine-Tuning**: Bạn **không cần** huấn luyện lại trọng số mô hình (fine-tune). Các model như `qwen2.5:3b`, `hermes3:3b`, `hermes3:8b` hay `qwen2.5:7b` đã được huấn luyện sẵn kỹ năng gọi hàm (`Function Calling`). Mọi kiến thức, tài liệu và thói quen cá nhân của từng **User** sẽ được cung cấp tức thì thông qua 4 tầng: **System Prompt (`SOUL.md`)**, **Per-User Agent Memory (SQLite)**, **Hybrid Multilingual RAG (`ChromaDB` + `SQLite FTS5` có lọc `Access Policy`)**, và **Tools/MCP**.

### 2.1. Chọn Local LLM theo cấu hình phần cứng máy bạn

| Cấu hình phần cứng | Model khuyến nghị (Ollama / GGUF) | Lượng tử hóa (Quant) | Đặc điểm vận hành |
|---|---|---|---|
| **CPU-Only (như Intel Core i7-6700, 16–32 GB RAM, không GPU rời)** hoặc **VRAM ≤ 4 GB** *(Khuyến nghị mặc định trên máy hiện tại)* | `qwen2.5:3b` hoặc `hermes3:3b` | `Q4_K_M` (~2.0 GB) | Phản hồi nhanh trên CPU, gọi 6–10 công cụ chuẩn xác, vừa khít cửa sổ `num_ctx = 8192`. |
| **GPU rời 6–8 GB VRAM** | `hermes3:8b` hoặc `qwen2.5:7b` | `Q4_K_M` (~4.7–4.9 GB) | Cân bằng tốt khi có GPU rời: gọi tool chính xác, xuất JSON ổn định, suy luận đa bước sâu. |
| **GPU rời 12–16 GB VRAM** (RAM 32 GB+) | `hermes3:8b-llama3.1-q8_0` hoặc `qwen2.5:14b` | `Q8_0` / `Q4_K_M` | Độ chính xác cao, cực ít lỗi cú pháp JSON khi truyền tham số phức tạp. |
| **Workstation ≥ 48 GB VRAM / 64 GB Unified RAM** | `hermes3:70b` hoặc `qwen2.5:32b` | `Q4_K_M` | Năng lực suy luận tương đương model đám mây cỡ lớn. |

### 2.2. Cấu hình tham số Runtime trên Ollama (Cửa sổ Ngữ cảnh 8K Tối ưu CPU)

> **Lưu ý sống còn khi làm Agent với Local LLM trên CPU**: Mặc định Ollama giới hạn `num_ctx = 2048` hoặc `4096` tokens — quá nhỏ khi truyền System Prompt + 6–10 Tool JSON Schemas + kết quả RAG + lịch sử chat. Ngược lại, đặt `16384` trên máy thuần CPU không GPU rời sẽ làm chậm đáng kể bước nạp prompt (prefill). Cấu hình chuẩn CPU-first là **`num_ctx = 8192`** kết hợp nén lịch sử ở ngưỡng `3.500 tokens` (xem [ADR 0002](docs/adr/0002-cpu-first-llm-and-hybrid-multilingual-rag.md)):

1. **Kéo model gọi hàm và model embedding đa ngôn ngữ về máy**:
   ```powershell
   ollama pull qwen2.5:3b
   ollama pull bge-m3
   ```
   *(Có thể thay `qwen2.5:3b` bằng `hermes3:3b`, hoặc thay `bge-m3` bằng model embedding đa ngôn ngữ nhẹ hơn như `paraphrase-multilingual` tuỳ tốc độ mong muốn).*
2. **Tạo file `Modelfile.ai-agent` ngay tại gốc repo** để cấu hình tham số chạy cho Backend:
   ```dockerfile
   FROM qwen2.5:3b
   # Mở rộng cửa sổ ngữ cảnh lên 8K tokens tối ưu cho CPU + Tool Schemas + RAG + Memory
   PARAMETER num_ctx 8192
   # Giảm temperature để Function Calling và JSON output ổn định, ít bịa tham số
   PARAMETER temperature 0.2
   ```
3. **Tạo alias model cho dự án `ai_agent`**:
   ```powershell
   ollama create ai-agent-llm -f Modelfile.ai-agent
   ```
4. **Thông số kết nối chuẩn OpenAI `/v1`**:
   - Base URL: `http://localhost:11434/v1`
   - Model ID: `ai-agent-llm`
   *(Nếu chuyển sang máy có GPU hoặc dùng **LM Studio** / **Foundry Local**, chỉ cần đổi `LOCAL_LLM_BASE_URL` và `LOCAL_LLM_MODEL_ID` trong `.env`).*

---

## 3. Cấu Trúc Thư Mục Dự Án `ai_agent`

Dự án là một Git repository độc lập đặt phẳng ngay tại thư mục gốc, đi kèm từ điển miền chuẩn `GLOSSARY.md`, quy tắc code tối giản `AGENTS.md` và hồ sơ quyết định kiến trúc `docs/adr/`:

```text
/ (gốc repo ai_agent)
├── .env.example                    # Mẫu biến môi trường cho Local LLM, Auth & Whitelist thư mục
├── .env                            # Cấu hình chạy thật (bị chặn trong .gitignore & sandbox)
├── Modelfile.ai-agent              # Cấu hình runtime num_ctx 8192 & temperature 0.2 cho Ollama
├── pyproject.toml                  # Khai báo dependencies độc lập của ai_agent (Python 3.13)
├── AGENTS.md                       # Quy tắc code tối giản Ponytail
├── GLOSSARY.md                     # Từ điển ngôn ngữ miền chuẩn (Ubiquitous Language)
├── AI_AGENT_PLAN.md                # Tài liệu đặc tả kiến trúc & lộ trình triển khai
├── README.md                       # Hướng dẫn chạy Backend & tài liệu gọi API
│
├── docs/
│   ├── TECHNICAL_ARCHITECTURE.md   # Hồ sơ kiến trúc hiện trạng (As-Built) & 12 kỹ thuật cốt lõi
│   ├── INTEGRATION_AND_MCP_GUIDE.md# Cẩm nang quản lý Key, tích hợp REST/SSE & MCP 2 chiều
│   ├── GPU_UPGRADE_AND_MODEL_GUIDE.md # Cẩm nang nâng cấp máy chủ GPU & quy trình QLoRA -> GGUF
│   └── adr/                        # Architectural Decision Records (0001, 0002, 0003)
│
├── prompts/                        # Tách biệt Prompt khỏi code Python (Bài 06, 12)
│   ├── SOUL.md                     # Tính cách cốt lõi, nguyên tắc ứng xử, giới hạn an toàn của Assistant
│   ├── PLANNER.md                  # System prompt cho tác tử lập kế hoạch đa bước
│   └── REVIEWER.md                 # System prompt cho tác tử tự kiểm định (Metacognition)
│
├── data/                           # Toàn bộ dữ liệu cục bộ của ai_agent (không commit lên Git)
│   ├── ai_agent.db                 # SQLite: lưu Sessions, Per-User Memory (FTS5), Knowledge FTS5, Tasks, Approvals
│   ├── chroma/                     # ChromaDB Persistent: lưu vector đa ngôn ngữ kèm metadata Access Policy
│   ├── workspace_sandbox/          # Phân vùng tệp làm việc cô lập theo từng User
│   │   └── owner/                  # Sandbox mặc định của Owner (tự đồng bộ vào Knowledge Base)
│   ├── knowledge_uploads/          # Thư mục lưu tệp tài liệu tham khảo được upload qua API
│   ├── keys/                       # Cặp khóa Ed25519 để ký và kiểm chứng biên nhận Receipt
│   └── audit_receipts.jsonl        # Nhật ký chuỗi biên nhận mật mã bất biến (gồm cả sự kiện denied)
│
├── app/
│   ├── __init__.py
│   ├── main.py                     # Điểm khởi chạy FastAPI, lifespan, đăng ký routers
│   │
│   ├── core/
│   │   ├── config.py               # Quản lý cấu hình từ .env bằng Pydantic BaseSettings
│   │   ├── llm_client.py           # Khởi tạo OpenAIChatCompletionClient kết nối Local LLM (+ healthcheck)
│   │   └── telemetry.py            # Cấu hình OpenTelemetry spans, đếm latency & tool calls (Bài 10)
│   │
│   ├── api/                        # Tầng giao tiếp HTTP / SSE (không chứa logic nghiệp vụ sâu)
│   │   ├── deps.py                 # Xác thực Bearer Token (.env + SQLite SHA-256) & giả lập X-Act-As-User
│   │   ├── schemas.py              # Pydantic Request/Response DTOs chuẩn hóa cho mọi API
│   │   ├── routes_health.py        # GET /health (kiểm tra cả Backend lẫn Local LLM Server)
│   │   ├── routes_chat.py          # POST /api/v1/chat (đồng bộ) & POST /api/v1/chat/stream (SSE)
│   │   ├── routes_sessions.py      # CRUD phiên trò chuyện theo User (/api/v1/sessions)
│   │   ├── routes_memory.py        # CRUD bộ nhớ dài hạn & hồ sơ của User đang gọi (/api/v1/memory)
│   │   ├── routes_knowledge.py     # Nạp tài liệu (Owner-only) & tra cứu RAG có lọc Access Policy (/api/v1/knowledge)
│   │   ├── routes_security.py      # Duyệt Approval Request (/api/v1/approvals) & kiểm tra chữ ký (/audit)
│   │   └── routes_owner.py         # API quản trị toàn cục cho Owner Console (/api/v1/owner/*)
│   │
│   ├── agents/                     # Lõi điều phối Microsoft Agent Framework (MAF)
│   │   ├── assistant.py            # Khởi tạo Agent chính + lắp ghép Tools theo quyền User & Middleware
│   │   ├── router.py               # CPU-aware Router: ưu tiên fast single-agent, chọn lọc multi-step (Bài 16)
│   │   └── workflows.py            # Đồ thị WorkflowBuilder: Planner -> Executor (<=4 bước) -> Reviewer
│   │
│   ├── memory/                     # Quản trị Ngữ cảnh 8K & Trí nhớ 3 tầng theo User (Bài 12, 13)
│   │   ├── db.py                   # Kết nối SQLite + khởi tạo bảng users, sessions, memories, knowledge, approvals
│   │   ├── session_store.py        # Serialize/Deserialize AgentSession + nén cuốn chiếu ở ngưỡng 3.500 tokens
│   │   └── memory_store.py         # Quản lý Profile & Episodic Facts theo user_id (remember/recall/forget)
│   │
│   ├── rag/                        # Hybrid Multilingual Agentic RAG + Pre-LLM Access Policy (Bài 05, 17)
│   │   ├── ingestor.py             # Kiểm tra ALLOWED_INGEST_DIRS, chunking & đồng bộ sửa/xóa Access Policy
│   │   └── retriever.py            # Hybrid Search (ChromaDB Vector + SQLite FTS5) lọc cứng theo User trước LLM
│   │
│   ├── tools/                      # Kho công cụ của ai_agent (Bài 04, 11, 17)
│   │   ├── sandbox.py              # resolve_sandbox_path() khóa phân vùng workspace_sandbox/{user_id}/
│   │   ├── notes_files.py          # Đọc/ghi/xóa Sandbox Note (trần 1.500 ký tự) + tự đồng bộ sang Knowledge Base
│   │   ├── tasks_time.py           # Quản lý Task thụ động có due_date theo user_id & thời gian hệ thống
│   │   └── mcp_bridge.py           # Cầu nối Local MCP Servers (chỉ mở cho Owner)
│   │
│   └── security/                   # Lớp Danh tính, Phân quyền, Phê duyệt & Chống giả mạo (Bài 06, 14, 18)
│       ├── access_policy.py        # Kiểm tra quyền Owner/User, giả lập Principal và lọc Access Policy trước LLM
│       ├── user_store.py           # Quản lý bảng users băm token SHA-256, cấp/xoay khóa & xóa User đồng bộ
│       ├── reset_owner_key.py      # Tiện ích CLI cục bộ khôi phục khóa đăng nhập Owner khi quên
│       ├── risk_gate.py            # Phân loại Risk Tier 3 mức + tự hủy Approval Request quá hạn/chuyển lượt
│       └── receipts.py             # Ký số RFC 8785 JCS + Ed25519 (ghi kèm user_id, impersonated_by & denied)
│
├── ui/                             # Owner Console thuần HTML5/CSS/ES Modules (0 bước build, phục vụ tại /ui)
│   ├── index.html                  # Khung đăng nhập Owner, 6 phân khu giám sát & cửa sổ Test Chat
│   ├── styles.css                  # Giao diện quản trị tối giản, rõ ràng, hoạt động 100% offline
│   └── app.js                      # Logic gọi REST/SSE API, chuyển nóng model, giả lập User & duyệt HITL
│
└── tests/                          # Kiểm thử tự động 2 lớp (60 In-Process Tests + 12 Live Eval Scenarios)
    ├── test_user_store.py          # Kiểm thử bảng users SHA-256, khóa/xoay token, xóa User đồng bộ & CLI reset
    ├── test_owner_console.py       # Kiểm thử /ui/, bootstrap khóa Owner, giả lập X-Act-As-User & DB Inspector
    ├── test_access_policy.py       # Kiểm thử ma trận phân quyền Pre-LLM Access Policy (private/restricted/public)
    ├── test_rag_ingestor.py        # Kiểm thử nạp .md/.txt/.pdf vào ChromaDB + SQLite FTS5
    ├── test_rag_retriever.py       # Kiểm thử Hybrid Search (Vector + FTS5 RRF) có lọc quyền trước LLM
    ├── test_risk_gate.py           # Kiểm thử cổng HITL 3 mức, đóng SSE tức thì & tự giải phóng phiên
    ├── test_receipts.py            # Kiểm thử ký số và xác thực chuỗi biên nhận RFC 8785 JCS + Ed25519
    ├── test_*.py                   # Các bộ unit & contract tests còn lại cho config, session, memory, router, workflow
    └── eval_suite.py               # Bộ 12 kịch bản đánh giá chất lượng Local LLM thực tế (Evaluation Gate)
```

---

## 4. Thiết Kế Đặc Tả REST & SSE Streaming API (Backend Contract)

Vì giai đoạn đầu `ai_agent` hoạt động ở dạng **Backend để call**, hợp đồng API (API Contract) và quy tắc định danh được chuẩn hóa ngay từ đầu:
- **Quy tắc định danh `User` an toàn**: Không một endpoint nào nhận `user_id` tự khai từ JSON body hay query string. Khi chạy cục bộ trên loopback `127.0.0.1` chưa cấu hình khóa trong `API_TOKENS` hay bảng `users`, mọi request mặc định ánh xạ về `user_id = "owner"`. Ngay khi **Owner** khởi tạo khóa trên **Owner Console** (`/ui/`) hoặc khai báo `API_TOKENS`, toàn bộ `/api/v1/*` bắt buộc xác thực qua header `Authorization: Bearer <token>`; riêng **Owner** có thể đính kèm `X-Act-As-User: <user_id>` để giả lập kiểm thử phân quyền kèm dấu vết `"impersonated_by": "owner"` trong **Receipt** (xem [ADR 0003](docs/adr/0003-owner-console-dynamic-auth-and-impersonation.md)).

### 4.1. Danh mục Endpoints

| Nhóm | Method & Đường dẫn | Chức năng chính |
|---|---|---|
| **Hệ thống & UI** | `GET /health` · `GET /ui/` | Kiểm tra trạng thái SQLite/Ollama (`/v1/models`), độ trễ ping; phục vụ giao diện điều hành **Owner Console** 100% offline tại `/ui/`. |
| **Hội thoại** | `POST /api/v1/chat` | Gửi tin nhắn dưới danh tính **User** hiện hành và nhận phản hồi JSON (câu trả lời, tool đã dùng, nguồn RAG hợp lệ theo `Access Policy`, `session_id`, hoặc `Approval Request` nếu chạm mức `HIGH`). |
| **Hội thoại (Stream)** | `POST /api/v1/chat/stream` | Trả về luồng **SSE (`text/event-stream`)**: token văn bản, sự kiện gọi tool, tiến độ `stage` và hoàn tất. Nếu gặp hành động mức `HIGH`, phát sự kiện `approval_required` (kèm `approval_id`) rồi **đóng kết nối SSE ngay**. |
| **Phiên (Sessions)** | `GET / DELETE /api/v1/sessions*` | Liệt kê, xem lịch sử tin nhắn + bản tóm tắt ngữ cảnh, hoặc xóa `Session` thuộc riêng **User** đang gọi. |
| **Trí nhớ (Memory)** | `GET / POST / DELETE /api/v1/memory*` | Xem hồ sơ `Profile` và ký ức FTS5 (`?q=...`), nạp thêm sự thật/sở thích, hoặc xóa ký ức (**Right to Forget**). |
| **Tri thức (RAG)** | `POST /api/v1/knowledge/ingest` · `/upload` | *(Chỉ **Owner**)* Nạp đường dẫn trong `ALLOWED_INGEST_DIRS` hoặc upload tệp `.md`/`.txt`/`.pdf`/`.json`/`.csv` (≤ 20 MB) vào **Knowledge Base** kèm `visibility` (`private` \| `restricted` \| `public`). |
| **Tri thức (RAG)** | `POST /api/v1/knowledge/search` | Gọi trực tiếp bộ Hybrid Search (ChromaDB + FTS5 RRF) đã áp bộ lọc `Access Policy` của **User** đang gọi. |
| **Phê duyệt (HITL)** | `GET /api/v1/approvals/pending` · `POST /approvals/{id}/decide` | Xem danh sách `Approval Request` đang chờ và gửi quyết định `approve` / `reject` để tiếp tục `Session`. |
| **Kiểm toán (Audit)** | `GET /api/v1/audit/verify` | *(Chỉ **Owner**)* Kiểm chứng chữ ký Ed25519 và tính liên tục chuỗi băm trên toàn bộ `audit_receipts.jsonl`. |
| **Điều hành (Owner)** | `/api/v1/owner/*` (`auth`, `overview`, `models`, `users`, `sessions`, `knowledge`, `approvals`, `receipts`, `db/tables`) | *(Chỉ **Owner**)* Thiết lập/đăng nhập khóa `Owner`, xem/chuyển nóng Model Chat Ollama, CRUD `User` & xoay khóa `SHA-256`, sửa `Access Policy` đồng bộ SQLite+Chroma, và duyệt bảng SQLite chỉ-đọc. |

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

## 5. Lộ Trình Triển Khai Chi Tiết 8 Giai Đoạn (Phases)

Thực hiện tuần tự từng Phase. Kết thúc mỗi Phase đều có một mốc kiểm chứng bằng `curl` hoặc script test rõ ràng trước khi bước sang Phase kế tiếp.

---

### Phase 1: Môi trường, Local LLM Server & MAF Client Adapter
*(Áp dụng kiến thức: Bài 00, Bài 01, Bài 02, Bài 14, Bài 17)*

#### Công việc cần thực hiện
- [x] **1.1. Khởi tạo môi trường ảo khóa ở Python 3.13 và cài đặt từ `pyproject.toml`**:
  ```powershell
  py -3.13 -m venv .venv
  .\.venv\Scripts\Activate.ps1
  pip install -e ".[dev]"
  ```
  *(Dùng Python 3.13 để đảm bảo đầy đủ prebuilt wheels trên Windows cho `chromadb`, `onnxruntime`, `pynacl`; chỉ khai báo đúng các gói `ai_agent` sử dụng trong `pyproject.toml`, không kéo các gói Azure Cloud không dùng).*
- [x] **1.2. Thiết lập file `.env` tại gốc repo**:
  ```dotenv
  # Kết nối Local LLM & Multilingual Embedding chuẩn OpenAI /v1 (Ollama: 11434)
  LOCAL_LLM_BASE_URL="http://localhost:11434/v1"
  LOCAL_LLM_API_KEY="local-not-required"
  LOCAL_LLM_MODEL_ID="ai-agent-llm"
  LOCAL_EMBEDDING_MODEL_ID="bge-m3"
  LOCAL_LLM_TIMEOUT_SECONDS=120

  # Đường dẫn dữ liệu cục bộ & Hàng rào thư mục nạp tri thức
  DATA_DIR="./data"
  SANDBOX_DIR="./data/workspace_sandbox"
  ALLOWED_INGEST_DIRS="./data/knowledge_uploads"

  # Cấu hình mạng & xác thực (để trống API_TOKENS khi chạy đơn chủ nhân trên 127.0.0.1)
  BACKEND_HOST="127.0.0.1"
  BACKEND_PORT=8000
  API_TOKENS=""
  ```
- [x] **1.3. Viết Adapter kết nối MAF với Local LLM (`app/core/llm_client.py`)**:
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
- [x] **2.1. Xây dựng nhân cách cốt lõi trong `prompts/SOUL.md`** (theo khung System Message 4 bước ở Bài 06):
  - Xác định rõ vai trò: *Trợ lý AI riêng tư (`ai_agent`), chạy cục bộ, tôn trọng ranh giới quyền hạn của từng `User`*.
  - Quy tắc vàng: (1) Ưu tiên tra cứu công cụ/bộ nhớ/tài liệu trước khi suy đoán; (2) Nếu không chắc chắn hoặc không tìm thấy tài liệu trong phạm vi quyền hiện tại, nói rõ giới hạn thông tin (*Transparency* — Bài 03); (3) Không bao giờ tự ý thực hiện thao tác phá hủy dữ liệu khi chưa được phép (*Control* — Bài 03); (4) Trả lời súc tích, đúng trọng tâm, mặc định bằng ngôn ngữ người dùng đang hỏi.
- [x] **2.2. Đường nối danh tính `User` (`app/api/deps.py`) & Lưu trữ bền vững `AgentSession` (`app/memory/session_store.py`)**:
  - Mọi request đi qua dependency xác định `current_user` (`user_id = "owner"` khi chạy local không bật `API_TOKENS`, hoặc tra cứu từ Bearer Token khi bật; từ chối `401` nếu token sai).
  - Sử dụng tính năng serialize gốc của MAF v1.26 (Bài 14):
    ```python
    import json
    from agent_framework import AgentSession

    def serialize_session(session: AgentSession) -> str:
        return json.dumps(session.to_dict(), ensure_ascii=False)

    def deserialize_session(raw_json: str) -> AgentSession:
        return AgentSession.from_dict(json.loads(raw_json))
    ```
  - Lưu vào bảng `sessions(session_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, title TEXT, state_json TEXT, summary TEXT, updated_at TEXT)` trong `data/ai_agent.db` (luôn lọc `WHERE user_id = ?`). Nhờ vậy khi tắt/bật lại Backend Uvicorn, cuộc trò chuyện nối tiếp liền mạch và không bao giờ lẫn phiên giữa các `User`!
- [x] **2.3. Mở các endpoints nền tảng trên FastAPI (`app/main.py`, `routes_health.py`, `routes_chat.py`, `routes_sessions.py`)**:
  - Hỗ trợ cả `POST /api/v1/chat` (`await agent.run(prompt, session=session)`) lẫn `POST /api/v1/chat/stream` sử dụng `StreamingResponse(..., media_type="text/event-stream")` bọc vòng lặp `async for update in agent.run(prompt, session=session, stream=True):`.

#### Tiêu chí hoàn thành Phase 2
- Từ gốc repo, khởi động server: `uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload`.
- Mở trang Swagger OpenAPI có sẵn của FastAPI tại `http://127.0.0.1:8000/docs` hoặc dùng `curl`:
  - Gửi lượt chat 1 kèm `session_id="test1"` giới thiệu tên bạn.
  - Tắt hoàn toàn tiến trình `uvicorn`, bật lại, gửi lượt chat 2 với cùng `session_id="test1"` hỏi *"Tôi tên là gì?"* → `ai_agent` trả lời chính xác!

---

### Phase 3: Công cụ Cá nhân An toàn (Sandboxed Tools) & Kết nối Local MCP
*(Áp dụng kiến thức: Bài 04, Bài 11, Bài 17)*

#### Công việc cần thực hiện
- [x] **3.1. Lớp khóa phân vùng `Sandbox` theo từng `User` (`app/tools/sandbox.py`)** (bắt buộc theo Bài 17 & ADR 0001):
  - Mỗi `User` được cô lập cứng trong thư mục con `data/workspace_sandbox/{user_id}/` (mặc định của Owner là `data/workspace_sandbox/owner/`). Chặn tuyệt đối Path Traversal (`../../`) và chặn truy cập các mẫu tên/đuôi tệp nhạy cảm (`.env`, `.git`, `.ssh`, `keys/`, `*.pem`, `*.key`, `*.db`):
    ```python
    from pathlib import Path

    BLOCKED_NAMES = {".env", ".git", ".ssh", "keys", "ai_agent.db"}
    BLOCKED_SUFFIXES = {".pem", ".key", ".db"}

    def resolve_user_sandbox_path(sandbox_base: Path, user_id: str, relative_path: str) -> Path:
        user_root = (sandbox_base / user_id).resolve()
        user_root.mkdir(parents=True, exist_ok=True)
        target = (user_root / relative_path).resolve()
        if target != user_root and user_root not in target.parents:
            raise PermissionError(f"Truy cập bị từ chối: '{relative_path}' nằm ngoài vùng sandbox của bạn.")
        rel_parts = target.relative_to(user_root).parts
        if any(part in BLOCKED_NAMES for part in rel_parts) or target.suffix.lower() in BLOCKED_SUFFIXES:
            raise PermissionError(f"Truy cập bị từ chối tới tài nguyên được bảo vệ: '{relative_path}'.")
        return target
    ```
- [x] **3.2. Bộ công cụ cốt lõi tinh gọn cho model 3B (`notes_files.py` & `tasks_time.py`)**:
  - Khai báo bằng `@tool` + `Annotated[type, Field(description=...)]` (giữ tổng số công cụ hoạt động ≤ 8–10 công cụ, kết quả trả về cắt gọn **≤ 1.500 ký tự** để bảo vệ cửa sổ 8K):
    1. `get_current_datetime()` — Lấy ngày, giờ, thứ hiện tại theo múi giờ máy.
    2. `list_sandbox_files(sub_dir: str = ".")` — Liệt kê tệp trong `workspace_sandbox/{user_id}/`.
    3. `read_sandbox_file(path: str)` — Đọc nội dung tệp văn bản trong sandbox của `User` (cắt tối đa 1.500 ký tự).
    4. `write_personal_note(filename: str, content: str, append: bool = True)` — Tạo hoặc ghi nối **Sandbox Note** Markdown (mặc định gắn `owner_id = user_id`, `visibility = "private"` và tự động đồng bộ vào **Knowledge Base** khi Phase 5 bật).
    5. `delete_sandbox_file(path: str)` — Xóa tệp trong sandbox của `User` *(mức rủi ro `HIGH` chờ duyệt ở Phase 7, đồng thời gỡ khỏi chỉ mục **Knowledge Base** sau khi xóa)*.
    6. `manage_todo_task(action: str, title: str = "", task_id: int = 0, due_date: str = "")` — Quản lý **Task** thụ động (thêm / liệt kê / hoàn thành đầu việc có hạn `due_date` trong SQLite gắn theo `user_id`; không chạy daemon bắn thông báo nền).
- [x] **3.3. Cầu nối mở rộng Local MCP khóa riêng cho `Owner` (`app/tools/mcp_bridge.py`)**:
  - Cho phép cấu hình trong `.env` danh sách MCP servers chạy cục bộ qua `stdio` hoặc `MCPStreamableHTTPTool`. Vì Local MCP chạy trực tiếp dưới quyền tài khoản hệ điều hành của chủ máy, các công cụ MCP **chỉ được gắn và cho phép thực thi khi `user_id == "owner"`** (với `User` khác sẽ không nạp vào danh sách tool và chặn cứng ở tầng kiểm quyền). Nếu không cấu hình MCP nào, hệ thống tự bỏ qua êm ái.

#### Tiêu chí hoàn thành Phase 3
- Gọi `POST /api/v1/chat` với câu lệnh: *"Hôm nay là thứ mấy? Hãy tạo giúp tôi một việc cần làm 'Ôn lại kiến trúc MCP' cho ngày mai và ghi một file ghi chú `ideas.md` tóm tắt 3 ý chính."* → `ai_agent` tự động chuỗi hóa 3 lần gọi tool (`get_current_datetime` → `manage_todo_task` → `write_personal_note`) và báo cáo kết quả.
- Thử truyền yêu cầu đọc `../../.env` → Tool từ chối an toàn, không làm sập server.

---

### Phase 4: Bộ nhớ Dài hạn 3 Tầng & Kỹ thuật Ngữ cảnh (Context Engineering)
*(Áp dụng kiến thức: Bài 12, Bài 13)*

Đây là phần biến một chatbot gọi hàm thông thường thành một **Trợ lý Riêng thực thụ** hiểu bạn qua thời gian dài sử dụng mà không cần fine-tune model.

#### Công việc cần thực hiện
- [x] **4.1. Thiết kế Bộ nhớ 3 Tầng cô lập theo `user_id` (`app/memory/memory_store.py`)**:
  1. **Tầng 1 — Hồ sơ Cố định của từng `User` (`user_profiles`)**: Lưu các thuộc tính cốt lõi gắn với `user_id` (Tên, vai trò/công việc, ngôn ngữ, phong cách giải thích ưa thích, công nghệ đang dùng). Được ghép gọn (~150–250 tokens) vào đầu ngữ cảnh phiên của đúng `User` đó.
  2. **Tầng 2 — Trí nhớ Sự kiện & Sở thích Dài hạn (SQLite + FTS5)**: Lưu trong bảng `memories(id, user_id, category, fact, tags, created_at)` kết hợp chỉ mục tìm kiếm toàn văn `memories_fts`, luôn lọc cứng `WHERE user_id = ?`. Cung cấp 3 `@tool`:
     - `remember_user_fact(category: str, fact: str)` — Lưu thông tin đáng nhớ về `User` hiện tại (kiểm tra độ dài & tránh trùng lặp để chống *Context Poisoning* — Bài 12).
     - `recall_user_facts(query: str)` — Tìm lại ký ức của riêng `User` hiện tại trước khi tư vấn cá nhân hóa.
     - `forget_user_fact(memory_id: int)` — Xóa ký ức lỗi thời thuộc `User` hiện tại.
  3. **Tầng 3 — Working Memory & Nén Ngữ cảnh Cuốn chiếu cho cửa sổ 8K (`session_store.py`)**:
     - Theo dõi ước lượng số lượt chat / tổng tokens trong một `session_id`. Khi một phiên vượt quá ngưỡng **`> 8–10 lượt` hoặc `> 3.500 tokens`**, kích hoạt bước nén các lượt cũ thành bản `Rolling Scratchpad Summary` để tổng ngữ cảnh (System Prompt + Tool Schemas + RAG + History) luôn nằm gọn dưới trần `num_ctx = 8192`, không bao giờ làm đứt định nghĩa công cụ.
- [x] **4.2. Mở API quản trị trực tiếp `routes_memory.py`** (`GET / POST / DELETE /api/v1/memory`) phạm vi theo `current_user`.

#### Tiêu chí hoàn thành Phase 4
- Ở `session_A`, bạn nói: *"Hãy nhớ rằng tôi là Backend Developer, đang làm việc trên Windows và thích ví dụ bằng FastAPI."* → `ai_agent` gọi `remember_user_fact`.
- Sang một phiên hoàn toàn mới `session_B`, bạn hỏi: *"Gợi ý cho tôi cách tổ chức cấu trúc project mới."* → `ai_agent` tự tra cứu hồ sơ/ký ức và gợi ý cấu trúc chuẩn FastAPI trên Windows.

---

### Phase 5: Kho Tri thức Đa ngôn ngữ với Hybrid RAG & Phân quyền Trước LLM
*(Áp dụng kiến thức: Bài 05, Bài 09, Bài 17, ADR 0001 & ADR 0002)*

#### Công việc cần thực hiện
- [x] **5.1. Bộ nạp an toàn, tự đồng bộ `Sandbox Note` & gắn `Access Policy` (`app/rag/ingestor.py`)**:
  - **Hàng rào đường dẫn nạp**: Chỉ **Owner** mới được gọi `POST /api/v1/knowledge/ingest`; chỉ chấp nhận tệp upload vào `data/knowledge_uploads/` hoặc đường dẫn cục bộ nằm trong danh sách trắng `ALLOWED_INGEST_DIRS` (cộng với `data/workspace_sandbox/`), đồng thời áp dụng cùng bộ lọc cấm tệp nhạy cảm (`.env`, `.git`, `.ssh`, `keys/`, `*.pem`, `*.key`, `*.db`) như `sandbox.py`.
  - **Tự động đồng bộ `Sandbox Note`**: Mỗi khi `write_personal_note` hoặc `delete_sandbox_file` hoàn tất trong `workspace_sandbox/{user_id}/`, hệ thống tự động cập nhật/xóa các chunk tương ứng trong **Knowledge Base** với `owner_id = user_id` và `visibility = "private"`.
  - **Chunking & Embedding đa ngôn ngữ Việt–Anh (`.md`, `.txt`, `.pdf`)**: Hỗ trợ trọn gói `.md`, `.txt` và `.pdf` (qua `pypdf`). Chia đoạn theo tiêu đề Markdown / số trang PDF kết hợp cửa sổ trượt ~700 ký tự (overlap 100 ký tự). Gọi trực tiếp endpoint `/v1/embeddings` của Ollama với model **`bge-m3`** qua `httpx` và mở ChromaDB với `embedding_function=None` (tránh hoàn toàn việc tải `onnxruntime` / `all-MiniLM-L6-v2` tiếng Anh mặc định trong tiến trình Python), đồng thời ghi bản văn bản vào bảng chỉ mục từ khóa **SQLite FTS5** (`knowledge_chunks_fts`).
  - Mỗi chunk lưu metadata bắt buộc: `{"source_file": ..., "section": ..., "owner_id": ..., "visibility": "private|restricted|public", "allowed_users": ...}`. Dùng `asyncio.to_thread(...)` cho các thao tác I/O đồng bộ.
- [x] **5.2. Công cụ truy xuất Hybrid Search lọc quyền tất định trước LLM (`app/rag/retriever.py`)**:
  - Cung cấp `@tool def search_personal_knowledge(query: str, top_k: int = 4) -> str` kết hợp điểm xếp hạng từ **ChromaDB Vector** (ngữ nghĩa Việt–Anh) và **SQLite FTS5** (khớp chính xác mã định danh, tên hàm, con số).
  - **Lọc `Access Policy` cứng trước LLM**: Truy vấn SQLite/Chroma luôn đính kèm điều kiện quyền của `current_user` (`owner_id == current_user OR visibility == 'public' OR current_user IN allowed_users`). Những tài liệu `current_user` không có quyền sẽ bị loại bỏ hoàn toàn trước khi trả kết quả về cho Agent (tối đa 1.500 ký tự).
  - Cho phép Agent tự viết lại câu truy vấn tối đa **1 lần** nếu lần tìm đầu tiên không có đoạn trích nào vượt ngưỡng liên quan.
- [x] **5.3. Mở API `/api/v1/knowledge/ingest` (Owner-only) và `/api/v1/knowledge/search` (lọc theo quyền `current_user`)**.

#### Tiêu chí hoàn thành Phase 5
- Gọi `POST /api/v1/knowledge/ingest` trỏ vào tài liệu cá nhân của bạn (ví dụ nạp các file ghi chú kỹ thuật hoặc `STUDY_GUIDE.md`).
- Hỏi câu hỏi chuyên sâu qua `/api/v1/chat`: `ai_agent` tự động tra cứu ChromaDB, tổng hợp câu trả lời chính xác và đính kèm trích dẫn file nguồn trong mảng `citations`.

---

### Phase 6: Điều phối Đa bước Tiết kiệm CPU (Planner → Executor → Reviewer) & Tự phản tư
*(Áp dụng kiến thức: Bài 07, Bài 08, Bài 09, Bài 14, Bài 16 & ADR 0002)*

Trên CPU không GPU rời với model 3B, việc chạy 3 tác tử nối tiếp cho mọi câu hỏi sẽ làm tăng độ trễ không cần thiết. Do đó hệ thống ưu tiên **Agent đơn (`fast`)** làm mặc định và chỉ kích hoạt **MAF Workflow** có trần giới hạn bước cho các bài toán tổng hợp đa nguồn thực sự.

#### Công việc cần thực hiện
- [x] **6.1. Bộ định tuyến tiết kiệm CPU (`app/agents/router.py` — Bài 16)**:
  - Mặc định `mode == "fast"` và phần lớn yêu cầu `mode == "auto"` thông thường → chạy thẳng `PersonalAssistant` đơn để phản hồi tức thì.
  - Chỉ chuyển sang đồ thị `WorkflowBuilder` khi client truyền rõ `mode == "plan"` **hoặc** khi `mode == "auto"` phát hiện yêu cầu phức hợp đòi hỏi phối hợp nhiều nguồn/nhiều giai đoạn rõ rệt.
- [x] **6.2. Đồ thị 3 tác tử có trần bước trên cùng một Local LLM (`app/agents/workflows.py`)**:
  - Cùng dùng chung `local_chat_client`, khởi tạo 3 `AgentExecutor` nhẹ với System Prompt chuyên biệt:
    1. **`PlannerAgent`**: Không gắn tool thực thi; phân rã yêu cầu thành `AssistantPlan(goal: str, steps: list[PlanStep])` với trần **tối đa 4 bước (`len(steps) <= 4`)**.
    2. **`ExecutorAgent`**: Chỉ gắn các công cụ hợp lệ với quyền của `current_user`, thực thi tuần tự từng `PlanStep`.
    3. **`ReviewerAgent` (Metacognition — Bài 09)**: Đối chiếu kết quả với yêu cầu gốc và kiểm tra trích dẫn nguồn trước khi xuất câu trả lời cuối.
  - Kết nối bằng `WorkflowBuilder(start_executor=planner).add_edge(planner, executor_agent).add_edge(executor_agent, reviewer).build()` và phát sự kiện tiến độ qua SSE (`planning`, `executing`, `reviewing`).
- [x] **6.3. Xử lý lỗi công cụ tự phục hồi có giới hạn (`Self-Healing Tool Wrapper` — Bài 09)**:
  - Bắt ngoại lệ bên trong `@tool` / Middleware và trả về chuỗi hướng dẫn sửa lỗi gọn rõ (giới hạn tự gọi sửa lỗi **tối đa 1 lần retry** cho mỗi tool bị lỗi để tránh vòng lặp vô tận trên model 3B).

#### Tiêu chí hoàn thành Phase 6
- Gửi một yêu cầu phức tạp với `"mode": "plan"` vào `/api/v1/chat/stream`: quan sát luồng SSE lần lượt xuất kế hoạch có cấu trúc từ `PlannerAgent`, các bước gọi tool từ `ExecutorAgent`, và bản tổng hợp đã kiểm duyệt từ `ReviewerAgent`.

---

### Phase 7: Bảo mật HITL 3 Mức, Biên nhận Mật mã Ed25519 & Bộ Đánh giá Offline
*(Áp dụng kiến thức: Bài 06, Bài 10, Bài 14, Bài 16, Bài 18)*

#### Công việc cần thực hiện
- [x] **7.1. Cổng phê duyệt Human-in-the-Loop 3 tầng rủi ro & Tự giải phóng `Session` (`app/security/risk_gate.py`)**:
  - Gắn nhãn `Risk Tier` cho từng công cụ (Bài 06):
    - `LOW` (`get_current_datetime`, `list_sandbox_files`, `read_sandbox_file`, `search_personal_knowledge`, `recall_user_facts`): Tự động thực thi trong phạm vi quyền của `User`.
    - `MEDIUM` (`write_personal_note`, `manage_todo_task`, `remember_user_fact`, `forget_user_fact`): Tự động thực thi trong phân vùng riêng của `User` + đánh dấu trong nhật ký hoạt động.
    - `HIGH` (`delete_sandbox_file`, công cụ ghi từ Local MCP bên ngoài, hoặc bất kỳ công cụ chưa định danh nào — *fail-safe*): Sử dụng **MAF `FunctionInvocationContext` Middleware** chặn trước khi chạy, lưu `Approval Request` (hạn `expires_at` mặc định **15 phút**) vào bảng `pending_approvals` trong SQLite.
  - **Vòng đời chống kẹt kết nối & chống hỏng lịch sử `/v1/chat/completions`**:
    - Trên luồng SSE (`/api/v1/chat/stream`), phát sự kiện `approval_required` kèm `approval_id` rồi **đóng kết nối HTTP ngay** (không giữ socket treo chờ).
    - Nếu `Approval Request` quá hạn 15 phút hoặc `User` gửi luôn một tin nhắn mới vào cùng `session_id` khi chưa gọi `/decide`, hệ thống **tự động chuyển trạng thái sang `expired`/`cancelled`** và chèn kết quả tool giả lập an toàn (*"Hành động đã bị hủy do quá hạn hoặc người dùng chuyển sang yêu cầu mới"*) vào `AgentSession` trước khi chạy lượt chat mới.
    - Các phê duyệt nhạy cảm cấp hệ thống/MCP khóa cứng chỉ dành cho **Owner**.
- [x] **7.2. Chuỗi biên nhận mật mã chống sửa đổi (`app/security/receipts.py` — Bài 18)**:
  - Khi khởi động lần đầu, sinh cặp khóa Ed25519 bằng `pynacl` (`nacl.signing.SigningKey.generate()`), lưu khóa công khai để đối chiếu độc lập.
  - Mọi lần gọi tool, mọi quyết định `approve`/`reject`, **và cả mọi thao tác bị từ chối quyền/sandbox (`outcome: "denied"`)** đều đi qua hàm tạo biên nhận (đồng bộ hóa tuần tự qua `asyncio.Lock`):
    1. Ghi rõ `user_id`, `tool_name`, `outcome` (`executed` | `denied` | `pending_approval` | `approved` | `rejected`) và băm `sha256(jcs.canonicalize(...))` của đầu vào/đầu ra để bảo vệ quyền riêng tư.
    2. Ghi kèm số thứ tự `sequence` và mã băm của biên nhận liền trước `previous_receipt_hash`.
    3. Ký bằng **PureEdDSA (Ed25519)** và ghi nối vào `data/audit_receipts.jsonl`.
  - API `GET /api/v1/audit/verify` (Owner-only) đọc toàn bộ chuỗi và kiểm chứng offline tính toàn vẹn 100%.
- [x] **7.3. Giám sát OpenTelemetry & Bộ kiểm thử chất lượng (`telemetry.py` & `tests/eval_suite.py` — Bài 10 & 16)**:
  - Bọc mỗi request bằng `agent_framework.observability.get_tracer()` để đo thời gian suy luận của Local LLM, số vòng gọi tool và tỷ lệ lỗi.
  - Xây dựng script `tests/eval_suite.py` gồm 12 kịch bản chuẩn (chào hỏi, nhớ thông tin theo `User`, tra cứu Hybrid RAG tiếng Việt có trích dẫn, chặn `User` không có quyền đọc tài liệu `private`/`restricted`, gọi chuỗi 2 tools, từ chối đọc file ngoài sandbox và ghi biên nhận `denied`, kích hoạt cổng phê duyệt khi xóa file). Chạy script này như một **Offline Evaluation Gate** mỗi khi đổi model local (ví dụ giữa `qwen2.5:3b`, `hermes3:3b`, `qwen2.5:7b`).

#### Tiêu chí hoàn thành Phase 7
- Yêu cầu `ai_agent` xóa một file nháp trong sandbox → API trả về `status: "pending_approval"` kèm `approval_id`, file trên ổ cứng vẫn còn nguyên; thử nhắn câu mới không cần duyệt → phiên không bị lỗi `400`, yêu cầu cũ tự hủy êm ái.
- Gọi API phê duyệt `approve` → File được xóa, chỉ mục RAG được dọn tương ứng, biên nhận phê duyệt và biên nhận thực thi được liên kết mật mã trong `data/audit_receipts.jsonl`.
- Gọi `GET /api/v1/audit/verify` → Trả về `{"valid": true, "verified_receipts": ...}`.
- Chạy `pytest` và `python tests/eval_suite.py` đạt tỷ lệ vượt qua ≥ 85%.

---

### Phase 8: Owner Console (`/ui`), Quản trị `User` Động & Giả lập Kiểm thử
*(Xem chi tiết quyết định kiến trúc tại [ADR 0003](docs/adr/0003-owner-console-dynamic-auth-and-impersonation.md))*

#### Công việc cần thực hiện
- [x] **8.1. Quản lý `User` động băm SHA-256 & Thiết lập khóa `Owner` lần đầu (`app/security/user_store.py`, `reset_owner_key.py`)**:
  - Lưu danh sách `User` và mã băm token SHA-256 trong bảng `users` của SQLite (tương thích ngược với `API_TOKENS` trong `.env`), tự bật bắt buộc xác thực Bearer Token trên toàn bộ `/api/v1/*` ngay khi có khóa được thiết lập.
- [x] **8.2. Giả lập `X-Act-As-User` khóa riêng cho `Owner` kèm dấu vết `impersonated_by` trong `Receipt`**:
  - Cho phép **Owner** test chat/tra cứu dưới quyền thật của bất kỳ **User** nào (`is_owner = False`) mà không cần lưu token dạng rõ, ghi nhận `"impersonated_by": "owner"` vào biên nhận `Ed25519`.
- [x] **8.3. Bộ API Quản trị `/api/v1/owner/*` (`app/api/routes_owner.py`)**:
  - Giám sát Ollama (`/api/tags`, `/api/ps`, `/api/show`) và đổi nóng Model Chat (khóa cứng `bge-m3`); CRUD `User` đồng bộ SQLite + ChromaDB + `Sandbox`; quản lý chéo `Session`, `Knowledge Document` (`Access Policy`), `Memory`, `Task`, `Approval Request`, `Receipt` và trình duyệt bảng SQLite chỉ-đọc (che trường `token_hash`).
- [x] **8.4. Giao diện `Owner Console` 0-build tại `ui/` gắn trực tiếp vào FastAPI `/ui`**:
  - Hoạt động 100% offline trên cùng tiến trình `uvicorn`, tích hợp màn hình thiết lập/đăng nhập **Owner**, 6 phân khu quản trị toàn hệ thống và cửa sổ **Test Chat** hỗ trợ SSE streaming, giả lập `User` và phê duyệt HITL trực tiếp trong khung hội thoại.

---

### Phase 9: Tra cứu Web Source Chống SSRF, Taint Lock, Learned Knowledge & Secret Guard
*(Xem chi tiết quyết định kiến trúc tại [ADR 0004](docs/adr/0004-taint-locked-web-and-curated-learning.md))*

#### Công việc đã thực hiện
- [x] **9.1. Tra cứu `Web Source` trực tuyến mặc định đóng (`Air-Gapped by Default`) & Chống SSRF cấp DNS (`app/tools/web_learning.py`)**:
  - Chỉ nhận `https://` cổng `443`, chặn toàn bộ IP nội bộ/loopback/link-local trên cả URL gốc lẫn `HTTP 30x Redirect`, lọc bỏ `<script>`, `<style>`, `<nav>`, `<header>`, `<footer>`, `<aside>`, thẻ ẩn prompt injection và tự trích đoạn nội dung thực tế khi snippet thiếu số liệu.
- [x] **9.2. Khóa luồng dữ liệu hai chiều `Taint Lock` & Chốt chặn `Secret Guard` (`app/security/risk_gate.py`, `app/security/secret_guard.py`)**:
  - Chặn tự động tuồn dữ liệu mật ra mạng qua tham số do LLM sinh, chặn trang web ngoài tự ghi bẩn kho cục bộ nếu chưa qua **Approval Request**, và tự động che `***REDACTED***` nếu người dùng dán connection string hoặc mật khẩu vào khung chat.
- [x] **9.3. Tự học có kiểm duyệt `Learned Knowledge` (`learn_knowledge_note`)**:
  - Lưu tệp Markdown có siêu dữ liệu truy vết nguồn & thời điểm thu nạp (`private` cho từng **User**; `public`/`restricted` chỉ mở cho **Owner** qua cổng phê duyệt `HIGH`).

---

### Phase 10: Đường ống RAG 4 Khớp Cắm-Rút (`Parent-Child`), Tối ưu CPU & Lộ trình Mở rộng
*(Xem chi tiết quyết định kiến trúc tại [ADR 0005](docs/adr/0005-modular-four-slot-rag-pipeline.md) và lộ trình nâng cấp tiếp theo tại Mục 5.2 của [docs/TECHNICAL_ARCHITECTURE.md](docs/TECHNICAL_ARCHITECTURE.md))*

#### Công việc đã thực hiện
- [x] **10.1. Kiến trúc `4-Slot Pluggable RAG Pipeline` (`app/rag/ingestor.py`, `app/rag/pipeline.py`, `app/rag/retriever.py`)**:
  - **Khớp 1 (`Chunker`)**: Cắt `Parent-Child` tự lặp lại đường dẫn tiêu đề (`# H1 > H2 > H3`) và tiêu đề cột bảng biểu (`.md` / `.csv`) trên từng mảnh con (`450` ký tự), lưu đoạn cha đầy đủ ngữ cảnh (`1.600` ký tự) trong SQLite tương thích ngược với dữ liệu cũ.
  - **Khớp 2 (`QueryPlanner`) & Khớp 4 (`Pluggable Reranker`)**: Chạy `direct` (`0 ms`) + `heuristic` reranker (`< 2 ms`) trên CPU; sẵn công tắc `.env` chuyển sang `llm_multi_query` và `cross_encoder` (`/v1/rerank` cho `BAAI/bge-reranker-v2-m3`) khi nâng lên máy chủ GPU mà không phải sửa API hay tầng phân quyền.
- [x] **10.2. Nút `Re-index` 1 chạm trên `Owner Console` & Tối ưu tốc độ phản hồi CPU**:
  - Mở `POST /api/v1/owner/knowledge/reindex` kèm chữ ký `Ed25519` và nút **"↻ Re-index toàn bộ (Parent-Child)"** trên `/ui/`.
  - Bổ sung FTS5 Fast-Path (tránh hoán đổi `bge-m3` trên RAM), prompt tổng hợp 1 vòng rút gọn (~110 tokens), bỏ đoạn `10/2023` dư thừa cho tài liệu nội bộ và bộ đệm câu trả lời gắn chặt với `kb_fingerprint` (`< 50 ms` khi tài liệu chưa thay đổi).
- [ ] **Lộ trình mở rộng về sau (Khi nâng cấp GPU / Mở rộng quy mô)**: Xem danh mục 7 hướng nâng cấp sẵn khớp cắm (Cross-Encoder GPU Reranker, PDF Scan OCR / Excel `.xlsx` nhiều sheet / Vision `Qwen2.5-VL`, Contextual Chunk Headers, SearXNG nội bộ, Semantic Cache + chấm điểm `RAGAS`, PostgreSQL + `pgvector` + RBAC nhóm, và `LightRAG`/`GraphRAG` chuyên biệt) tại [docs/TECHNICAL_ARCHITECTURE.md](docs/TECHNICAL_ARCHITECTURE.md) và [docs/GPU_UPGRADE_AND_MODEL_GUIDE.md](docs/GPU_UPGRADE_AND_MODEL_GUIDE.md).

---

## 6. Các Rủi Ro Thực Tế Khi Chạy Local AI & Giải Pháp Kỹ Thuật

| Vấn đề thường gặp với Local AI | Nguyên nhân gốc | Giải pháp thiết kế trong dự án `ai_agent` |
|---|---|---|
| **Model trả lời văn bản thường thay vì gọi Tool khi chat dài** | Cửa sổ ngữ cảnh mặc định của local server (2K–4K) bị đầy, cắt mất phần định nghĩa Tool Schema ở đầu prompt. | Cố định `PARAMETER num_ctx 8192` trong `Modelfile.ai-agent` **kết hợp** nén cuốn chiếu lịch sử chat ngay từ ngưỡng **~3.500 tokens (8–10 lượt)** và giới hạn đầu ra mỗi tool **≤ 1.500 ký tự**. |
| **Quá nhiều công cụ (> 20–30 tools) làm model 3B–8B chọn nhầm** | Hiện tượng *Context Confusion* đã phân tích ở **Bài 12**. | Giữ bộ công cụ cốt lõi tinh gọn **6–10 công cụ** có docstring sắc nét; chỉ gắn công cụ MCP khi `user_id == "owner"`. |
| **RAG tìm sai trên ghi chú tiếng Việt hoặc lộ tài liệu giữa các User** | Embedding mặc định của ChromaDB chỉ hỗ trợ tiếng Anh; giao xét quyền cho prompt LLM dễ bị prompt injection vượt mặt. | Dùng **Embedding đa ngôn ngữ cục bộ + Hybrid Search (Vector + SQLite FTS5)** và **lọc cứng `Access Policy` theo `user_id` ở tầng dữ liệu trước khi vào LLM**. |
| **Model sinh JSON tham số tool bị sai kiểu dữ liệu** | Model lượng tử hóa (Q4) đôi khi truyền `"5"` (string) thay vì `5` (int) hoặc gọi thiếu tham số tùy chọn. | Sử dụng kiểu dữ liệu Pydantic linh hoạt trên `@tool`, đặt giá trị mặc định rõ ràng, và dùng Middleware bắt `ValidationError` trả ngược thông báo sửa lỗi tối đa **1 lần retry** (Phase 6.3). |
| **Request đầu tiên bị chậm (Cold Start 5–15 giây) & Đa tác tử chậm trên CPU** | Ollama cần nạp model từ SSD lên RAM; chạy 3 tác tử tuần tự nhân 3–5 lần thời gian suy luận CPU. | Dùng model 3B mặc định, `keep_alive: "30m"`, ưu tiên Agent đơn (`fast`) cho `mode="auto"`, khóa trần `Executor` ≤ 4 bước và cung cấp SSE `/api/v1/chat/stream`. |
| **Nghẽn luồng (Blocking Event Loop) trên FastAPI** | Thư viện `chromadb` và `sqlite3` mặc định chạy đồng bộ (synchronous I/O). | Bọc các thao tác ghi đĩa/truy vấn ChromaDB & SQLite trong `await asyncio.to_thread(...)` (kỹ thuật chuẩn từ `PersistentEventStore` ở **Bài 11**). |

---

## 7. Trình Tự Thực Thi Tuần Tự Không Đập Đi Xây Lại & Cột Mốc MVP

Để tuân thủ triệt để nguyên tắc *Ponytail* (mỗi dòng code viết ra dùng thẳng cho bản hoàn chỉnh, không viết bản nháp tạm trong RAM rồi phải xóa đi viết lại cho SQLite, và mỗi cụm logic đều có bài kiểm thử `pytest` đi kèm ngay lúc viết), toàn bộ dự án đã được thực thi tuần tự dứt điểm từ **Phase 1 → Phase 8** theo danh sách công việc chi tiết tại [TASKS.md](TASKS.md) và tổng hợp kiến trúc hiện trạng tại [docs/TECHNICAL_ARCHITECTURE.md](docs/TECHNICAL_ARCHITECTURE.md):

1. **Cột mốc MVP Bền vững (Phase 1 → Phase 2)**: Cài đặt Ollama (`qwen2.5:3b`, `num_ctx = 8192`) + `.venv` Python 3.13, dựng khung FastAPI kèm đường nối danh tính `user_id = "owner"`, `prompts/SOUL.md` và lưu trữ `AgentSession` bền vững trong SQLite (`GET /health`, `POST /api/v1/chat`, `POST /api/v1/chat/stream`, CRUD `/api/v1/sessions`).
2. **Mở rộng Năng lực & Trí nhớ Cá nhân (Phase 3 → Phase 5)**: Lắp lần lượt phân vùng `workspace_sandbox/{user_id}/`, công cụ `Sandbox Note` + `Task` thụ động + `Owner`-only MCP, Bộ nhớ 3 tầng nén cuốn chiếu ở ngưỡng `3.500 tokens`, và kho tri thức Hybrid Multilingual RAG (`Ollama bge-m3` + `ChromaDB` + `SQLite FTS5` + `pypdf`) có lọc cứng `Access Policy` trước LLM.
3. **Điều phối Đa bước, Quản trị Tin cậy & Owner Console (Phase 6 → Phase 8)**: Bổ sung `Complexity Router` tiết kiệm CPU + đồ thị `Planner -> Executor (≤ 4 bước) -> Reviewer`, cổng phê duyệt HITL 3 mức tự giải phóng phiên, chuỗi biên nhận mật mã `Ed25519 + JCS` (ghi nhận cả sự kiện `denied`), cổng nghiệm thu 12 kịch bản `tests/eval_suite.py`, và **Owner Console** (`/ui/`) hỗ trợ quản trị `User` băm `SHA-256` cùng giả lập kiểm thử `X-Act-As-User`.
