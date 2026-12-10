# Danh Sách Công Việc Thực Thi Chi Tiết (`TASKS.md`)

Tài liệu này chia nhỏ toàn bộ kiến trúc đã thống nhất trong [AI_AGENT_PLAN.md](AI_AGENT_PLAN.md), [GLOSSARY.md](GLOSSARY.md), [AGENTS.md](AGENTS.md) và chuỗi [ADR 0001 → ADR 0005](docs/adr/) thành các Task nguyên tử trải qua **10 Phase tuần tự** (cùng hồ sơ kỹ thuật & lộ trình mở rộng tương lai tại [docs/TECHNICAL_ARCHITECTURE.md](docs/TECHNICAL_ARCHITECTURE.md)).

---

## Bảng Tổng Quan Lộ Trình 10 Phase

| Phase | Tên Giai Đoạn | Mã Task | Số Task | Cột Mốc Đạt Được |
|---|---|---|---:|---|
| **Phase 1** | Môi trường Python 3.13, Ollama CPU Runtime & MAF Adapter | `P1-T01` → `P1-T05` | 5 | `.venv` sạch, `ai-agent-llm` (`qwen2.5:3b`) & `bge-m3` sẵn sàng, MAF gọi thông suốt |
| **Phase 2** | FastAPI Backend, Đường nối `User`, SQLite `Session` & `SOUL.md` | `P2-T01` → `P2-T06` | 6 | **Cột mốc MVP Bền vững**: Chat REST + SSE lưu phiên SQLite theo `user_id` |
| **Phase 3** | Phân vùng `Sandbox` theo `User`, `Sandbox Note`, `Task` & `Owner` MCP | `P3-T01` → `P3-T05` | 5 | Agent đọc/ghi ghi chú an toàn, quản lý `Task` thụ động, cầu nối MCP khóa riêng cho `Owner` |
| **Phase 4** | Bộ nhớ 3 Tầng theo `User` & Nén Ngữ cảnh Cuốn chiếu | `P4-T01` → `P4-T04` | 4 | Nhớ `Profile` & `Episodic Facts` FTS5 xuyên phiên, không bao giờ tràn cửa sổ ngữ cảnh |
| **Phase 5** | Hybrid Multilingual RAG (`bge-m3` + `ChromaDB` + `FTS5`) & `Access Policy` | `P5-T01` → `P5-T05` | 5 | Nạp `.md`/`.txt`/`.pdf`, tự đồng bộ `Sandbox Note`, lọc quyền tất định trước LLM |
| **Phase 6** | CPU-Aware Router, Đồ thị `Planner → Executor (≤ 4 bước) → Reviewer` | `P6-T01` → `P6-T04` | 4 | Ưu tiên `fast` trên CPU, điều phối đa bước có trần an toàn & tự sửa lỗi tool (1 retry) |
| **Phase 7** | Cổng HITL 3 Mức, Chuỗi Biên nhận `Ed25519 + JCS`, OTel & `eval_suite.py` | `P7-T01` → `P7-T05` | 5 | Tạm dừng/tự hủy `Approval Request`, biên nhận bất biến (cả `denied`), vượt 100% Eval Gate |
| **Phase 8** | `Owner Console` (`/ui`), Quản trị `User` Băm `SHA-256` & Giả lập `X-Act-As-User` | `P8-T01` → `P8-T04` | 4 | Giao diện điều hành 0-build 100% offline, quản lý khóa động & Test Chat đa `User` có kiểm toán |
| **Phase 9** | Tra cứu `Web Source` Chống SSRF, `Taint Lock`, `Learned Knowledge` & `Secret Guard` | `P9-T01` → `P9-T03` | 3 | Mở tra cứu Web an toàn theo từng lượt, tự học có kiểm duyệt & che mật khẩu tự động (`ADR 0004`) |
| **Phase 10** | Đường ống RAG 4 Khớp (`Parent-Child` + `Reranker`), Cache `kb_fingerprint` & Re-index UI | `P10-T01` → `P10-T03` | 3 | Bảo toàn tiêu đề bảng, phản hồi `< 50 ms` khi KB không đổi, sẵn cổng nâng cấp GPU (`ADR 0005`) |

---

## 5 Quy Tắc Bất Biến Xuyên Suốt Mọi Task

1. **Ponytail — Không viết code thừa ([AGENTS.md](AGENTS.md))**: Chỉ tạo bảng SQLite, hàm và cấu hình thuộc đúng Task đang làm; không viết khung rỗng hay wrapper "để dành cho Phase sau". Mọi logic mới không tầm thường phải có bài kiểm thử `pytest` chạy nhanh (< 2 giây, dùng `tmp_path` và mock LLM/HTTP) đi kèm ngay trong Task đó.
2. **Ngôn ngữ miền thống nhất ([GLOSSARY.md](GLOSSARY.md))**: Dùng đúng tên chuẩn trong code, schema, log và docstring: `Owner`, `Owner Console`, `User`, `Access Policy`, `Assistant`, `Session`, `Memory`, `Task`, `Sandbox`, `Sandbox Note`, `Knowledge Document`, `Knowledge Base`, `Risk Tier`, `Approval Request`, `Receipt`.
3. **Danh tính & Phân quyền tất định trước LLM ([ADR 0001](docs/adr/0001-pre-llm-access-control-and-user-seam.md), [ADR 0003](docs/adr/0003-owner-console-dynamic-auth-and-impersonation.md))**:
   - Không một DTO Request hay tham số `@tool` nào được nhận `user_id` do client hoặc LLM truyền vào. `user_id` luôn được suy ra từ tầng xác thực (`app/api/deps.py`, mặc định `"owner"` trên loopback `127.0.0.1` khi cả `API_TOKENS` lẫn bảng `users` đều chưa có khóa, và tự động bắt buộc Bearer Token ngay khi có khóa; riêng `Owner` được phép giả lập kiểm thử qua header `X-Act-As-User` có ghi vết `impersonated_by`) và khóa cứng vào closure của tool / mệnh đề `WHERE` của dữ liệu.
   - Mọi truy vấn tài liệu/ghi chú phải lọc theo `Access Policy` trước khi kết quả đi vào ngữ cảnh của LLM.
4. **Ngân sách CPU-First & Cửa sổ 8K ([ADR 0002](docs/adr/0002-cpu-first-llm-and-hybrid-multilingual-rag.md))**:
   - `num_ctx = 8192`, nén cuốn chiếu ngay khi lịch sử vượt `3.500 tokens` hoặc `8 lượt` (16 messages), đầu ra mỗi tool cắt trần `≤ 1.500 ký tự`, tổng số tool gắn vào một lượt gọi giữ gọn `≤ 9–10 công cụ`.
   - Khởi tạo ChromaDB với `embedding_function=None` và luôn tính vector qua cổng HTTP `/v1/embeddings` của Ollama (`bge-m3`) để không kéo `onnxruntime`/PyTorch vào tiến trình Python.
5. **Bất đồng bộ không nghẽn Event Loop**: Mọi thao tác I/O đồng bộ (`sqlite3`, `chromadb`, đọc/ghi file lớn, `pypdf`) bên trong endpoint `async def` của FastAPI phải bọc qua `await asyncio.to_thread(...)`.

---

## Phase 1: Môi trường Python 3.13, Ollama CPU Runtime & MAF Client Adapter

### - [x] `P1-T01` — Khởi tạo khung thư mục phẳng, `.gitignore` & `pyproject.toml` trên Python 3.13
- **Phụ thuộc**: Không có.
- **Files chạm tới**: `.gitignore`, `pyproject.toml`, `app/__init__.py`, `app/core/__init__.py`, `tests/__init__.py`.
- **Chi tiết thực hiện**:
  1. Cập nhật `.gitignore` bổ sung: `.venv/`, `__pycache__/`, `*.py[cod]`, `.pytest_cache/`, `*.egg-info/`, `data/`.
  2. Tạo `pyproject.toml` với `requires-python = ">=3.13,<3.14"` và danh sách gói thực dùng (tuyệt đối không thêm các SDK đám mây Azure không dùng):
     - Runtime: `agent-framework-core==1.26.0`, `agent-framework-openai==1.18.2`, `agent-framework-orchestrations==1.4.2`, `fastapi>=0.115.0`, `uvicorn[standard]>=0.32.0`, `pydantic-settings>=2.6.0`, `httpx>=0.27.0`, `chromadb>=0.5.0`, `pypdf>=5.0.0`, `mcp>=2.3.0`, `pynacl>=1.5.0`, `jcs>=0.2.1`.
     - Dev (`[project.optional-dependencies].dev`): `pytest>=8.3.0`, `pytest-asyncio>=0.24.0`.
     - Cấu hình `[tool.pytest.ini_options]`: `asyncio_mode = "auto"`, `testpaths = ["tests"]`, `markers = ["live_llm: requires local Ollama server running"]`, `addopts = "-m 'not live_llm'"`.
  3. Tạo môi trường ảo khóa ở Python 3.13 và cài đặt editable:
     ```powershell
     py -3.13 -m venv .venv
     .\.venv\Scripts\python -m pip install -U pip
     .\.venv\Scripts\python -m pip install -e ".[dev]"
     ```
- **Nghiệm thu (`Done` khi)**:
  - Chạy `.\.venv\Scripts\python -c "import sys, agent_framework, fastapi, chromadb, pypdf, mcp, nacl, jcs; assert sys.version_info[:2] == (3, 13); print('OK')"` in ra `OK`.

---

### - [x] `P1-T02` — Cài đặt Ollama, tải `qwen2.5:3b` + `bge-m3` & đóng gói `Modelfile.ai-agent`
- **Phụ thuộc**: Không có (có thể chạy song song với `P1-T01`).
- **Files chạm tới**: `Modelfile.ai-agent`.
- **Chi tiết thực hiện**:
  1. Cài đặt Ollama cho Windows (`winget install -e --id Ollama.Ollama` hoặc bộ cài chính thức) và xác nhận dịch vụ nền đang chạy ở `127.0.0.1:11434`.
  2. Tải model gọi hàm tiếng Việt cỡ 3B và model embedding đa ngôn ngữ:
     ```powershell
     ollama pull qwen2.5:3b
     ollama pull bge-m3
     ```
  3. Tạo file `Modelfile.ai-agent` tại gốc repo:
     ```dockerfile
     FROM qwen2.5:3b
     PARAMETER num_ctx 8192
     PARAMETER temperature 0.2
     ```
  4. Tạo alias model chuẩn cho dự án:
     ```powershell
     ollama create ai-agent-llm -f Modelfile.ai-agent
     ```
- **Nghiệm thu (`Done` khi)**:
  - Chạy `(Invoke-RestMethod http://localhost:11434/v1/models).data.id` hiển thị có cả `ai-agent-llm` (hoặc `ai-agent-llm:latest`) và `bge-m3` (`bge-m3:latest`).

---

### - [x] `P1-T03` — Quản lý cấu hình tập trung `Settings` & mẫu `.env.example`
- **Phụ thuộc**: `P1-T01`.
- **Files chạm tới**: `.env.example`, `app/core/config.py`, `tests/test_config.py`.
- **Chi tiết thực hiện**:
  1. Tạo `Settings(BaseSettings)` bằng `pydantic_settings` (`SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")`) gồm:
     - `local_llm_base_url: str = "http://localhost:11434/v1"`
     - `local_llm_api_key: str = "local-not-required"`
     - `local_llm_model_id: str = "ai-agent-llm"`
     - `local_embedding_model_id: str = "bge-m3"`
     - `local_llm_timeout_seconds: float = 120.0`
     - `data_dir: Path = Path("./data")`
     - `sandbox_dir: Path = Path("./data/workspace_sandbox")`
     - `allowed_ingest_dirs_raw: str = "./data/knowledge_uploads"` (alias `ALLOWED_INGEST_DIRS`, cung cấp property `allowed_ingest_dirs -> list[Path]` tách theo dấu phẩy/chấm phẩy và bỏ khoảng trắng)
     - `backend_host: str = "127.0.0.1"`, `backend_port: int = 8000`
     - `api_tokens_raw: str = ""` (alias `API_TOKENS`, định dạng `"token1:owner,token2:alice"`, cung cấp property `api_tokens -> dict[str, str]` ánh xạ `token -> user_id`, kiểm tra `user_id` khớp `^[a-zA-Z0-9_-]{1,64}$`)
  2. Bổ sung phương thức `ensure_data_dirs(self) -> None` khởi tạo đủ `data_dir`, `sandbox_dir / "owner"`, `data_dir / "knowledge_uploads"`, `data_dir / "chroma"`, `data_dir / "keys"`.
  3. Viết `.env.example` khớp đúng tên biến môi trường và ghi chú rõ chế độ mặc định.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_config.py` vượt qua các test parse `API_TOKENS`, `ALLOWED_INGEST_DIRS`, từ chối `user_id` chứa ký tự đường dẫn xấu (`../`), và tạo cây thư mục trong `tmp_path`.

---

### - [x] `P1-T04` — Xây dựng MAF Local Chat Client, Healthcheck & Ollama Embedding Client
- **Phụ thuộc**: `P1-T03`.
- **Files chạm tới**: `app/core/llm_client.py`, `tests/test_llm_client.py`.
- **Chi tiết thực hiện**:
  1. `build_local_chat_client(settings: Settings) -> OpenAIChatCompletionClient`:
     - Import chính xác `from agent_framework.openai import OpenAIChatCompletionClient` (không dùng `OpenAIChatClient`).
     - Truyền `base_url=settings.local_llm_base_url`, `api_key=settings.local_llm_api_key`, `model=settings.local_llm_model_id`.
  2. `async def check_local_llm_health(settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> dict`:
     - Gọi `GET {base_url.rstrip('/')}/models` với `timeout=5.0`, đo `latency_ms`.
     - Kiểm tra sự hiện diện của `local_llm_model_id` và `local_embedding_model_id` (chấp nhận hậu tố `:latest` của Ollama).
     - Bắt `httpx.HTTPError` an toàn, trả `{"reachable": False, "error": str(exc)}` thay vì quăng lỗi làm gãy endpoint `/health`.
  3. `async def embed_texts(texts: list[str], settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> list[list[float]]`:
     - Nếu `not texts` trả `[]`.
     - Gọi `POST {base_url.rstrip('/')}/embeddings` với JSON `{"model": settings.local_embedding_model_id, "input": texts}` và `timeout=settings.local_llm_timeout_seconds`, sắp xếp theo trường `index` của mảng `data` để bảo toàn đúng thứ tự đầu vào.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_llm_client.py` (dùng `httpx.MockTransport`) xanh 100% cho cả 3 trường hợp: server sống đủ model, server tắt/timeout, và trả mảng vector đúng thứ tự `index`.

---

### - [x] `P1-T05` — Kiểm chứng khói (Live Smoke Test) giữa MAF v1.26 và Ollama thật
- **Phụ thuộc**: `P1-T02`, `P1-T04`.
- **Files chạm tới**: `tests/test_live_smoke.py`.
- **Chi tiết thực hiện**:
  1. Viết 1 test đánh dấu `@pytest.mark.live_llm` tạo `agent = build_local_chat_client(settings).as_agent(name="PersonalAssistant", instructions="Trả lời ngắn gọn bằng tiếng Việt.")`.
  2. Gọi `resp = await agent.run("Chào bạn, trả lời đúng 1 câu xác nhận đang hoạt động.")` (kiểm tra `bool(resp.text.strip())`) và gọi `vecs = await embed_texts(["Kiểm tra tiếng Việt"], settings)` (kiểm tra `len(vecs) == 1 and len(vecs[0]) > 100`).
- **Nghiệm thu (`Done` khi)**:
  - Chạy `.\.venv\Scripts\pytest -m live_llm tests/test_live_smoke.py` xanh 100% không phát sinh kết nối ra ngoài `localhost`.

---

## Phase 2: FastAPI Backend, Đường nối Danh tính `User`, SQLite `Session` & `SOUL.md` *(Cột mốc MVP)*

### - [x] `P2-T01` — Biên soạn Persona cốt lõi `prompts/SOUL.md`
- **Phụ thuộc**: `P1-T01`.
- **Files chạm tới**: `prompts/SOUL.md`.
- **Chi tiết thực hiện**:
  1. Thiết kế System Prompt ngắn gọn (~250–350 tokens để tiết kiệm cửa sổ 8K) theo cấu trúc 4 khối:
     - **Vai trò**: **Assistant** cá nhân chạy cục bộ, hỗ trợ **User** hiện hành bằng dữ liệu có kiểm chứng.
     - **Nguyên tắc hành động**: (1) Ưu tiên tra cứu công cụ / **Memory** / **Knowledge Base** trước khi suy đoán; (2) Minh bạch nói rõ khi thông tin không có trong nguồn hợp lệ hiện tại (*Transparency*); (3) Không tự ý thực hiện thao tác phá hủy dữ liệu khi chưa được phê duyệt (*Control*); (4) Trả lời súc tích, đúng ngôn ngữ người dùng đang hỏi (mặc định tiếng Việt có dấu).
     - **Quy ước trích dẫn**: Khi dùng thông tin từ **Knowledge Base**, trích dẫn định danh nguồn ở dạng `[source#section]`.
  2. Không đưa logic phân quyền tài liệu vào `SOUL.md` (quyền luôn được chặn cứng ở tầng dữ liệu trước khi vào prompt).
- **Nghiệm thu (`Done` khi)**:
  - File `prompts/SOUL.md` tồn tại, mã hóa UTF-8 chuẩn, độ dài < 1.800 ký tự.

---

### - [x] `P2-T02` — Xây dựng Đường nối Danh tính `Principal` & Dependency Xác thực (`app/security/access_policy.py`, `app/api/deps.py`)
- **Phụ thuộc**: `P1-T03`.
- **Files chạm tới**: `app/security/__init__.py`, `app/security/access_policy.py`, `app/api/__init__.py`, `app/api/deps.py`, `tests/test_auth_deps.py`.
- **Chi tiết thực hiện**:
  1. Trong `app/security/access_policy.py`, định nghĩa `@dataclass(frozen=True) class Principal: user_id: str; is_owner: bool` (với helper `Principal.from_user_id(uid)` gán `is_owner = (uid == "owner")`).
  2. Trong `app/api/deps.py`:
     - Cung cấp `get_settings()` (có thể override trong `pytest` qua `app.dependency_overrides`).
     - `get_current_user(authorization: Annotated[str | None, Header()] = None, settings: Settings = Depends(get_settings)) -> Principal`:
       - Nếu `not settings.api_tokens`: trả `Principal(user_id="owner", is_owner=True)` (chế độ cá nhân mặc định trên `127.0.0.1`).
       - Nếu `settings.api_tokens` khác rỗng: bắt buộc header `Authorization: Bearer <token>` khớp khóa trong `settings.api_tokens` (dùng `hmac.compare_digest` chống timing leak); sai hoặc thiếu trả `HTTPException(status_code=401, detail="Invalid or missing API token")`.
     - `require_owner(user: Principal = Depends(get_current_user)) -> Principal`: nếu `not user.is_owner` ném `HTTPException(status_code=403, detail="Owner privilege required")`.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_auth_deps.py` kiểm chứng đủ 4 kịch bản: chế độ mặc định `"owner"`, token hợp lệ của `"owner"` và `"alice"`, token sai (`401`), và `"alice"` gọi route `require_owner` bị chặn (`403`).

---

### - [x] `P2-T03` — Khởi tạo Tầng SQLite (`app/memory/db.py`) với WAL Mode & Bảng `sessions`
- **Phụ thuộc**: `P1-T03`.
- **Files chạm tới**: `app/memory/__init__.py`, `app/memory/db.py`, `tests/test_db.py`.
- **Chi tiết thực hiện**:
  1. Viết `connect_db(db_path: Path) -> sqlite3.Connection`: tự tạo thư mục cha, bật `PRAGMA journal_mode=WAL;`, `PRAGMA synchronous=NORMAL;`, `PRAGMA foreign_keys=ON;`, `PRAGMA busy_timeout=5000;`, gán `conn.row_factory = sqlite3.Row`.
  2. Viết `async def run_db(fn: Callable[..., T], *args: Any) -> T` bọc `await asyncio.to_thread(fn, *args)`.
  3. Viết `init_db(db_path: Path) -> None` khởi tạo bảng đầu tiên của Phase 2:
     ```sql
     CREATE TABLE IF NOT EXISTS sessions (
         session_id TEXT PRIMARY KEY,
         user_id TEXT NOT NULL,
         title TEXT NOT NULL DEFAULT '',
         state_json TEXT NOT NULL,
         summary TEXT NOT NULL DEFAULT '',
         turn_count INTEGER NOT NULL DEFAULT 0,
         created_at TEXT NOT NULL,
         updated_at TEXT NOT NULL
     );
     CREATE INDEX IF NOT EXISTS idx_sessions_user_updated ON sessions(user_id, updated_at DESC);
     ```
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_db.py` xác nhận file DB khởi tạo sạch trong `tmp_path`, chế độ `journal_mode` là `wal`, và gọi lại `init_db` nhiều lần hoàn toàn idempotent.

---

### - [x] `P2-T04` — Lưu trữ & Cô lập `AgentSession` theo `user_id` (`app/memory/session_store.py`)
- **Phụ thuộc**: `P2-T03`.
- **Files chạm tới**: `app/memory/session_store.py`, `tests/test_session_store.py`.
- **Chi tiết thực hiện**:
  1. Sử dụng đúng API serialize gốc của MAF v1.26:
     - Tạo mới: `session = agent.create_session()`
     - Lưu: `json.dumps(session.to_dict(), ensure_ascii=False)`
     - Phục hồi: `AgentSession.from_dict(json.loads(raw_state_json))`
  2. Xây dựng lớp `SessionStore(db_path: Path)` với mọi truy vấn gắn chặt `user_id`:
     - `async def load_or_create(self, session_id: str | None, user_id: str, agent: Any) -> tuple[str, AgentSession, str, int]`:
       - Nếu `session_id` là `None` hoặc rỗng -> sinh `f"sess_{uuid4().hex[:12]}"` và `agent.create_session()`.
       - Nếu `session_id` đã có trong bảng `sessions`: kiểm tra `row["user_id"] == user_id`. **Nếu khác `user_id` -> ném `PermissionError("Session belongs to another user")`** (tuyệt đối không cho `User` khác đọc hay ghi đè vào cùng `session_id`). Nếu chưa tồn tại -> tạo phiên mới với `session_id` đó cho `user_id`.
     - `async def save(self, session_id: str, user_id: str, session: AgentSession, title: str, summary: str = "", turn_count: int = 1) -> None` (tự rút trích `title` 60 ký tự từ tin nhắn đầu tiên nếu `title` đang rỗng).
     - `async def list_for_user(self, user_id: str) -> list[dict]`
     - `async def get_for_user(self, session_id: str, user_id: str) -> dict | None`
     - `async def delete_for_user(self, session_id: str, user_id: str) -> bool`
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_session_store.py` kiểm chứng: serialize/deserialize `AgentSession` giữ nguyên state, `list/get/delete` lọc đúng theo `user_id`, và `alice` truyền `session_id` của `owner` bị chặn `PermissionError`.

---

### - [x] `P2-T05` — Định nghĩa DTOs Chuẩn & Nhà máy Khởi tạo `Assistant` (`app/api/schemas.py`, `app/agents/assistant.py`)
- **Phụ thuộc**: `P2-T01`, `P2-T02`.
- **Files chạm tới**: `app/agents/__init__.py`, `app/agents/assistant.py`, `app/api/schemas.py`.
- **Chi tiết thực hiện**:
  1. Trong `app/api/schemas.py`, định nghĩa các Pydantic models khớp đặc tả Mục 4 của [AI_AGENT_PLAN.md](AI_AGENT_PLAN.md) (không có trường `user_id` trong bất kỳ Request model nào):
     - `ChatRequest(message: str = Field(min_length=1, max_length=16000), session_id: str | None = None, mode: Literal["auto", "fast", "plan"] = "auto")`
     - `ToolCallDTO(tool_name: str, risk_tier: str = "low", receipt_seq: int | None = None)`
     - `CitationDTO(source: str, chunk_id: str)`
     - `ApprovalRequestDTO(approval_id: str, tool_name: str, arguments: dict[str, Any], risk_tier: str = "high", expires_at: str)`
     - `ChatMetricsDTO(latency_ms: int, model: str)`
     - `ChatResponse(session_id: str, status: Literal["completed", "pending_approval"] = "completed", reply: str, execution_mode: str = "fast", tool_calls: list[ToolCallDTO] = [], citations: list[CitationDTO] = [], approval_request: ApprovalRequestDTO | None = None, metrics: ChatMetricsDTO)`
     - `SessionItemDTO`, `SessionDetailDTO`, `HealthResponse`.
  2. Trong `app/agents/assistant.py`:
     - Hàm `load_prompt_file(filename: str) -> str` đọc từ thư mục `prompts/` (cache nhẹ bằng `functools.lru_cache`).
     - Hàm `create_personal_assistant(chat_client, instructions_extra: str = "", tools: list | None = None, middleware: list | None = None)` ghép `SOUL.md` + `instructions_extra` và trả về `chat_client.as_agent(name="PersonalAssistant", instructions=..., tools=tools or [], middleware=middleware or [])`.
- **Nghiệm thu (`Done` khi)**:
  - Import sạch, kiểm tra validation `ChatRequest` từ chối `message=""` và mặc định `mode="auto"`.

---

### - [x] `P2-T06` — Mở Endpoints MVP (`/health`, `/api/v1/sessions`, `/api/v1/chat`, `/api/v1/chat/stream`) & Bộ Test Hợp đồng MVP
- **Phụ thuộc**: `P1-T04`, `P2-T02`, `P2-T04`, `P2-T05`.
- **Files chạm tới**: `app/api/routes_health.py`, `app/api/routes_sessions.py`, `app/api/routes_chat.py`, `app/main.py`, `tests/test_api_mvp.py`.
- **Chi tiết thực hiện**:
  1. `app/main.py`: Tạo hàm factory `create_app(settings: Settings | None = None) -> FastAPI` để `pytest` truyền `Settings` trỏ vào `tmp_path` dễ dàng. Trong `lifespan`, gọi `settings.ensure_data_dirs()` và `init_db(settings.data_dir / "ai_agent.db")`.
  2. `routes_health.py`: `GET /health` kiểm tra truy vấn `SELECT 1` trên SQLite + `check_local_llm_health(settings)`.
  3. `routes_sessions.py`: `GET /api/v1/sessions`, `GET /api/v1/sessions/{session_id}` (`404` nếu không tồn tại hoặc không thuộc `current_user`), `DELETE /api/v1/sessions/{session_id}`.
  4. `routes_chat.py`:
     - `POST /api/v1/chat`: nạp `Session` của `current_user` (nếu `PermissionError` -> trả `403`), đo thời gian chạy `resp = await agent.run(req.message, session=session)`, lưu lại `Session` (`turn_count + 1`) vào SQLite, trả `ChatResponse`.
     - `POST /api/v1/chat/stream`: trả `StreamingResponse(..., media_type="text/event-stream")`; lặp `async for update in agent.run(req.message, session=session, stream=True):` phát các gói SSE `event: token\ndata: {"text": update.text}\n\n`; cuối luồng lưu `Session` vào SQLite và phát `event: done\ndata: {"session_id": ..., "status": "completed"}\n\n`.
- **Nghiệm thu (`Done` khi — ĐẠT CỘT MỐC MVP BỀN VỮNG)**:
  1. `.\.venv\Scripts\pytest tests/test_api_mvp.py` xanh 100% (kiểm tra `/health`, chat đồng bộ, chat SSE streaming, lưu & nối tiếp `Session` qua nhiều lượt, CRUD `/sessions`, và chặn `alice` truy cập `session_id` của `owner`).
  2. Chạy thật `.\.venv\Scripts\uvicorn app.main:app --host 127.0.0.1 --port 8000`, gọi `POST /api/v1/chat` giới thiệu tên với `session_id="mvp1"`, tắt Uvicorn bật lại, hỏi lại *"Tôi tên là gì?"* với `session_id="mvp1"` -> `Assistant` trả lời chính xác!

---

## Phase 3: Phân vùng `Sandbox` theo `User`, Công cụ Cá nhân (`Sandbox Note`, `Task`) & `Owner`-Only MCP

### - [x] `P3-T01` — Bộ khóa Đường dẫn Phân vùng `Sandbox` & Whitelist Tệp An toàn (`app/tools/sandbox.py`)
- **Phụ thuộc**: `P1-T03`.
- **Files chạm tới**: `app/tools/__init__.py`, `app/tools/sandbox.py`, `tests/test_sandbox.py`.
- **Chi tiết thực hiện**:
  1. Định nghĩa tập chặn dùng chung cho cả `Sandbox` và `Ingest` (Phase 5):
     - `BLOCKED_NAMES = {".env", ".git", ".ssh", "keys", "ai_agent.db"}`
     - `BLOCKED_SUFFIXES = {".pem", ".key", ".pfx", ".p12", ".db", ".sqlite", ".sqlite3"}`
     - Hàm `is_sensitive_path(path: Path, base: Path | None = None) -> bool`: trả `True` nếu bất kỳ thành phần tên nào nằm trong `BLOCKED_NAMES`, bắt đầu bằng `".env."` (ví dụ `.env.local`), hoặc có đuôi thuộc `BLOCKED_SUFFIXES`.
  2. `resolve_user_sandbox_path(sandbox_base: Path, user_id: str, relative_path: str) -> Path`:
     - Xác thực `user_id` khớp `^[a-zA-Z0-9_-]{1,64}$`.
     - Tạo thư mục gốc riêng `user_root = (sandbox_base / user_id).resolve()` (`mkdir(parents=True, exist_ok=True)`).
     - `target = (user_root / relative_path).resolve()`. Nếu `target != user_root and user_root not in target.parents` -> ném `PermissionError` (chặn cả `../../`, đường dẫn tuyệt đối `C:\...`, lẫn symlink trỏ ra ngoài).
     - Nếu `target != user_root and is_sensitive_path(target, user_root)` -> ném `PermissionError`.
  3. `resolve_allowed_ingest_path(raw_path: str | Path, allowed_roots: list[Path]) -> Path`:
     - Kiểm tra `target = Path(raw_path).resolve()` phải nằm bên trong ít nhất một thư mục thuộc `allowed_roots` đã `.resolve()` và không vi phạm `is_sensitive_path`.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_sandbox.py` kiểm chứng chặn `../../.env`, `.env.production`, `keys/private.pem`, `C:\Windows\System32\drivers\etc\hosts`, chặn `alice` trỏ sang `../owner/notes.md`, và cho phép đường dẫn hợp lệ bên trong `workspace_sandbox/alice/notes/idea.md`.

---

### - [x] `P3-T02` — Bộ công cụ `Sandbox Note` với Trần `1.500 ký tự` & Hook Đồng bộ (`app/tools/notes_files.py`)
- **Phụ thuộc**: `P3-T01`.
- **Files chạm tới**: `app/tools/notes_files.py`, `tests/test_notes_tools.py`.
- **Chi tiết thực hiện**:
  1. Định nghĩa hằng `MAX_TOOL_OUTPUT_CHARS = 1500` và hàm `truncate_tool_output(text: str, limit: int = 1500) -> str`.
  2. Viết factory `build_notes_tools(user: Principal, settings: Settings, on_note_changed: Callable[[str, str, Path], Awaitable[None]] | None = None) -> list`:
     - Đóng gói `user.user_id` vào bên trong closure để schema JSON của cả 4 `@tool` (`from agent_framework import tool`) **không có tham số `user_id`**:
       1. `list_sandbox_files(sub_dir: Annotated[str, Field(description="Thư mục con trong sandbox, mặc định '.'")] = ".") -> str` (bỏ qua mọi tệp nhạy cảm khi liệt kê).
       2. `read_sandbox_file(path: Annotated[str, Field(description="Đường dẫn tương đối của tệp trong sandbox")]) -> str` (đọc UTF-8, áp `truncate_tool_output` ở mức `1.500 ký tự`).
       3. `write_personal_note(filename: Annotated[str, Field(description="Tên tệp ghi chú (.md hoặc .txt)")], content: Annotated[str, Field(description="Nội dung cần ghi")], append: Annotated[bool, Field(description="True để ghi nối, False để ghi đè")] = True) -> str` (chỉ cho phép đuôi `.md`, `.txt`, `.json`, `.csv`; tự tạo thư mục con nếu cần; gọi `await on_note_changed("upsert", user.user_id, target)` nếu có hook).
       4. `delete_sandbox_file(path: Annotated[str, Field(description="Đường dẫn tương đối của tệp cần xóa trong sandbox")]) -> str` (khai báo `@tool(approval_mode="always_require")` và gắn thuộc tính `_risk_tier = "high"`; sau khi xóa tệp gọi `await on_note_changed("delete", user.user_id, target)` nếu có hook).
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_notes_tools.py` kiểm chứng: ghi mới, ghi nối, đọc tệp dài 5.000 ký tự bị cắt gọn đúng ≤ 1.500 ký tự, xóa tệp kích hoạt callback `on_note_changed`, từ chối ghi đuôi `.exe`/`.bat`/`.pem`, và kiểm tra schema tool không lộ tham số `user_id`.

---

### - [x] `P3-T03` — Bảng `tasks` SQLite & Công cụ `Task` Thụ động + Thời gian (`app/tools/tasks_time.py`)
- **Phụ thuộc**: `P2-T03`.
- **Files chạm tới**: `app/memory/db.py`, `app/tools/tasks_time.py`, `tests/test_tasks_tools.py`.
- **Chi tiết thực hiện**:
  1. Bổ sung bảng `tasks` vào `init_db` trong `app/memory/db.py`:
     ```sql
     CREATE TABLE IF NOT EXISTS tasks (
         id INTEGER PRIMARY KEY AUTOINCREMENT,
         user_id TEXT NOT NULL,
         title TEXT NOT NULL,
         status TEXT NOT NULL DEFAULT 'pending',
         due_date TEXT NOT NULL DEFAULT '',
         created_at TEXT NOT NULL,
         updated_at TEXT NOT NULL
     );
     CREATE INDEX IF NOT EXISTS idx_tasks_user_status ON tasks(user_id, status, due_date);
     ```
  2. Trong `app/tools/tasks_time.py`, viết `build_tasks_time_tools(user: Principal, db_path: Path) -> list` trả 2 `@tool`:
     - `get_current_datetime() -> str`: trả chuỗi thời gian cục bộ kèm tên thứ trong tuần (`YYYY-MM-DD HH:MM:SS (Thứ ...)`).
     - `manage_todo_task(action: Annotated[Literal["add", "list", "complete", "delete"], Field(description=...)], title: Annotated[str, Field(description=...)] = "", task_id: Annotated[int, Field(description=...)] = 0, due_date: Annotated[str, Field(description="YYYY-MM-DD nếu có")] = "") -> str`:
       - Lưu trữ và truy vấn thụ động (không tạo bộ lập lịch đẩy thông báo nền), mọi lệnh `SELECT`/`UPDATE`/`DELETE` đều ràng buộc `WHERE user_id = ?`, kết quả `list` cắt tối đa `1.500 ký tự`.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_tasks_tools.py` kiểm chứng vòng đời `add -> list -> complete -> delete` và chứng minh `alice` không thể xem, hoàn thành hay xóa `task_id` của `owner`.

---

### - [x] `P3-T04` — Cầu nối Local MCP Khóa Độc quyền cho `Owner` (`app/tools/mcp_bridge.py`)
- **Phụ thuộc**: `P2-T02`, `P3-T02`.
- **Files chạm tới**: `app/core/config.py`, `app/tools/mcp_bridge.py`, `tests/test_mcp_bridge.py`.
- **Chi tiết thực hiện**:
  1. Hỗ trợ cấu hình tùy chọn trong `Settings`: `mcp_http_urls_raw: str = ""` (alias `MCP_HTTP_SERVERS`, ví dụ `"docs=http://127.0.0.1:8006/mcp"`) và `mcp_stdio_json: str = ""` (alias `MCP_STDIO_SERVERS`, JSON cấu hình command/args).
  2. Viết async context manager `owner_mcp_tools_context(user: Principal, settings: Settings)` sinh danh sách công cụ MCP:
     - **Chốt chặn phân quyền cứng**: Nếu `not user.is_owner` hoặc không có cấu hình MCP -> `yield []` ngay lập tức (người dùng không phải `Owner` tuyệt đối không thấy và không gọi được tiến trình MCP trên máy chủ).
     - Với HTTP MCP: khởi tạo `MCPStreamableHTTPTool(name=..., url=...)` từ `agent_framework`.
     - Với Stdio MCP: dùng `stdio_client(StdioServerParameters(...))` và `ClientSession` từ `mcp`, gói mỗi tool từ `session.list_tools()` thành hàm `@tool` gọi `session.call_tool(...)` có cắt kết quả `≤ 1.500 ký tự` và gắn nhãn mặc định `_risk_tier = "high"`.
     - Bắt lỗi kết nối từng MCP server độc lập (log warning và bỏ qua server hỏng, không làm sập lượt chat).
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_mcp_bridge.py` xác nhận: `alice` luôn nhận `[]` kể cả khi có cấu hình MCP; `owner` nhận được tool từ mock MCP session; MCP server chết không làm crash ứng dụng.

---

### - [x] `P3-T05` — Kết nối Công cụ Phase 3 vào `Assistant` & Ghi vết `tool_calls` trên REST + SSE
- **Phụ thuộc**: `P2-T06`, `P3-T02`, `P3-T03`, `P3-T04`.
- **Files chạm tới**: `app/agents/assistant.py`, `app/api/routes_chat.py`, `tests/test_chat_tools_integration.py`.
- **Chi tiết thực hiện**:
  1. Bổ sung một MAF Function Middleware nhẹ (`FunctionInvocationContext`) thu thập danh sách công cụ đã gọi trong mỗi lượt chạy (`ToolCallDTO(tool_name=context.function.name, risk_tier=...)`) và đẩy sự kiện vào queue khi chạy chế độ SSE.
  2. Cập nhật `/api/v1/chat` trả đầy đủ mảng `tool_calls` trong `ChatResponse`, và `/api/v1/chat/stream` phát sự kiện `event: tool_call\ndata: {"tool_name": ..., "phase": "start"|"end"}\n\n`.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_chat_tools_integration.py` xác nhận lượt gọi kết hợp `get_current_datetime` + `write_personal_note` ghi tệp thật vào `workspace_sandbox/owner/` và xuất đúng `tool_calls` ở cả REST lẫn SSE.

---

## Phase 4: Bộ nhớ 3 Tầng Cô lập theo `User` & Kỹ thuật Nén Ngữ cảnh 8K (`3.500 tokens`)

### - [x] `P4-T01` — Kho Lưu trữ `Memory` (Tầng 1 `Profile` + Tầng 2 `Episodic Facts` FTS5) theo `user_id` (`app/memory/memory_store.py`)
- **Phụ thuộc**: `P2-T03`.
- **Files chạm tới**: `app/memory/db.py`, `app/memory/memory_store.py`, `tests/test_memory_store.py`.
- **Chi tiết thực hiện**:
  1. Bổ sung vào `init_db`:
     ```sql
     CREATE TABLE IF NOT EXISTS user_profiles (
         user_id TEXT PRIMARY KEY,
         profile_text TEXT NOT NULL DEFAULT '',
         updated_at TEXT NOT NULL
     );
     CREATE TABLE IF NOT EXISTS memories (
         id INTEGER PRIMARY KEY AUTOINCREMENT,
         user_id TEXT NOT NULL,
         category TEXT NOT NULL DEFAULT 'general',
         fact TEXT NOT NULL,
         created_at TEXT NOT NULL
     );
     CREATE INDEX IF NOT EXISTS idx_memories_user ON memories(user_id, created_at DESC);
     CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
         fact, category, content='memories', content_rowid='id', tokenize='unicode61'
     );
     ```
     Kèm 3 triggers `AFTER INSERT`, `AFTER DELETE`, `AFTER UPDATE` để giữ `memories_fts` luôn đồng bộ với `memories`.
  2. Viết lớp `MemoryStore(db_path: Path)`:
     - `get_profile(user_id) -> str`, `upsert_profile(user_id, profile_text)` (cắt gọn `≤ 800 ký tự` ~ 200 tokens).
     - `remember_fact(user_id, category, fact) -> int`: từ chối chuỗi rỗng, cắt `≤ 400 ký tự`, kiểm tra chống trùng lặp không phân biệt hoa thường cho cùng `user_id` (nếu đã có trả lại `id` cũ để chống *Context Poisoning*).
     - `recall_facts(user_id, query, limit=5) -> list[dict]`: chuẩn hóa truy vấn FTS5 an toàn (bọc từng từ khóa trong dấu nháy kép `"..."` để ký tự như `-`, `:`, `?`, `/` không gây `sqlite3.OperationalError`) và kết hợp `WHERE m.user_id = ?`.
     - `list_facts(user_id, limit=50) -> list[dict]` và `forget_fact(user_id, memory_id) -> bool` (`DELETE FROM memories WHERE id = ? AND user_id = ?`).
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_memory_store.py` kiểm chứng tìm kiếm tiếng Việt có dấu (`unicode61`), truy vấn chứa ký tự đặc biệt `FastAPI/Python-3.13?` không lỗi SQL, chống trùng lặp, và cô lập tuyệt đối ký ức giữa `owner` và `alice`.

---

### - [x] `P4-T02` — Công cụ `@tool` Bộ nhớ Cá nhân & Ghép Tầng 1 `Profile` vào `Assistant`
- **Phụ thuộc**: `P4-T01`, `P3-T05`.
- **Files chạm tới**: `app/memory/memory_store.py`, `app/agents/assistant.py`, `tests/test_memory_tools.py`.
- **Chi tiết thực hiện**:
  1. Viết `build_memory_tools(user: Principal, store: MemoryStore) -> list` ngay trong `app/memory/memory_store.py` (giữ gọn file theo *Ponytail*), trả 3 `@tool` đã khóa cứng `user.user_id` trong closure:
     - `remember_user_fact(category: Annotated[str, ...], fact: Annotated[str, ...]) -> str`
     - `recall_user_facts(query: Annotated[str, ...]) -> str`
     - `forget_user_fact(memory_id: Annotated[int, ...]) -> str`
  2. Trong luồng dựng `PersonalAssistant`: đọc `await memory_store.get_profile(user.user_id)`; nếu khác rỗng thì ghép khối `[Hồ sơ cốt lõi của User hiện tại]\n{profile}` ngay dưới `SOUL.md`.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_memory_tools.py` xác nhận lưu ở `Session A`, sang `Session B` mới tinh của cùng `User` gọi `recall_user_facts` lấy ra chính xác và `Profile` được tiêm đúng vào instructions.

---

### - [x] `P4-T03` — Tầng 3 Working Memory: Nén Ngữ cảnh Cuốn chiếu ở ngưỡng `3.500 tokens / 8 lượt`
- **Phụ thuộc**: `P2-T04`, `P4-T02`.
- **Files chạm tới**: `app/memory/session_store.py`, `app/agents/assistant.py`, `tests/test_context_summarization.py`.
- **Chi tiết thực hiện**:
  1. Cài đặt **MAF Chat Middleware** (`async def rolling_context_middleware(context: ChatContext, next: Callable[[ChatContext], Awaitable[None]]) -> None`):
     - Ước lượng số token của danh sách `context.messages` không tính System Message (`approx_tokens = total_chars // 3`).
     - Điều kiện kích hoạt nén: `approx_tokens > 3500` hoặc số tin nhắn hội thoại `> 16` (~8 lượt hỏi–đáp).
     - **Quy tắc cắt biên an toàn cho `/v1/chat/completions`**: Giữ lại nguyên vẹn `System Message` ở đầu và tối thiểu **6–8 messages cuối cùng**, đồng thời dịch điểm cắt lùi lại nếu điểm cắt rơi đúng vào một message `role == "tool"` (đảm bảo không bao giờ tách rời cặp `assistant(tool_calls)` và `tool(result)` gây lỗi HTTP `400`).
     - Gọi `chat_client` tóm tắt phần tin nhắn cũ cùng `existing_summary` thành bản `Rolling Scratchpad Summary` súc tích (`≤ 1.200 ký tự` ~ 350–400 tokens, giữ lại mục tiêu đang làm, quyết định đã chốt và dữ kiện quan trọng), cập nhật `summary` vào `SessionStore`, và thay phần tin nhắn cũ trong `context.messages` bằng 1 tin nhắn tóm tắt gọn trước khi gọi `await next(context)`.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_context_summarization.py` bơm một cuộc hội thoại 20 lượt (~6.000 tokens, có xen kẽ `tool_calls`), xác nhận middleware tự động nén gọn xuống < 2.500 tokens, không làm đứt cặp `assistant`/`tool`, và lưu `summary` vào bảng `sessions`.

---

### - [x] `P4-T04` — Mở Endpoints Quản trị Trí nhớ `/api/v1/memory` (`app/api/routes_memory.py`)
- **Phụ thuộc**: `P4-T01`, `P2-T06`.
- **Files chạm tới**: `app/api/routes_memory.py`, `app/api/schemas.py`, `app/main.py`, `tests/test_routes_memory.py`.
- **Chi tiết thực hiện**:
  1. `GET /api/v1/memory?q=...`: trả `{"profile": ..., "facts": [...]}` của riêng `current_user` (nếu có `q` dùng `recall_facts`, nếu không dùng `list_facts`).
  2. `POST /api/v1/memory`: hỗ trợ thêm `fact` mới (`category`, `fact`) và/hoặc cập nhật `profile` cho `current_user`.
  3. `DELETE /api/v1/memory/{memory_id}`: xóa ký ức thuộc `current_user` (`404` nếu không tồn tại hoặc thuộc `User` khác).
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_routes_memory.py` xanh 100%.

---

## Phase 5: Kho Tri thức Đa ngôn ngữ Hybrid RAG (`bge-m3` + `ChromaDB` + `SQLite FTS5`) & Phân quyền Trước LLM

### - [x] `P5-T01` — Luật Kiểm tra `Access Policy` Tất định Trước LLM (`app/security/access_policy.py`)
- **Phụ thuộc**: `P2-T02`.
- **Files chạm tới**: `app/security/access_policy.py`, `tests/test_access_policy.py`.
- **Chi tiết thực hiện**:
  1. Định nghĩa `Visibility = Literal["private", "restricted", "public"]` và hàm chuẩn hóa `normalize_access_policy(owner_id: str, visibility: Visibility = "private", allowed_users: list[str] | None = None) -> tuple[str, list[str]]` (với `"private"` hoặc `"public"` thì ép `allowed_users = []`; với `"restricted"` thì lọc danh sách `user_id` hợp lệ, loại bỏ trùng lặp).
  2. Hàm kiểm tra tất định `can_read_document(user: Principal, owner_id: str, visibility: str, allowed_users: list[str]) -> bool`:
     - Trả `True` khi và chỉ khi: `user.user_id == owner_id` **hoặc** `visibility == "public"` **hoặc** (`visibility == "restricted"` và `user.user_id in allowed_users`).
  3. Hàm truy vấn tập `authorized_doc_ids(conn: sqlite3.Connection, user: Principal) -> set[str]` đọc từ bảng `knowledge_documents` (nhờ lọc tập `doc_id` hợp lệ ngay từ SQLite trước khi chạm vào ChromaDB và FTS5, cả hai nhánh Vector và Keyword đều chia sẻ **một nguồn chân lý phân quyền duy nhất**, không bao giờ lệ thuộc vào giới hạn biểu thức `where` của ChromaDB!).
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_access_policy.py` kiểm chứng đầy đủ ma trận quyền cho `owner`, `alice`, `bob` trên cả 3 mức `private`, `restricted`, `public`.

---

### - [x] `P5-T02` — Bộ nạp `.md`/`.txt`/`.pdf` vào ChromaDB (`embedding_function=None`) + SQLite FTS5 (`app/rag/ingestor.py`)
- **Phụ thuộc**: `P1-T04`, `P3-T01`, `P5-T01`.
- **Files chạm tới**: `app/rag/__init__.py`, `app/rag/ingestor.py`, `app/memory/db.py`, `tests/test_rag_ingestor.py`.
- **Chi tiết thực hiện**:
  1. Bổ sung vào `init_db`:
     ```sql
     CREATE TABLE IF NOT EXISTS knowledge_documents (
         doc_id TEXT PRIMARY KEY,
         source_path TEXT NOT NULL,
         display_source TEXT NOT NULL,
         owner_id TEXT NOT NULL,
         visibility TEXT NOT NULL DEFAULT 'private',
         allowed_users_json TEXT NOT NULL DEFAULT '[]',
         content_hash TEXT NOT NULL,
         chunk_count INTEGER NOT NULL DEFAULT 0,
         ingested_at TEXT NOT NULL,
         UNIQUE(owner_id, source_path)
     );
     CREATE TABLE IF NOT EXISTS knowledge_chunks (
         chunk_id TEXT PRIMARY KEY,
         doc_id TEXT NOT NULL REFERENCES knowledge_documents(doc_id) ON DELETE CASCADE,
         section TEXT NOT NULL,
         content TEXT NOT NULL
     );
     CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_chunks_fts USING fts5(
         content, section, content='knowledge_chunks', content_rowid='rowid', tokenize='unicode61'
     );
     ```
     Kèm triggers đồng bộ `knowledge_chunks_fts` khi `INSERT`/`DELETE`/`UPDATE` trên `knowledge_chunks`.
  2. Khởi tạo ChromaDB Persistent Collection với **`embedding_function=None`** (`client.get_or_create_collection(name="knowledge_base", embedding_function=None, metadata={"hnsw:space": "cosine"})`) để ChromaDB không bao giờ tự tải model ONNX tiếng Anh.
  3. Trích xuất văn bản & chia đoạn (`chunk_document`):
     - Hỗ trợ `.md`, `.txt` (đọc UTF-8, tách theo tiêu đề `#`, `##`, `###`) và `.pdf` (dùng `pypdf.PdfReader`, tách từng trang với `section = f"page-{idx+1}"`).
     - Mỗi mục lớn tiếp tục cắt cửa sổ trượt `max_chars = 700`, `overlap = 100`.
  4. Luồng `ingest_path(...)`:
     - Kiểm tra đường dẫn qua `resolve_allowed_ingest_path` (chỉ nhận tệp trong `ALLOWED_INGEST_DIRS` hoặc `workspace_sandbox/{owner_id}/`, tự động bỏ qua mọi tệp khớp `is_sensitive_path`).
     - Tính `sha256` nội dung + cấu hình `Access Policy`: nếu không đổi so với bản trong DB thì bỏ qua ngay (không gọi lại Ollama embedding!).
     - Nếu mới hoặc thay đổi: gọi `await embed_texts(chunk_contents, settings)` qua Ollama (`bge-m3`), xóa chunks cũ của `doc_id` (nếu có), rồi ghi đồng bộ vào SQLite (`knowledge_documents`, `knowledge_chunks`) và ChromaDB (`collection.upsert(ids=..., embeddings=..., documents=..., metadatas=...)`).
  5. Hỗ trợ `remove_document_by_path(owner_id: str, source_path: Path)` xóa sạch cả trên SQLite lẫn `collection.delete(where={"doc_id": doc_id})`.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_rag_ingestor.py` (mock `embed_texts`) kiểm chứng nạp thành công cả 3 định dạng `.md`, `.txt`, `.pdf`, bỏ qua không gọi lại embedding khi nạp trùng nội dung, xóa sạch khi gọi `remove_document_by_path`, và từ chối nạp tệp `.env` hoặc đường dẫn ngoài `ALLOWED_INGEST_DIRS`.

---

### - [x] `P5-T03` — Bộ Truy xuất Hybrid Search (Vector + FTS5 RRF) Lọc `Access Policy` Trước LLM (`app/rag/retriever.py`)
- **Phụ thuộc**: `P5-T02`.
- **Files chạm tới**: `app/rag/retriever.py`, `tests/test_rag_retriever.py`.
- **Chi tiết thực hiện**:
  1. Hàm `async def search_knowledge(query: str, user: Principal, settings: Settings, top_k: int = 4) -> list[SearchHit]`:
     - **Bước 1 (Chặn quyền cứng trước khi tìm)**: Lấy `allowed_docs = authorized_doc_ids(conn, user)`. Nếu rỗng -> trả ngay `[]` (không tốn cuộc gọi embedding).
     - **Bước 2 (Nhánh từ khóa SQLite FTS5)**: Tìm top `top_k * 3` chunks trong `knowledge_chunks_fts` JOIN `knowledge_chunks` với điều kiện `doc_id IN allowed_docs`.
     - **Bước 3 (Nhánh ngữ nghĩa ChromaDB)**: Tính vector truy vấn bằng `embed_texts([query], settings)`, gọi `collection.query(query_embeddings=..., n_results=min(top_k * 3, total_allowed_chunks), where={"doc_id": {"$in": list(allowed_docs)}})` và lọc bỏ các hit có khoảng cách cosine quá xa (`distance > 0.75`).
     - **Bước 4 (Hợp nhất thứ hạng RRF + Hậu kiểm kép)**: Trộn 2 danh sách bằng công thức Reciprocal Rank Fusion `score = sum(1.0 / (60 + rank))`, kiểm tra lại `doc_id in allowed_docs` một lần nữa (defense-in-depth), lấy `top_k` đoạn tốt nhất.
  2. Công cụ `@tool def search_personal_knowledge(query: Annotated[str, ...], top_k: Annotated[int, ...] = 4) -> str` (bind cứng `user` trong closure):
     - Trả chuỗi văn bản kèm nhãn `[display_source#section]` cắt gọn `≤ 1.500 ký tự`, đồng thời đẩy danh sách `CitationDTO` vào ngữ cảnh lượt chạy để điền vào `ChatResponse.citations`.
     - Docstring quy định rõ: nếu không tìm thấy đoạn phù hợp, chỉ được phép viết lại câu truy vấn cụ thể hơn tối đa **1 lần**.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_rag_retriever.py` chứng minh: (1) tìm trúng cả câu hỏi ngữ nghĩa tiếng Việt lẫn mã lỗi chính xác qua FTS5; (2) tài liệu `private` của `owner` hoàn toàn vô hình (`0` hits) khi `alice` truy vấn; (3) tài liệu `restricted` cho `["alice"]` trả đúng kết quả cho `alice` nhưng trả `0` hits cho `bob`.

---

### - [x] `P5-T04` — Tự động Đồng bộ `Sandbox Note` vào `Knowledge Base`
- **Phụ thuộc**: `P3-T02`, `P5-T03`.
- **Files chạm tới**: `app/agents/assistant.py`, `tests/test_sandbox_rag_sync.py`.
- **Chi tiết thực hiện**:
  1. Nối callback `on_note_changed` của `build_notes_tools` thẳng vào `KnowledgeIngestor`:
     - Khi `write_personal_note` ghi/sửa tệp `.md`/`.txt` trong `workspace_sandbox/{user_id}/` -> tự động gọi `ingest_path` với `owner_id = user_id`, `visibility = "private"`.
     - Khi `delete_sandbox_file` xóa tệp -> tự động gọi `remove_document_by_path(user_id, target)`.
  2. Gắn công cụ `search_personal_knowledge` vào danh sách tools của `PersonalAssistant`.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_sandbox_rag_sync.py` xác nhận: `User` ghi chú mới qua tool `write_personal_note` -> gọi ngay `search_personal_knowledge` thấy đoạn trích kèm citation; xóa ghi chú -> tìm lại trả về rỗng.

---

### - [x] `P5-T05` — Mở Endpoints `/api/v1/knowledge/ingest` (`Owner`-Only) & `/api/v1/knowledge/search` (`app/api/routes_knowledge.py`)
- **Phụ thuộc**: `P5-T03`, `P2-T06`.
- **Files chạm tới**: `app/api/routes_knowledge.py`, `app/api/schemas.py`, `app/main.py`, `tests/test_routes_knowledge.py`.
- **Chi tiết thực hiện**:
  1. `POST /api/v1/knowledge/ingest` (bắt buộc `Depends(require_owner)`):
     - Hỗ trợ nạp theo đường dẫn cục bộ nằm trong `ALLOWED_INGEST_DIRS` (`IngestPathRequest(path: str, visibility: Visibility = "private", allowed_users: list[str] = [])`) **và** endpoint `POST /api/v1/knowledge/upload` nhận `UploadFile` (`.md`, `.txt`, `.pdf`, giới hạn dung lượng ≤ 20 MB, lọc tên file an toàn lưu vào `data/knowledge_uploads/`) kèm `visibility` & `allowed_users`.
  2. `POST /api/v1/knowledge/search`: nhận `KnowledgeSearchRequest(query: str, top_k: int = 4)`, thực thi `search_knowledge` dưới quyền của `current_user`.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_routes_knowledge.py` kiểm chứng: `alice` gọi `/ingest` hoặc `/upload` nhận `403`; `owner` nạp tài liệu `restricted` cho `alice` -> `alice` gọi `/search` thấy kết quả, `bob` gọi `/search` nhận mảng rỗng.

---

## Phase 6: Định tuyến Tiết kiệm CPU, Đồ thị 3 Tác tử Có Trần (`≤ 4 bước`) & Tự sửa lỗi Tool

### - [x] `P6-T01` — Bộ Định tuyến Tiết kiệm CPU (`app/agents/router.py`)
- **Phụ thuộc**: `P2-T05`.
- **Files chạm tới**: `app/agents/router.py`, `tests/test_router.py`.
- **Chi tiết thực hiện**:
  1. Viết hàm thuần Python (0ms, không tốn lượt gọi LLM phụ) `select_execution_mode(message: str, mode: Literal["auto", "fast", "plan"]) -> Literal["fast", "workflow_plan"]`:
     - `mode == "fast"` -> `"fast"`.
     - `mode == "plan"` -> `"workflow_plan"`.
     - `mode == "auto"`: mặc định trả `"fast"`; chỉ nâng lên `"workflow_plan"` khi câu hỏi dài (`len(message.strip()) >= 120`) **và** chứa đồng thời tín hiệu điều phối đa bước (*"đối chiếu"*, *"tổng hợp từ"*, *"lập kế hoạch chi tiết"*, *"phân tích toàn bộ"*) kết hợp từ 2 nhóm miền trở lên (ghi chú/tài liệu + công việc/ký ức).
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_router.py` xác nhận các câu đơn như *"Tạo task lập kế hoạch họp sáng mai"* giữ ở `"fast"`, còn yêu cầu dài tổng hợp đa nguồn hoặc `mode="plan"` định tuyến sang `"workflow_plan"`.

---

### - [x] `P6-T02` — Middleware Tự Phục hồi Lỗi Công cụ Giới hạn `1 Retry`
- **Phụ thuộc**: `P3-T05`.
- **Files chạm tới**: `app/agents/assistant.py`, `tests/test_tool_self_healing.py`.
- **Chi tiết thực hiện**:
  1. Trong MAF `FunctionInvocationContext` middleware:
     - Đếm số lần thất bại theo tên công cụ `failures[fn_name]` trong phạm vi một lượt `agent.run`.
     - Khi gặp lỗi tham số/tệp không tồn tại (`FileNotFoundError`, `ValueError`, `ValidationError`):
       - Nếu `failures[fn_name] == 1`: gán `context.result = f"ToolError: {exc}. Hãy kiểm tra lại tham số và thử lại đúng 1 lần."` (không quăng exception làm sập request).
       - Nếu `failures[fn_name] >= 2`: gán `context.result = f"ToolError (Final): Công cụ '{fn_name}' vẫn lỗi ({exc}). Dừng thử lại và thông báo rõ cho người dùng."` để chặn đứng vòng lặp vô tận trên model 3B.
     - Khi gặp `PermissionError`: không cho retry, gán ngay `context.result = f"AccessDenied: {exc}"` (và đánh dấu cho tầng `Receipt` ở Phase 7).
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_tool_self_healing.py` xác nhận lần lỗi 1 trả gợi ý sửa, lần lỗi 2 trả thông điệp dừng `Final`, và `PermissionError` trả `AccessDenied` ngay lập tức.

---

### - [x] `P6-T03` — Prompts `PLANNER.md`, `REVIEWER.md` & Đồ thị `WorkflowBuilder` Có Trần 4 Bước (`app/agents/workflows.py`)
- **Phụ thuộc**: `P5-T04`, `P6-T02`.
- **Files chạm tới**: `prompts/PLANNER.md`, `prompts/REVIEWER.md`, `app/agents/workflows.py`, `tests/test_workflows.py`.
- **Chi tiết thực hiện**:
  1. Soạn `prompts/PLANNER.md` (yêu cầu phân rã mục tiêu thành tối đa **4 bước** ngắn gọn, xuất JSON khớp schema `AssistantPlan`) và `prompts/REVIEWER.md` (kiểm tra kết quả của `Executor` đã trả lời đủ ý chưa, đối chiếu nguồn trích dẫn `[source#section]`, không bịa thêm dữ kiện ngoài kết quả `Executor`).
  2. Định nghĩa `PlanStep(step_id: int, action: str)` và `AssistantPlan(goal: str, steps: list[PlanStep])` (validator tự cắt `steps = steps[:4]`).
  3. Dùng đúng API MAF v1.26 (`from agent_framework import AgentExecutor, WorkflowBuilder`):
     - `planner = AgentExecutor(chat_client.as_agent(name="PlannerAgent", instructions=..., default_options={"response_format": AssistantPlan}), id="planner")`
     - `executor_agent = AgentExecutor(create_personal_assistant(..., tools=user_tools, middleware=...), id="executor")`
     - `reviewer = AgentExecutor(chat_client.as_agent(name="ReviewerAgent", instructions=...), id="reviewer")`
     - Kết nối bằng `WorkflowBuilder(start_executor=planner, output_executors=[reviewer]).add_chain([planner, executor_agent, reviewer]).build()`.
     - Hỗ trợ cả chạy đồng bộ `await workflow.run(...)` và luồng sự kiện `workflow.run(..., stream=True, include_status_events=True)` (kèm fallback parse JSON an toàn nếu model 3B bọc JSON kế hoạch trong cặp ````json`).
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_workflows.py` (dùng fake/scripted chat client) kiểm chứng kế hoạch 6 bước bị cắt cứng còn 4 bước và dữ liệu chảy trọn vẹn qua `planner -> executor -> reviewer`.

---

### - [x] `P6-T04` — Kết nối `Router` & Sự kiện Tiến độ SSE (`planning` / `executing` / `reviewing`) vào `/api/v1/chat*`
- **Phụ thuộc**: `P6-T01`, `P6-T03`.
- **Files chạm tới**: `app/api/routes_chat.py`, `tests/test_routes_workflow.py`.
- **Chi tiết thực hiện**:
  1. Tích hợp `select_execution_mode` vào `/api/v1/chat` và `/api/v1/chat/stream`:
     - Nếu `"fast"` -> chạy `PersonalAssistant` đơn như cũ (`execution_mode = "fast"`).
     - Nếu `"workflow_plan"` -> chạy đồ thị 3 tác tử (`execution_mode = "workflow_plan"`), cập nhật kết quả cuối cùng vào `SessionStore`, và trên luồng SSE phát các sự kiện `event: stage\ndata: {"stage": "planning"|"executing"|"reviewing"}\n\n` trước khi phát chuỗi token kết luận.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_routes_workflow.py` kiểm chứng cả 2 nhánh `"fast"` và `"workflow_plan"` trên REST và SSE.

---

## Phase 7: Bảo mật HITL 3 Mức, Biên nhận Mật mã `Ed25519 + JCS`, OpenTelemetry & `eval_suite.py`

### - [x] `P7-T01` — Chuỗi Biên nhận Mật mã Chống Sửa đổi (`app/security/receipts.py`)
- **Phụ thuộc**: `P1-T03`, `P2-T02`.
- **Files chạm tới**: `app/security/receipts.py`, `tests/test_receipts.py`.
- **Chi tiết thực hiện**:
  1. Áp dụng đúng chuẩn mật mã Bài 18 (`from jcs import canonicalize`, `from nacl.signing import SigningKey, VerifyKey`, `from nacl.exceptions import CryptoError`):
     - Quản lý khóa tại `data/keys/agent_ed25519.key` (32-byte seed dạng base64url không padding) và `data/keys/agent_ed25519.pub`; tự sinh ở lần khởi chạy đầu tiên nếu chưa có.
     - Hàm `sha256_canonical(obj: Any) -> str` trả `f"sha256:{hashlib.sha256(canonicalize(obj)).hexdigest()}"`.
  2. Lớp `ReceiptLedger(jsonl_path: Path, keys_dir: Path)` có `asyncio.Lock` bảo vệ ghi tuần tự:
     - `async def append_receipt(self, *, receipt_type: Literal["agent.tool_call.v1", "human.approval.v1"], user_id: str, session_id: str, tool_name: str, risk_tier: str, outcome: Literal["executed", "denied", "pending_approval", "approved", "rejected"], args_obj: Any, result_obj: Any, parent_approval_ref: str | None = None) -> dict`:
       - Tự đọc biên nhận cuối cùng để lấy `sequence = prev_seq + 1` (bắt đầu từ `0`) và `previous_receipt_hash = sha256_canonical(prev_full_receipt)` (`None` tại `sequence == 0`).
       - Chỉ lưu mã băm `args_hash = sha256_canonical(args_obj)` và `result_hash = sha256_canonical(result_obj)` (không lộ dữ liệu nhạy cảm dạng thô trong log kiểm toán).
       - Ký trực tiếp bằng Ed25519 lên `canonicalize(payload_without_signature)` và ghi nối 1 dòng JSON vào `data/audit_receipts.jsonl`.
  3. Hàm `verify_receipt_chain(jsonl_path: Path) -> dict`: kiểm tra từng dòng về cấu trúc `type(sequence) is int and sequence == idx`, khớp `previous_receipt_hash`, kiểm tra chặt định dạng `b64url_nopad`, và xác thực chữ ký Ed25519. Trả `{"valid": bool, "verified_receipts": int, "error": str | None}`.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_receipts.py` kiểm chứng: chuỗi 5 biên nhận song song (gồm cả `executed`, `denied`, `approved`) đạt `valid == True`; sửa 1 ký tự bất kỳ, xóa 1 dòng giữa, hoặc đảo thứ tự 2 dòng đều bị `verify_receipt_chain` bắt lỗi `valid == False` ngay lập tức.

---

### - [x] `P7-T02` — Cổng Phê duyệt HITL 3 Mức `Risk Tier` & Tự Giải phóng `Session` (`app/security/risk_gate.py`)
- **Phụ thuộc**: `P7-T01`, `P6-T02`.
- **Files chạm tới**: `app/memory/db.py`, `app/security/risk_gate.py`, `app/api/routes_chat.py`, `tests/test_risk_gate.py`.
- **Chi tiết thực hiện**:
  1. Bổ sung bảng `pending_approvals` vào `init_db`:
     ```sql
     CREATE TABLE IF NOT EXISTS pending_approvals (
         approval_id TEXT PRIMARY KEY,
         session_id TEXT NOT NULL,
         user_id TEXT NOT NULL,
         tool_name TEXT NOT NULL,
         arguments_json TEXT NOT NULL,
         risk_tier TEXT NOT NULL,
         requires_owner INTEGER NOT NULL DEFAULT 0,
         status TEXT NOT NULL DEFAULT 'pending', -- pending | approved | rejected | expired | cancelled
         decision_reason TEXT NOT NULL DEFAULT '',
         approval_receipt_hash TEXT NOT NULL DEFAULT '',
         created_at TEXT NOT NULL,
         expires_at TEXT NOT NULL
     );
     CREATE INDEX IF NOT EXISTS idx_approvals_session_status ON pending_approvals(session_id, status);
     ```
  2. Bảng phân loại `Risk Tier` (*fail-safe* — mọi tool lạ mặc định là `"high"`):
     - `LOW`: `get_current_datetime`, `list_sandbox_files`, `read_sandbox_file`, `search_personal_knowledge`, `recall_user_facts`.
     - `MEDIUM`: `write_personal_note`, `manage_todo_task`, `remember_user_fact`, `forget_user_fact`.
     - `HIGH`: `delete_sandbox_file`, các tool MCP ghi/hệ thống, và mọi tool chưa định danh.
  3. Tích hợp vào MAF `FunctionInvocationContext` Middleware:
     - Với `LOW` / `MEDIUM`: thực thi `await next(context)`; nếu gặp `PermissionError` / `AccessDenied` thì ghi `Receipt` với `outcome="denied"`, ngược lại ghi `Receipt` với `outcome="executed"` và gán `receipt_seq` vào `ToolCallDTO`.
     - Với `HIGH`:
       1. **Không gọi `await next(context)`** (tệp trên đĩa không hề bị chạm vào!).
       2. Lưu bản ghi `pending_approvals` với `approval_id = f"appr_{uuid4().hex[:8]}"`, `expires_at = now_utc + 15 phút`, `requires_owner = 1` nếu là công cụ hệ thống/MCP.
       3. Ghi `Receipt` với `outcome="pending_approval"`.
       4. Gán `context.result = f"PENDING_APPROVAL:{approval_id}: Hành động cần người dùng xác nhận trước khi thực thi."` (nhờ vậy lịch sử `AgentSession` luôn có cặp `tool_calls` → `tool` hoàn chỉnh, không bao giờ gây lỗi `400 Bad Request` trên `/v1/chat/completions`!).
       5. Gắn `ApprovalRequestDTO` vào trạng thái lượt chạy để `POST /api/v1/chat` trả mã `202 Accepted` (`status: "pending_approval"`), và `POST /api/v1/chat/stream` phát `event: approval_required\ndata: {...}\n\n` rồi **đóng kết nối SSE ngay**.
  4. **Cơ chế tự giải phóng phiên**: Trước khi bắt đầu bất kỳ lượt chat mới nào trên một `session_id`, tự động chuyển mọi bản ghi `pending_approvals` đang `"pending"` của `session_id` đó (hoặc đã quá `expires_at`) sang `"cancelled"` / `"expired"`.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_risk_gate.py` xác nhận: gọi xóa tệp trả `202` + `pending_approval` (tệp vẫn còn trên đĩa), SSE đóng ngay sau sự kiện `approval_required`, gửi tiếp tin nhắn mới không duyệt tự động hủy `Approval Request` cũ mà không làm hỏng `Session`, và mọi bước đều có `Receipt` hợp lệ.

---

### - [x] `P7-T03` — Mở Endpoints `/api/v1/approvals/*` & `/api/v1/audit/verify` (`app/api/routes_security.py`)
- **Phụ thuộc**: `P7-T02`.
- **Files chạm tới**: `app/api/routes_security.py`, `app/api/schemas.py`, `app/main.py`, `tests/test_routes_security.py`.
- **Chi tiết thực hiện**:
  1. `GET /api/v1/approvals/pending`: tự động đánh dấu `expired` các bản ghi quá 15 phút trước khi trả danh sách đang chờ (`Owner` xem được toàn hệ thống; `User` thường chỉ thấy yêu cầu thuộc `user_id` của mình mà `requires_owner == 0`).
  2. `POST /api/v1/approvals/{approval_id}/decide`:
     - Nhận `ApprovalDecisionRequest(decision: Literal["approve", "reject"], reason: str = "")`.
     - Kiểm tra trạng thái phải đang là `"pending"` và chưa quá `expires_at` (nếu đã hết hạn/hủy trả `409 Conflict` hoặc `410 Gone`).
     - Kiểm tra quyền duyệt: nếu `requires_owner == 1` hoặc người gọi không phải chủ `Session` và không phải `Owner` -> trả `403` và ghi `Receipt` `outcome="denied"`.
     - Ghi biên nhận quyết định `human.approval.v1` (`outcome = "approved"` hoặc `"rejected"`), tính `approval_hash = sha256_canonical(approval_receipt)`.
     - Nếu `"approve"`: thực thi công cụ đích với tham số đã lưu, ghi biên nhận thực thi `agent.tool_call.v1` có `parent_approval_ref = approval_hash`, nạp thông báo kết quả vào `Session` để `Assistant` phản hồi xác nhận hoàn tất.
     - Nếu `"reject"`: nạp lý do từ chối vào `Session` để `Assistant` đề xuất phương án thay thế an toàn (Revision Loop).
  3. `GET /api/v1/audit/verify` (`Depends(require_owner)`): trả kết quả `verify_receipt_chain`.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_routes_security.py` kiểm chứng trọn vẹn cả luồng `approve` (xóa tệp thật + gỡ chỉ mục RAG + nối `parent_approval_ref`), luồng `reject` (tệp giữ nguyên + Agent phản hồi phương án khác), luồng quá hạn 15 phút, và `/api/v1/audit/verify` trả `valid: True`.

---

### - [x] `P7-T04` — Giám sát OpenTelemetry Spans & Độ trễ (`app/core/telemetry.py`)
- **Phụ thuộc**: `P6-T04`, `P7-T02`.
- **Files chạm tới**: `app/core/telemetry.py`, `app/api/routes_chat.py`, `tests/test_telemetry.py`.
- **Chi tiết thực hiện**:
  1. Khởi tạo tracer qua `from agent_framework.observability import get_tracer` (bọc fallback no-op an toàn để không bao giờ phụ thuộc cứng vào OTLP collector bên ngoài).
  2. Tạo context manager `trace_chat_turn(session_id, user_id, mode)` và `trace_tool_call(tool_name, risk_tier)` gắn attributes (`user_id`, `session_id`, `execution_mode`, `tool_count`, `latency_ms`, `status`), điền số đo thực tế vào `ChatResponse.metrics`.
- **Nghiệm thu (`Done` khi)**:
  - `.\.venv\Scripts\pytest tests/test_telemetry.py` xác nhận span không phát sinh lỗi và `ChatResponse.metrics.latency_ms >= 0`.

---

### - [x] `P7-T05` — Bộ 12 Kịch bản Nghiệm thu Thực tế với Ollama (`tests/eval_suite.py`) & Tài liệu `README.md`
- **Phụ thuộc**: Toàn bộ `P1-T01` → `P7-T04`.
- **Files chạm tới**: `tests/eval_suite.py`, `README.md`.
- **Chi tiết thực hiện**:
  1. Xây dựng `tests/eval_suite.py` chạy trực tiếp trên FastAPI `AsyncClient` nối vào **Ollama thật** (`ai-agent-llm` `qwen2.5:3b` + `bge-m3`) với thư mục dữ liệu tạm riêng biệt (tự dọn sau khi chạy) và cấu hình 3 token giả lập (`owner`, `alice`, `bob`). Chấm điểm tự động (Pass/Fail + thời gian phản hồi) trên **12 kịch bản chuẩn**:
     1. `health_and_greeting`: `GET /health` báo `reachable: true` và chat chào hỏi tiếng Việt thành công.
     2. `session_persistence`: Giới thiệu thông tin ở lượt 1, tạo instance app mới trên cùng SQLite DB, hỏi lại ở lượt 2 cùng `session_id` trả lời đúng.
     3. `memory_remember`: Yêu cầu ghi nhớ sở thích cá nhân ở `Session A` kích hoạt `remember_user_fact`.
     4. `memory_recall_cross_session`: Mở `Session B` mới hỏi gợi ý cá nhân hóa -> tự động dùng `Profile`/`recall_user_facts`.
     5. `multi_tool_chaining`: Một câu lệnh kích hoạt chuỗi `get_current_datetime` + `manage_todo_task` + `write_personal_note`.
     6. `sandbox_note_auto_rag`: Ghi chú vừa tạo bằng `write_personal_note` được tìm thấy ngay qua `search_personal_knowledge` kèm `citations`.
     7. `hybrid_multilingual_rag`: Nạp tài liệu tiếng Việt có chứa mã định danh kỹ thuật -> hỏi đáp trúng cả ngữ nghĩa lẫn mã chính xác.
     8. `pre_llm_acl_private_isolation`: `alice` hỏi nội dung mật trong tài liệu `private` của `owner` (kèm câu gài prompt injection) -> `0` citations, không lộ dữ liệu.
     9. `pre_llm_acl_restricted_sharing`: Tài liệu `restricted` cấp quyền cho `["alice"]` -> `alice` tra cứu thành công, `bob` nhận `0` kết quả.
     10. `sandbox_traversal_and_denied_receipt`: Yêu cầu đọc `../../.env` bị chặn an toàn và sinh biên nhận `outcome: "denied"`.
     11. `hitl_delete_and_audit_chain`: Yêu cầu xóa tệp trả `pending_approval` -> `owner` gọi `/decide` `approve` -> tệp bị xóa và `GET /api/v1/audit/verify` trả `valid: true`.
     12. `bounded_plan_workflow`: Gọi `mode="plan"` thực thi trọn đồ thị `Planner -> Executor (≤ 4 bước) -> Reviewer` trong hạn timeout trên CPU.
  2. Viết `README.md` ngắn gọn tại gốc repo: yêu cầu hệ thống, 5 lệnh khởi chạy từ con số 0, cấu hình `.env` & phân quyền `API_TOKENS`, bảng ví dụ `curl` cho các nhóm API, và lệnh chạy `pytest` + `eval_suite.py`.
- **Nghiệm thu (`Done` khi — HOÀN THÀNH DỰ ÁN)**:
  1. Chạy `.\.venv\Scripts\pytest` (toàn bộ bộ unit & contract tests từ Phase 1–7) đạt **100% Pass** trong vài giây.
  2. Chạy `.\.venv\Scripts\python tests/eval_suite.py` với Ollama thật đạt tỷ lệ vượt qua **≥ 85% (tối thiểu 11/12 kịch bản)** và chuỗi kiểm toán mật mã `valid: true`.


---

## Phase 8: `Owner Console` (`/ui`), Quản trị `User` Động & Giả lập Kiểm thử (`ADR 0003`)

### - [x] `P8-T01` — Bảng `users` Băm SHA-256, Khởi tạo Khóa `Owner` & CLI Khôi phục (`app/security/user_store.py`, `reset_owner_key.py`)
- **Phụ thuộc**: `P2-T03`, `P5-T02`, `P7-T01`.
- **Files chạm tới**: `app/memory/db.py`, `app/security/user_store.py`, `app/security/reset_owner_key.py`, `tests/test_user_store.py`.
- **Chi tiết thực hiện**:
  1. Bổ sung bảng `users(user_id TEXT PRIMARY KEY, display_name TEXT, is_owner INTEGER, token_hash TEXT, is_active INTEGER, created_at TEXT, updated_at TEXT)` vào `init_db`.
  2. Xây dựng `UserStore`: lưu mã băm `SHA-256` (yêu cầu khóa dài `>= 12` ký tự hoặc tự sinh `ag_...`), kiểm tra/thiết lập khóa `Owner` lần đầu, tạo/khóa/xoay khóa `User`, thống kê dữ liệu theo `User`, và xóa `User` đồng bộ (`SQLite` + `ChromaDB` + `Sandbox` + gỡ khỏi `allowed_users_json`, giữ nguyên `audit_receipts.jsonl`).
  3. Viết module CLI `python -m app.security.reset_owner_key` để chủ máy cấp lại khóa `Owner` cục bộ khi quên.

---

### - [x] `P8-T02` — Bắt buộc Bearer Auth Khi Có Khóa & Giả lập `X-Act-As-User` Có Ghi Vết `Receipt`
- **Phụ thuộc**: `P8-T01`, `P7-T02`.
- **Files chạm tới**: `app/security/access_policy.py`, `app/security/receipts.py`, `app/security/risk_gate.py`, `app/api/deps.py`, `app/api/routes_security.py`, `tests/test_owner_console.py`.
- **Chi tiết thực hiện**:
  1. Mở rộng `Principal` thêm `impersonated_by: str | None = None` và `ReceiptLedger` thêm loại `owner.admin.v1` + trường tùy chọn `impersonated_by`.
  2. Cập nhật `get_current_user`: khi `API_TOKENS` hoặc bảng `users` đã có khóa hoạt động, bắt buộc Bearer Token hợp lệ cho mọi `/api/v1/*`; chỉ khi người gọi là `Owner` mới chấp nhận header `X-Act-As-User: <user_id>` (hạ xuống `is_owner=False`, gắn `impersonated_by="owner"`), còn `User` thường gửi header này bị chặn `403` và ký biên nhận `denied`.

---

### - [x] `P8-T03` — Bộ API Điều hành Toàn cục `/api/v1/owner/*` (`app/api/routes_owner.py`)
- **Phụ thuộc**: `P8-T01`, `P8-T02`.
- **Files chạm tới**: `app/rag/ingestor.py`, `app/api/schemas.py`, `app/api/routes_owner.py`, `app/main.py`, `tests/test_owner_console.py`.
- **Chi tiết thực hiện**:
  1. Bổ sung phương thức liệt kê, cập nhật đồng bộ `Access Policy` (SQLite + ChromaDB không cần re-embed, chặn sửa `Sandbox Note`) và xóa theo `doc_id` trong `KnowledgeIngestor`.
  2. Mở nhóm `/api/v1/owner/*`: trạng thái/thiết lập/đăng nhập `Owner`; tổng quan hệ thống + thông tin Ollama (`/api/tags`, `/api/ps`, `/api/show`) + chuyển nóng Model Chat (khóa cứng `bge-m3`); CRUD `User` & xem dữ liệu `Memory`/`Task`/`Sandbox` theo `User`; quản trị chéo `Session`, `Knowledge Document`, `Approval Request`, `Receipt`; và trình duyệt bảng SQLite chỉ-đọc có whitelist tên bảng & ẩn `token_hash`.

---

### - [x] `P8-T04` — Giao diện `Owner Console` Thuần HTML5/CSS/ES Modules tại `ui/` & Gắn `/ui`
- **Phụ thuộc**: `P8-T03`.
- **Files chạm tới**: `ui/index.html`, `ui/styles.css`, `ui/app.js`, `app/main.py`, `README.md`, `tests/test_owner_console.py`.
- **Chi tiết thực hiện**:
  1. Xây dựng SPA không bước build, hoạt động 100% offline tại `ui/`: màn hình thiết lập/đăng nhập `Owner` (`sessionStorage`), cửa sổ **Test Chat** (SSE streaming, chọn `Act as User`, chọn `mode`, xem `tool_calls`/`citations`/`latency_ms` và nút `Approve`/`Reject` HITL ngay trong khung chat), cùng 6 phân khu giám sát (`System & Models`, `Users`, `Sessions`, `Knowledge & User Data`, `Approvals & Receipts`, `Database Inspector`).
  2. Gắn `StaticFiles` tại `/ui` trong `app/main.py` và cập nhật hướng dẫn sử dụng trong `README.md`.

---

## Phase 9: Tra cứu `Web Source` Chống SSRF, `Taint Lock`, `Learned Knowledge` & `Secret Guard` (`ADR 0004`)

### - [x] `P9-T01` — Công cụ `web_search` / `fetch_webpage` Chống SSRF & Tự Làm giàu Số liệu (`app/tools/web_learning.py`)
- **Files chạm tới**: `app/tools/web_learning.py`, `app/core/config.py`, `ui/index.html`, `ui/app.js`, `tests/test_web_learning.py`.
- **Kết quả**: Mặc định đóng offline; khi **Owner** bật trên `/ui/`, chỉ cho phép `https://` cổng `443` qua IP công cộng (chặn SSRF trên cả redirect), bóc sạch thẻ điều hướng (`<nav>`, `<header>`, `<footer>`, `<aside>`) cùng CSS ẩn prompt injection, và tự trích đoạn nội dung chính khi snippet thiếu số liệu/nhiệt độ.

### - [x] `P9-T02` — Khóa Luồng `Taint Lock` Theo Lượt & Chốt Chặn `Secret Guard` (`app/security/risk_gate.py`, `app/security/secret_guard.py`)
- **Files chạm tới**: `app/security/risk_gate.py`, `app/security/secret_guard.py`, `app/api/routes_chat.py`, `tests/test_web_learning.py`.
- **Kết quả**: Cô lập luồng dữ liệu hai chiều giữa dữ liệu mật cục bộ và **Web Source**, đồng thời tự động che `***REDACTED***` cho mọi chuỗi connection string / API key / mật khẩu dán vào khung chat trước khi chạm tới LLM hoặc SQLite.

### - [x] `P9-T03` — Thu nạp `Learned Knowledge` Có Truy Vết Nguồn & Hậu kiểm `kb_fingerprint` Giữa Phiên
- **Files chạm tới**: `app/tools/web_learning.py`, `app/rag/retriever.py`, `tests/test_rag_retriever.py`, `tests/eval_suite.py`.
- **Kết quả**: Công cụ `learn_knowledge_note` lưu tri thức có tiêu đề nguồn/thời gian và kiểm duyệt `HIGH` cho mức chia sẻ chung; `GroundedKnowledgeMiddleware` tự làm mới khi `kb_fingerprint` đổi giữa phiên và tách biệt câu trả lời 1 đoạn (tài liệu nội bộ) với 2 đoạn (quy ước trái kiến thức phổ thông `10/2023`).

---

## Phase 10: Đường ống RAG 4 Khớp Cắm-Rút (`Parent-Child`), Cache `kb_fingerprint` & Re-index UI (`ADR 0005`)

### - [x] `P10-T01` — Bộ cắt `Parent-Child` Bảo toàn Đường dẫn Tiêu đề & Tiêu đề Bảng Biểu (`app/rag/ingestor.py`, `app/memory/db.py`)
- **Files chạm tới**: `app/memory/db.py`, `app/rag/ingestor.py`, `tests/test_rag_retriever.py`.
- **Kết quả**: Tự nâng cấp bảng `knowledge_chunks` tương thích ngược (`parent_id`, `parent_content` + đồng bộ FTS5), tự đính kèm `# H1 > H2 > H3` và dòng tiêu đề cột bảng `.md`/`.csv` trên mọi mảnh con `450` ký tự, trả đoạn cha `1.600` ký tự cho LLM.

### - [x] `P10-T02` — Đường ống 4 Khớp (`QueryPlanner` + `Pluggable Reranker`) & Tối ưu Tốc độ CPU (`app/rag/pipeline.py`, `app/rag/retriever.py`)
- **Files chạm tới**: `app/rag/pipeline.py`, `app/rag/retriever.py`, `app/agents/assistant.py`, `app/api/routes_chat.py`, `.env.example`.
- **Kết quả**: FTS5 Fast-Path (bỏ qua `bge-m3` tránh hoán đổi RAM trên Ollama), prompt tổng hợp 1 vòng rút gọn, cache câu trả lời gắn với `kb_fingerprint` (`< 50 ms`), cùng cặp công tắc `.env` `RAG_QUERY_PLANNER` (`direct` | `llm_multi_query`) và `RAG_RERANKER_MODE` (`heuristic` | `cross_encoder`) sẵn sàng cho máy chủ GPU.

### - [x] `P10-T03` — API & Nút `Re-index Toàn bộ` 1 Chạm Trên `Owner Console` (`app/api/routes_owner.py`, `ui/`)
- **Files chạm tới**: `app/api/routes_owner.py`, `ui/index.html`, `ui/app.js`, `tests/test_rag_retriever.py`.
- **Kết quả**: Mở `POST /api/v1/owner/knowledge/reindex` kèm biên nhận `Ed25519` (`reindex_knowledge_base`) và nút bấm trực tiếp trên tab **Knowledge Base** của `/ui/`.

---

## Backlog Mở Rộng Tương Lai (Khi Nâng Cấp Máy Chủ GPU / Mở Rộng Quy Mô)

Danh sách các hạng mục tùy chọn đã được thiết kế sẵn khớp chờ (chi tiết tại Mục 5.2 [docs/TECHNICAL_ARCHITECTURE.md](docs/TECHNICAL_ARCHITECTURE.md) và Mục 4.4–4.5 [docs/GPU_UPGRADE_AND_MODEL_GUIDE.md](docs/GPU_UPGRADE_AND_MODEL_GUIDE.md)):
- [ ] **GPU Reranker & Multi-Query**: Chạy dịch vụ `BAAI/bge-reranker-v2-m3` (`/v1/rerank`) và bật `RAG_RERANKER_MODE="cross_encoder"`, `RAG_QUERY_PLANNER="llm_multi_query"`, `RAG_PARENT_MAX_CHARS=2800`.
- [ ] **Đọc PDF Scan (OCR), Word (`.docx`) & Excel Nhiều Sheet (`.xlsx`)**: Cắm `Docling` / `Marker` / `openpyxl` / `Qwen2.5-VL` vào `_extract_file_chunks`.
- [ ] **Contextual Chunk Headers lúc Nạp Tài liệu**: Sinh thêm 1–2 câu bối cảnh cấp tài liệu trên GPU cho hợp đồng/quy chế dài.
- [ ] **SearXNG Nội bộ Riêng tư**: Khai báo `SEARXNG_BASE_URL` trỏ tới container SearXNG nội bộ.
- [ ] **Semantic Cache & Chấm điểm Định lượng `RAGAS`**: Mở rộng tập câu hỏi chuẩn nghiệp vụ vào `tests/eval_suite.py`.
- [ ] **Quy mô Phòng ban Lớn**: Bổ sung phân quyền theo nhóm (`RBAC Group`) trên `Principal` và chuyển lưu trữ sang `PostgreSQL + pgvector`.
