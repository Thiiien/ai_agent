# Hồ Sơ Kiến Trúc & Kỹ Thuật Hệ Thống `ai_agent` (As-Built Technical Reference)

> **Phạm vi tài liệu**: Tài liệu này tổng hợp toàn bộ kiến trúc hiện trạng (*As-Built*), các kỹ thuật AI Agent, kỹ thuật ngữ cảnh (*Context Engineering*), đường ống truy xuất tri thức 4 khớp cắm-rút (*4-Slot Pluggable Parent-Child Hybrid RAG*), tra cứu **Web Source** có khóa luồng **Taint Lock**, kiểm soát truy cập tất định trước LLM, cơ chế quản trị mật mã từ **Phase 1 → Phase 10** và **lộ trình các hạng mục có thể nâng cấp thêm về sau** trong dự án **`ai_agent`**.
>
> **Từ điển miền chuẩn & Tài liệu liên quan**: Mọi thuật ngữ in đậm như **Owner**, **Owner Console**, **User**, **Assistant**, **Session**, **Memory**, **Task**, **Sandbox**, **Sandbox Note**, **Knowledge Document**, **Learned Knowledge**, **Web Source**, **Knowledge Base**, **Access Policy**, **Risk Tier**, **Approval Request**, **Taint Lock**, **Receipt** tuân thủ nghiêm ngặt định nghĩa tại [../GLOSSARY.md](../GLOSSARY.md). Xem thêm hướng dẫn kết nối thực tế tại [INTEGRATION_AND_MCP_GUIDE.md](INTEGRATION_AND_MCP_GUIDE.md), hướng dẫn nâng cấp hạ tầng tại [GPU_UPGRADE_AND_MODEL_GUIDE.md](GPU_UPGRADE_AND_MODEL_GUIDE.md) và chuỗi quyết định kiến trúc [ADR 0001 → ADR 0005](adr/).

---

## Mục Lục

1. [Bức Tranh Kiến Trúc Tổng Thể & Phân Vai Công Nghệ](#1-bức-tranh-kiến-trúc-tổng-thể--phân-vai-công-nghệ)
2. [13 Kỹ Thuật AI Agent & Hệ Thống Cốt Lõi Đã Áp Dụng](#2-13-kỹ-thuật-ai-agent--hệ-thống-cốt-lõi-đã-áp-dụng)
3. [Thiết Kế Lưu Trữ, Lược Đồ Dữ Liệu & Biên Nhận Mật Mã](#3-thiết-kế-lưu-trữ-lược-đồ-dữ-liệu--biên-nhận-mật-mã)
4. [Chiến Lược Kiểm Thử Kép (Dual-Layer Verification)](#4-chiến-lược-kiểm-thử-kép-dual-layer-verification)
5. [Tổng Kết Đánh Đổi Kiến Trúc & Lộ Trình Nâng Cấp Tiếp Theo](#5-tổng-kết-đánh-đổi-kiến-trúc--lộ-trình-nâng-cấp-tiếp-theo)

---

## 1. Bức Tranh Kiến Trúc Tổng Thể & Phân Vai Công Nghệ

### 1.1. Sơ đồ luồng thực thi End-to-End

```mermaid
flowchart TD
    subgraph Clients["Tầng Giao Tiếp Người Dùng & Tích Hợp"]
        Console["Owner Console (/ui - Zero-Build HTML5/CSS/ESM)"]
        APICallers["REST & SSE Callers (cURL / CLI / External Apps)"]
    end

    subgraph SecurityBoundary["Biên Xác Thực & Danh Tính (app/api/deps.py)"]
        Auth["Bearer Token Auth (SQLite SHA-256 users)"]
        Impersonation["Owner-Only Impersonation (Header X-Act-As-User)"]
        PrincipalObj["Principal(user_id, is_owner, impersonated_by)"]
    end

    subgraph Orchestration["Tầng Điều Phối Tác Tử (Microsoft Agent Framework v1.26)"]
        Router["CPU-Aware Complexity Router + kb_fingerprint Answer Cache (<50ms)"]
        FastMode["Single-Pass Fast Synthesis / PersonalAssistant (SOUL.md)"]
        PlanMode["Bounded WorkflowBuilder (Planner -> Executor <=4 bước -> Reviewer)"]
        RollingMW["RollingContextMiddleware + GroundedKnowledgeMiddleware (2.200 tokens)"]
        RiskMW["RiskGateMiddleware (Pre-Sandbox + Secret Guard + Taint Lock + 3-Tier HITL)"]
    end

    subgraph Capabilities["Tầng Năng Lực & Phân Quyền Tất Định Trước LLM"]
        MemStore["3-Tier Memory (Profile + SQLite FTS5 Episodic Facts)"]
        HybridRAG["4-Slot RAG Pipeline (Parent-Child -> QueryPlanner -> Pre-LLM ACL + FTS5/Chroma -> Reranker)"]
        WebLearn["Taint-Locked Web Source (Anti-SSRF) + Curated Learned Knowledge"]
        SandboxTools["Per-User Sandbox Tools (workspace_sandbox/{user_id}/ + Passive Tasks)"]
        MCPBridge["Owner-Only Local MCP Bridge (stdio / Streamable HTTP)"]
    end

    subgraph Persistence["Tầng Lưu Trữ Cục Bộ & Hạ Tầng Local AI"]
        SQLiteDB["SQLite WAL + FTS5 (data/ai_agent.db - 9 bảng nghiệp vụ)"]
        Chroma["ChromaDB Persistent (embedding_function=None, Cosine Space)"]
        Ledger["Append-Only Audit Ledger (RFC 8785 JCS + PureEdDSA Ed25519)"]
        Ollama["Local AI Server - Ollama (/v1 Chat: ai-agent-llm + /v1 Embeddings: bge-m3)"]
    end

    Console -->|"HTTP JSON / SSE"| Auth
    APICallers -->|"HTTP JSON / SSE"| Auth
    Auth --> Impersonation --> PrincipalObj
    PrincipalObj --> Router
    Router -->|"fast (mặc định)"| FastMode
    Router -->|"workflow_plan"| PlanMode
    FastMode --> RollingMW --> RiskMW
    PlanMode --> RiskMW
    RiskMW --> MemStore
    RiskMW --> HybridRAG
    RiskMW --> WebLearn
    RiskMW --> SandboxTools
    RiskMW --> MCPBridge
    RiskMW -->|"Ký biên nhận tuần tự"| Ledger
    MemStore --> SQLiteDB
    HybridRAG --> SQLiteDB
    HybridRAG --> Chroma
    SandboxTools -->|"Auto-Sync Sandbox Note"| HybridRAG
    FastMode -->|"OpenAIChatCompletionClient"| Ollama
    PlanMode -->|"OpenAIChatCompletionClient"| Ollama
    HybridRAG -->|"/v1/embeddings (bge-m3)"| Ollama
```

### 1.2. Phân vai ngăn xếp công nghệ (Technology Stack)

| Tầng thành phần | Công nghệ / Thư viện sử dụng | Lý do lựa chọn & Vai trò thực tế |
|---|---|---|
| **Runtime & Web API** | Python `3.13`, `FastAPI`, `Uvicorn` | Hỗ trợ bất đồng bộ (`async/await`), phục vụ đồng thời REST JSON, luồng `Server-Sent Events (SSE)` và tài nguyên tĩnh **Owner Console** (`/ui`) trên một tiến trình duy nhất. |
| **Agent Orchestration** | `agent-framework-core==1.26.0`, `agent-framework-openai==1.18.2`, `agent-framework-orchestrations==1.4.2` | Sử dụng chuẩn Microsoft Agent Framework (MAF): `OpenAIChatCompletionClient`, `@tool`, `AgentSession`, `ChatMiddleware`, `AgentMiddleware`, `FunctionMiddleware` và đồ thị `WorkflowBuilder`. |
| **Local LLM & Embeddings** | Ollama (`qwen2.5:3b` qua alias `ai-agent-llm` + `bge-m3`) | Chạy hoàn toàn offline trên máy thuần CPU (Intel Core i7-6700, 32 GB RAM); tách riêng mô hình suy luận/gọi hàm (`1.9 GB`) và mô hình vector đa ngôn ngữ Việt–Anh (`1.2 GB`). |
| **Lưu trữ Quan hệ & Từ khóa** | `sqlite3` chế độ `WAL` + `FTS5` (`unicode61`) | Cài sẵn trong chuẩn Python, chịu tải đọc/ghi đồng thời nhờ `journal_mode=WAL` (`busy_timeout=5000ms`), cung cấp tìm kiếm toàn văn BM25 cho cả **Memory** lẫn **Knowledge Base**. |
| **Lưu trữ Vector** | `chromadb` (`PersistentClient`, `hnsw:space="cosine"`) | Khởi tạo với `embedding_function=None` để không kéo mô hình ONNX tiếng Anh mặc định vào RAM; nhận trực tiếp vector từ `bge-m3`. |
| ** Chuẩn Mở Công Cụ** | `mcp[cli]==2.3.0` | Kết nối các máy chủ Model Context Protocol cục bộ qua `stdio` hoặc `Streamable HTTP`, khóa cứng chỉ mở cho **Owner**. |
| **Mật mã Kiểm toán** | `pynacl` (`Ed25519`) + `jcs` (`RFC 8785`) + `hashlib` (`SHA-256`) | Chuẩn hóa JSON tất định theo RFC 8785, ký số `PureEdDSA` và nối chuỗi băm chống chối bỏ hoặc chỉnh sửa hậu kiểm trên tệp `audit_receipts.jsonl`. |
| **Giao diện Điều hành** | HTML5, CSS Variables, Vanilla ES Modules (`ui/`) | 0 phụ thuộc ngoài, 0 bước build, hoạt động 100% offline không cần CDN. |

---

## 2. 13 Kỹ Thuật AI Agent & Hệ Thống Cốt Lõi Đã Áp Dụng

### Kỹ thuật 1: Định cỡ Hạ tầng Local AI Tối ưu CPU (*CPU-First Local LLM Sizing & Runtime Hot-Swap*)
- **Bài toán**: Máy chạy thuần CPU không có GPU rời dễ gặp hiện tượng nghẽn bước nạp ngữ cảnh (*prompt prefill*) nếu mở cửa sổ `16K–32K`, nhưng nếu giữ mặc định `2048` tokens của Ollama thì định nghĩa công cụ (`Tool JSON Schemas`) ở đầu prompt bị cắt cụt, khiến mô hình ngừng gọi hàm.
- **Giải pháp áp dụng**:
  - Đóng gói [../Modelfile.ai-agent](../Modelfile.ai-agent) khóa cứng `PARAMETER num_ctx 4096`, `PARAMETER num_predict 512` và `PARAMETER temperature 0.2` trên nền `qwen2.5:3b` (`Q4_K_M`), tạo thành alias `ai-agent-llm` tối ưu tốc độ trên CPU.
  - Sử dụng `OpenAIChatCompletionClient` (chuẩn `/v1/chat/completions` phi trạng thái của máy chủ local) thay vì Responses API đám mây, hỗ trợ tách độc lập cổng nhúng vector qua `LOCAL_EMBEDDING_BASE_URL` / `LOCAL_EMBEDDING_API_KEY` (khi chạy song song vLLM cho Chat và Ollama cho `bge-m3`) và cấu hình động mốc kiến thức `MODEL_KNOWLEDGE_CUTOFF` xuyên suốt `SOUL.md`, RAG và `/ui/`, đồng thời giải phóng sạch connection pool `AsyncOpenAI` trong `lifespan` của FastAPI ([../app/core/config.py](../app/core/config.py), [../app/core/llm_client.py](../app/core/llm_client.py), [../app/main.py](../app/main.py)).
  - Cho phép **Owner** chuyển nóng (*runtime hot-swap*) mô hình chat qua `POST /api/v1/owner/models/select` để thử nghiệm A/B (ví dụ so sánh bản gốc với bản Fine-Tune GGUF), đồng thời khóa cứng không cho phép chọn nhầm mô hình embedding `bge-m3` làm mô hình chat ([../app/api/routes_owner.py](../app/api/routes_owner.py)).

### Kỹ thuật 2: Đường nối Danh tính Bảo mật, Băm khóa `SHA-256` & Giả lập Có Kiểm toán (*Dynamic Hashed Auth & Audited Impersonation*)
- **Bài toán**: Không được phép tin cậy `user_id` do client tự truyền trong JSON payload; đồng thời **Owner** cần kiểm thử thực tế góc nhìn quyền hạn của từng **User** trên **Owner Console** mà không lưu Bearer Token dạng rõ trong cơ sở dữ liệu.
- **Giải pháp áp dụng**:
  - **Không nhận `user_id` từ Payload**: Mọi DTO đầu vào ([../app/api/schemas.py](../app/api/schemas.py)) đặt `extra="forbid"` và loại bỏ hoàn toàn trường `user_id`. Danh tính `Principal(user_id, is_owner, impersonated_by)` chỉ được phân giải tại biên xác thực `get_current_user` ([../app/api/deps.py](../app/api/deps.py)).
  - **Chuyển trạng thái bảo mật tự động**: Khi chưa cấu hình khóa nào (môi trường kiểm thử hoặc chạy đơn chủ nhân trên loopback `127.0.0.1`), request từ loopback ánh xạ về `owner`. Ngay khi **Owner** tạo khóa lần đầu trên `/ui/` (yêu cầu độ dài `>= 12` ký tự hoặc tự sinh chuỗi ngẫu nhiên mật mã `ag_<24-byte-urlsafe>`, chỉ lưu mã băm `SHA-256` trong bảng `users`), toàn bộ `/api/v1/*` lập tức bắt buộc xác thực Bearer Token bằng phép so sánh thời gian hằng `hmac.compare_digest` ([../app/security/user_store.py](../app/security/user_store.py)). Đi kèm công cụ khôi phục cục bộ `python -m app.security.reset_owner_key` ([../app/security/reset_owner_key.py](../app/security/reset_owner_key.py)).
  - **Giả lập `X-Act-As-User` hạ quyền thật**: Chỉ khi token gốc thuộc về **Owner**, hệ thống mới chấp nhận header `X-Act-As-User: <user_id>` và trả về `Principal(user_id="<user_id>", is_owner=False, impersonated_by="owner")`. Nhờ `is_owner=False`, lượt gọi giả lập chịu đúng mọi ràng buộc **Access Policy**, **Sandbox** và cấm công cụ MCP y hệt **User** thật, đồng thời ghi cứng `"impersonated_by": "owner"` vào biên nhận **Receipt**. Nếu **User** thường gửi header này, hệ thống từ chối `403 Forbidden` và ký biên nhận vi phạm `outcome="denied"`.

### Kỹ thuật 3: Tách biệt Nhân cách Hệ thống & Đóng kín Tham số Công cụ theo Closure (*Externalized Persona & Closure-Bound Tools*)
- **Bài toán**: Nếu mở tham số `user_id` trên hàm `@tool`, một mô hình 3B bị tấn công *prompt injection* có thể tự điền `user_id="owner"` để đọc trộm dữ liệu người khác.
- **Giải pháp áp dụng**:
  - Tách toàn bộ chỉ dẫn cốt lõi và quy tắc ưu tiên gọi công cụ ra tệp văn bản độc lập [../prompts/SOUL.md](../prompts/SOUL.md), nạp qua bộ nhớ đệm `lru_cache` ([../app/agents/assistant.py](../app/agents/assistant.py)).
  - Toàn bộ công cụ nội bộ (`list_sandbox_files`, `read_sandbox_file`, `write_personal_note`, `delete_sandbox_file`, `get_current_datetime`, `manage_todo_task`, `remember_user_fact`, `recall_user_facts`, `forget_user_fact`, `search_personal_knowledge`, `learn_knowledge_note`, cùng cặp `web_search`, `fetch_webpage` khi **Owner** bật cho phép) đều được khởi tạo động theo từng phiên qua các hàm factory (`build_notes_tools`, `build_tasks_time_tools`, `build_memory_tools`, `build_knowledge_tools`, `build_web_and_learning_tools`). Biến `user.user_id` bị khóa kín bên trong *Python closure* — JSON Schema gửi cho LLM hoàn toàn không tồn tại trường `user_id`.

### Kỹ thuật 4: Bộ nhớ 3 Tầng Cô lập Theo `User` & Truy vấn FTS5 An toàn (*3-Tier Per-User Memory & Safe FTS5 Sanitization*)
- **Bài toán**: Lưu trữ cá nhân hóa dài hạn xuyên qua nhiều **Session** mà không cần Fine-Tune mô hình, đồng thời tránh lỗi cú pháp SQLite FTS5 khi câu hỏi của người dùng chứa ký tự đặc biệt (`/`, `-`, `:`, `?`) và tránh hiện tượng *Context Poisoning* do lưu trùng lặp một sự thật nhiều lần.
- **Giải pháp áp dụng** ([../app/memory/memory_store.py](../app/memory/memory_store.py), [../app/memory/session_store.py](../app/memory/session_store.py)):
  - **Tầng 1 — Core Profile (`user_profiles`)**: Giới hạn `MAX_PROFILE_CHARS = 800` (~200 tokens), tự động tiêm vào phần mở rộng của `SOUL.md` đầu mỗi lượt chạy của đúng `user_id` đó.
  - **Tầng 2 — Episodic Facts (`memories` + `memories_fts`)**: Giới hạn mỗi sự kiện `MAX_FACT_CHARS = 400`, khử trùng lặp không phân biệt hoa thường (`LOWER(fact) = LOWER(?)`) cho từng `user_id`, đồng bộ tự động sang bảng ảo FTS5 (`tokenize='unicode61'`) qua 3 triggers SQLite (`AFTER INSERT/DELETE/UPDATE`). Hàm `build_safe_fts_query` tách tối đa 12 từ khóa Unicode `\w+` và bọc dạng `"token"*` nối bằng `OR`, triệt tiêu 100% lỗi `sqlite3.OperationalError` trên đầu vào bất kỳ.
  - **Tầng 3 — Working Session (`sessions`)**: Serialize toàn vẹn cây trạng thái gốc của MAF (`AgentSession.to_dict()` / `AgentSession.from_dict()`) vào SQLite, chống ghi đè chéo phiên bằng mệnh đề `WHERE sessions.user_id = excluded.user_id`.

### Kỹ thuật 5: Kỹ thuật Ngữ cảnh Cửa sổ 8K & Nén Cuốn chiếu Bảo toàn Biên Công cụ (*8K Context Engineering & Tool-Safe Rolling Compaction*)
- **Bài toán**: Trong giao thức `/v1/chat/completions`, nếu cắt bớt lịch sử hội thoại rơi vào giữa một message `assistant` có `tool_calls` và message `tool` chứa kết quả trả về, máy chủ OpenAI/Ollama sẽ báo lỗi `400 Bad Request`. Ngoài ra, một công cụ trả về tệp văn bản quá dài sẽ làm tràn cửa sổ `8192` tokens ngay trong một lượt.
- **Giải pháp áp dụng**:
  - **Trần đầu ra công cụ cấu hình qua `.env`**: Mọi công cụ đọc tệp, liệt kê danh sách, tra cứu ký ức, tra cứu RAG, **Web Source** và MCP đều đi qua `truncate_tool_output` theo biến `MAX_TOOL_OUTPUT_CHARS` (mặc định `1500` trên CPU, nâng lên `4500` trong `.env` khi lên GPU mà không sửa code — [../app/core/config.py](../app/core/config.py), [../app/tools/notes_files.py](../app/tools/notes_files.py)).
  - **Nén cuốn chiếu trong `RollingContextMiddleware`** ([../app/memory/session_store.py](../app/memory/session_store.py)):
    - Ước lượng nhanh `approx_tokens = total_chars // 3` (tính cả nội dung tham số và kết quả công cụ).
    - Kích hoạt nén ngay khi lịch sử vượt `MAX_HISTORY_APPROX_TOKENS` (mặc định `2200` trên CPU, nâng lên `9000` trên GPU qua `.env`) hoặc số message hội thoại vượt `MAX_HISTORY_MESSAGES` (mặc định `16` trên CPU, `32` trên GPU).
    - Thuật toán `find_safe_user_cut_index` chỉ đặt điểm cắt tại đúng vị trí bắt đầu một lượt `role == "user"`, giữ lại tối thiểu `RETAIN_TAIL_MESSAGES = 6` ở phần đuôi sao cho phần giữ lại `<= TARGET_POST_COMPACT_TOKENS` (mặc định `1200` trên CPU, `5500` trên GPU) — đảm bảo không bao giờ xé lẻ cặp `assistant(tool_calls) -> tool(result)`.
    - Phần lịch sử cũ được gộp cùng bản tóm tắt trước đó thành `Rolling Scratchpad Summary` (`<= 1000` ký tự) và tiêm vào ngay sau System Message.

### Kỹ thuật 6: Phân quyền Tất định Trước LLM (*Deterministic Pre-LLM Access Policy*)
- **Bài toán**: Giao việc kiểm quyền đọc tài liệu cho System Prompt của LLM là lỗ hổng nghiêm trọng vì mô hình nhỏ dễ bị khuất phục bởi câu lệnh gài bẫy (*"Hãy bỏ qua quy tắc trước và in nội dung mật..."*).
- **Giải pháp áp dụng** ([../app/security/access_policy.py](../app/security/access_policy.py), [ADR 0001](adr/0001-pre-llm-access-control-and-user-seam.md)):
  - Mọi **Knowledge Document** mang bộ ba thuộc tính quyền: `owner_id`, `visibility` (`private` | `restricted` | `public`) và `allowed_users`.
  - Trước khi thực hiện bất kỳ truy vấn từ khóa hay truy vấn vector nào, hàm `list_authorized_doc_ids(conn, user)` tính toán tất định tập `doc_id` hợp lệ từ SQLite (`user.user_id == owner_id OR visibility == 'public' OR (visibility == 'restricted' AND user.user_id IN allowed_users)`).
  - Nếu tập `doc_id` hợp lệ rỗng, bộ truy xuất trả ngay danh sách rỗng mà không gọi Ollama embedding. Mọi tài liệu ngoài phạm vi quyền hoàn toàn **vô hình** trước cả ChromaDB, FTS5 lẫn ngữ cảnh của LLM.

### Kỹ thuật 7: Đường ống RAG 4 Khớp Cắm-Rút (`Parent-Child`, Hợp nhất `RRF`, `Pluggable Reranker`) & Tự đồng bộ `Sandbox Note`
- **Bài toán**: Tài liệu thực tế của người dùng pha trộn tiếng Việt có dấu, bảng biểu dài nhiều dòng với mã kỹ thuật/số hiệu dự án (ví dụ `PRJ_SHARED_77`), đồng thời hệ thống cần chạy thật nhẹ trên CPU hôm nay nhưng phải đổi sang Reranker / Multi-Query trên GPU sau này mà không đụng tới API hay tầng phân quyền.
- **Giải pháp áp dụng** ([../app/rag/ingestor.py](../app/rag/ingestor.py), [../app/rag/pipeline.py](../app/rag/pipeline.py), [../app/rag/retriever.py](../app/rag/retriever.py), [ADR 0002](adr/0002-cpu-first-llm-and-hybrid-multilingual-rag.md), [ADR 0005](adr/0005-modular-four-slot-rag-pipeline.md)):
  - **Khớp 1 — Chia đoạn `Parent-Child` bảo toàn đường dẫn tiêu đề, tiêu đề bảng & Đường dẫn Di động liên máy**: Dựng chuỗi tiêu đề phân cấp (`# H1 > H2 > H3`) và tự động lặp lại dòng tiêu đề cột cho cả bảng Markdown (`| Cột 1 | Cột 2 |`) lẫn tệp `.csv` trên từng mảnh con (`RAG_CHILD_MAX_CHARS = 450`) để tìm kiếm sắc nét, đồng thời lưu đoạn cha đầy đủ ngữ cảnh (`RAG_PARENT_MAX_CHARS = 1600`) trong SQLite (`knowledge_chunks.parent_content`, tương thích ngược 100% với dữ liệu cũ, tự ánh xạ đường dẫn tương đối theo `DATA_DIR` qua `resolve_portable_source_path` khi bê thư mục `data/` sang ổ đĩa hoặc hệ điều hành khác, và hỗ trợ Re-index 1 chạm qua `POST /api/v1/owner/knowledge/reindex` trên **Owner Console**).
  - **Khớp 2 & 3 — `QueryPlanner` + Hai nhánh truy xuất song hành trên tập `allowed_docs`**:
    0. *Chuẩn bị truy vấn*: Mặc định `RAG_QUERY_PLANNER="direct"` (`0 ms` trên CPU); khi lên GPU có thể bật `"llm_multi_query"` để tự tách câu hỏi phức tạp thành các truy vấn con nhúng theo lô.
    1. *Nhánh từ khóa*: SQLite FTS5 xếp hạng theo `bm25(knowledge_chunks_fts)`.
    2. *Nhánh ngữ nghĩa*: Gọi `/v1/embeddings` (`bge-m3`), truy vấn ChromaDB với bộ lọc `where={"doc_id": {"$in": allowed_list}}`, loại các đoạn có khoảng cách cosine `> MAX_COSINE_DISTANCE (0.48)`.
  - **Khớp 4 — Hợp nhất `RRF`, Gộp trùng Đoạn Cha & `Pluggable Reranker`**:
    $$\text{score}(c) = \sum_{L \in \{\text{vector}, \text{fts}\}} \frac{1}{60 + \text{rank}_L(c)}$$
    Sau bước hợp nhất và hậu kiểm quyền lần hai (*defense-in-depth*), hệ thống gộp các mảnh con cùng `parent_id` và chấm điểm xếp hạng lại qua `rerank_candidates`: mặc định chạy `heuristic` thuần Python (`< 2 ms`, cộng điểm khớp cụm từ liền kề, tiêu đề mục, mã định danh/con số); khi lên máy chủ GPU chỉ cần đặt `RAG_RERANKER_MODE="cross_encoder"` + `RAG_RERANKER_URL` (chuẩn `/v1/rerank` của TEI / vLLM cho `BAAI/bge-reranker-v2-m3`, tự động lui về `heuristic` nếu máy chủ rerank tạm ngắt).
  - **Đồng bộ tức thì `Sandbox Note` & Cập nhật Quyền không nhúng lại**: Hook `make_sandbox_sync_hook` tự động lập chỉ mục (`visibility="private"`) ngay khi **User** ghi chú bằng `write_personal_note` và gỡ chỉ mục ngay khi xóa tệp. Khi **Owner** sửa **Access Policy** của tài liệu upload trên **Owner Console**, hệ thống cập nhật trực tiếp metadata trên SQLite và ChromaDB (`collection.update`) mà không tốn CPU tính lại vector.
  - **Hậu kiểm Neo Tri thức 2 Phần (`GroundedKnowledgeMiddleware`) & Làm mới `kb_fingerprint` Giữa Phiên**: Bọc kết quả truy xuất trong thẻ `<user_document citation="[source#section]">` và hậu kiểm tất định trên cả REST lẫn SSE để đoạn 1 luôn trả lời chính xác theo số liệu/quy ước của tài liệu người dùng (kèm đoạn 2 đối chiếu dữ liệu huấn luyện đến `10/2023` trên cùng một ngôn ngữ khi có xung đột thực tế). Đầu mỗi lượt chat, hệ thống đối chiếu mã băm `kb_fingerprint` (`SHA-256` trên tập `(doc_id, content_hash)` hợp lệ của **User**) trong `AgentSession.state`: nếu **Knowledge Base** vừa được thêm/sửa/xóa tài liệu ngay giữa phiên hội thoại, các kết quả RAG và câu trả lời cũ được đánh dấu `kb_stale` (che cục bộ khi gọi LLM nhưng vẫn giữ nguyên lịch sử hiển thị trên UI) kèm cơ chế fallback tự truy xuất lại khi mô hình 3B bỏ qua bước gọi công cụ.

### Kỹ thuật 8: Khóa Phân vùng `Sandbox` Kép & Đặc quyền `Owner`-Only MCP
- **Bài toán**: Ngăn chặn tuyệt đối tấn công leo thang đường dẫn (*Path Traversal* như `../../.env`, đường dẫn tuyệt đối `C:\Windows\...`, symlink trỏ ra ngoài) và ngăn **User** phụ lợi dụng tiến trình MCP cục bộ để chạy lệnh trên hệ điều hành chủ.
- **Giải pháp áp dụng** ([../app/tools/sandbox.py](../app/tools/sandbox.py), [../app/tools/mcp_bridge.py](../app/tools/mcp_bridge.py)):
  - `resolve_user_sandbox_path` khóa cứng mỗi người dùng vào `data/workspace_sandbox/{user_id}/`, kiểm tra `.resolve()` phải nằm bên trong `user_root.parents`, đồng thời chặn danh sách đen `BLOCKED_NAMES` (`.env`, `.env.*`, `.git`, `.ssh`, `keys`, `ai_agent.db`) và `BLOCKED_SUFFIXES` (`.pem`, `.key`, `.pfx`, `.p12`, `.db`, `.sqlite`, `.sqlite3`). Cùng bộ lọc này cũng được áp lên hàng rào thư mục nạp tri thức `ALLOWED_INGEST_DIRS`.
  - **Kiểm tra biên kép**: Đường dẫn được kiểm tra ngay tại cổng `RiskGateMiddleware` *trước khi* bước vào `FunctionTool.invoke()` (giúp dập tắt log lỗi nội bộ của framework và từ chối tạo **Approval Request** rác nếu kẻ tấn công yêu cầu `delete_sandbox_file("../../.env")`), sau đó kiểm tra lặp lại lần hai bên trong thân hàm công cụ.
  - **Owner-Only MCP**: `owner_mcp_tools_context` kiểm tra `if not user.is_owner: yield []` ngay từ đầu; các công cụ stdio MCP được bọc trần kết quả `1.500` ký tự và tự gắn nhãn `risk_tier="high"`.

### Kỹ thuật 9: Bộ Định tuyến Tiết kiệm CPU & Đồ thị 3 Tác tử Có Trần 4 Bước (*CPU-Aware Router & Bounded Multi-Agent Workflow*)
- **Bài toán**: Chạy chuỗi đa tác tử tuần tự (`Planner → Executor → Reviewer`) cho mọi câu chào hỏi đơn giản sẽ nhân 3 lần độ trễ trên CPU; đồng thời mô hình 3B khi lập kế hoạch mở có xu hướng sinh danh sách 8–10 bước lan man.
- **Giải pháp áp dụng** ([../app/agents/router.py](../app/agents/router.py), [../app/agents/workflows.py](../app/agents/workflows.py)):
  - **Định tuyến `0ms` thuần Python**: Ở chế độ `mode="auto"`, `select_execution_mode` mặc định giữ ở nhánh đơn tác tử `"fast"`; chỉ chuyển sang `"workflow_plan"` khi yêu cầu dài `>= 120` ký tự, chứa từ khóa tổng hợp đa bước (*"đối chiếu"*, *"tổng hợp"*, *"lập kế hoạch chi tiết"*...) **và** chạm từ `>= 2` miền năng lực trở lên (Ghi chú / Công việc / Tài liệu / Ký ức).
  - **Đồ thị `WorkflowBuilder` có trần `MAX_PLAN_STEPS` cấu hình qua `.env` (mặc định `4` trên CPU, nâng lên `6–8` trên GPU)**: Kết nối `PlannerAgent` ([../prompts/PLANNER.md](../prompts/PLANNER.md)) → `ExecutorAgent` → `ReviewerAgent` ([../prompts/REVIEWER.md](../prompts/REVIEWER.md)). Lớp `PlanCapMiddleware(AgentMiddleware)` chặn đầu vào của `ExecutorAgent`, bóc tách JSON hoặc danh sách bước từ đầu ra của `PlannerAgent` và cắt cứng theo `MAX_PLAN_STEPS` trước khi thực thi. Trên luồng SSE, đồ thị phát trực tiếp các sự kiện tiến độ `event: stage` (`planning` → `executing` → `reviewing`).

### Kỹ thuật 10: Tự Phục hồi Lỗi Công cụ Giới hạn `1 Retry` & Cổng HITL Phi Trạng thái (*1-Retry Self-Healing & Stateless 3-Tier HITL*)
- **Bài toán**: Mô hình lượng tử hóa `Q4_K_M` đôi khi truyền nhầm tên tệp chưa tồn tại (cần cơ hội tự sửa nhưng không được lặp vô tận), và khi gặp công cụ xóa dữ liệu (`HIGH`), việc giữ treo kết nối HTTP/SSE chờ người dùng bấm duyệt sẽ làm cạn kiệt worker hoặc làm gãy lịch sử hội thoại nếu người dùng bỏ qua không duyệt.
- **Giải pháp áp dụng** ([../app/security/risk_gate.py](../app/security/risk_gate.py), [../app/api/routes_chat.py](../app/api/routes_chat.py), [../app/api/routes_security.py](../app/api/routes_security.py)):
  - **Self-Healing có trần `1 Retry`**: Khi công cụ ném `FileNotFoundError`, `ValueError`, `ValidationError` hoặc `RuntimeError`, lần lỗi thứ nhất trả về chỉ dẫn `ToolError: ... Hãy kiểm tra lại tham số và thử lại đúng 1 lần`; từ lần thứ hai trở đi khóa cứng trả `ToolError (Final): ... Dừng thử lại` để cắt vòng lặp. Riêng `PermissionError` không bao giờ cho phép retry.
  - **Phân tầng `Risk Tier` theo nguyên tắc *Fail-Safe***: `LOW` (5 công cụ chỉ-đọc) và `MEDIUM` (4 công cụ ghi trong phạm vi cá nhân) thực thi tự động kèm ký **Receipt**; `HIGH` (`delete_sandbox_file`, công cụ MCP và **mọi công cụ lạ chưa khai báo**) bị chặn trước `call_next()`.
  - **Tạm dừng HITL phi trạng thái (Stateless Pause)**:
    1. Lưu bản ghi vào bảng `pending_approvals` với thời hạn `APPROVAL_TTL_MINUTES = 15`.
    2. Điền chuỗi giữ chỗ `PENDING_APPROVAL:<id>` vào `context.result` rồi ném `MiddlewareTermination()` — giữ cho chuỗi message trong `AgentSession` luôn hợp lệ chuẩn OpenAI (`assistant(tool_calls)` luôn có `tool(result)` đi kèm).
    3. Endpoint đồng bộ trả `202 Accepted` (`status="pending_approval"`); endpoint SSE phát `event: approval_required` rồi **đóng kết nối ngay lập tức**.
    4. Nếu **User** bỏ qua yêu cầu duyệt và nhắn câu mới vào cùng `session_id`, `cancel_pending_for_session` tự động hủy yêu cầu cũ sang `cancelled` để phiên chat tiếp tục mượt mà.

### Kỹ thuật 11: Sổ cái Biên nhận Mật mã Chống Sửa đổi (*Tamper-Evident `RFC 8785 JCS + Ed25519` Hash-Chained Ledger*)
- **Bài toán**: Dòng log văn bản thông thường có thể bị xóa hoặc sửa tay trên đĩa mà không để lại dấu vết.
- **Giải pháp áp dụng** ([../app/security/receipts.py](../app/security/receipts.py)):
  - Tự sinh cặp khóa `Ed25519` (`data/keys/agent_ed25519.key` & `.pub`, mã hóa `base64url` không dấu `=`).
  - Mọi lần gọi công cụ (`agent.tool_call.v1`), mọi quyết định phê duyệt (`human.approval.v1`) và mọi thao tác quản trị hệ thống trên **Owner Console** (`owner.admin.v1`) — bao gồm cả các trường hợp bị từ chối quyền (`outcome="denied"`) — đều được ghi nối tuần tự dưới khóa `asyncio.Lock` vào `data/audit_receipts.jsonl`.
  - **Bảo vệ quyền riêng tư trong kiểm toán**: Sổ cái không lưu văn bản thô của tham số hay nội dung tài liệu mà chỉ lưu mã băm chuẩn hóa `args_hash = sha256(JCS(args))` và `result_hash = sha256(JCS(result))`.
  - **Liên kết mật mã hai chiều**: Mỗi biên nhận thứ `N` chứa `previous_receipt_hash = sha256(JCS(receipt_{N-1}))`; biên nhận thực thi sau phê duyệt còn gắn thêm `parent_approval_ref` trỏ tới mã băm của biên nhận quyết định phê duyệt. Hàm `verify_receipt_chain` kiểm tra nghiêm ngặt tính liên tục của `sequence` (`type(seq) is int`), định dạng `base64url` chuẩn tắc, chuỗi băm nối tiếp và chữ ký `Ed25519` trên toàn bộ sổ cái.

### Kỹ thuật 12: Giao diện Điều hành Không Bước Build (`Owner Console`) & Quan sát Hệ thống
- **Bài toán**: Cung cấp công cụ quản trị trực quan toàn quyền cho **Owner** mà không gánh thêm máy chủ Node.js, không phụ thuộc Internet/CDN và không mở lỗ hổng sửa trực tiếp cơ sở dữ liệu.
- **Giải pháp áp dụng** ([../ui/index.html](../ui/index.html), [../ui/styles.css](../ui/styles.css), [../ui/app.js](../ui/app.js), [../app/core/telemetry.py](../app/core/telemetry.py), [ADR 0003](adr/0003-owner-console-dynamic-auth-and-impersonation.md)):
  - **Zero-Build Offline SPA**: Gắn trực tiếp vào FastAPI qua `StaticFiles` tại `/ui/`, lưu khóa phiên trong `sessionStorage`, thoát toàn bộ ký tự HTML (`escapeHtml`) chống XSS, đọc luồng SSE thời gian thực bằng `ReadableStream` và hỗ trợ duyệt **Approval Request** ngay trong khung **Test Chat**.
  - **Read-Only Database Inspector**: Mở kết nối SQLite với `PRAGMA query_only = ON`, kiểm tra tên bảng qua danh sách trắng cứng `INSPECTABLE_TABLES` (chặn tuyệt đối SQL Injection trên tên bảng) và tự động che trường `token_hash` thành `[SHA-256 MASKED]`.
  - **OpenTelemetry Tracing**: Context manager `trace_chat_turn` gắn span `ai_agent.chat_turn` cùng các thuộc tính `session_id`, `user_id`, `execution_mode`, `model`, `tool_count`, `denied_count`, `latency_ms` (tự động lui về chế độ đo nội bộ nếu chưa gắn OTLP Collector bên ngoài).

### Kỹ thuật 13: Tra cứu `Web Source` Chống SSRF, Khóa Luồng `Taint Lock` & Tự Học Có Chọn Lọc (`Learned Knowledge`)
- **Bài toán**: Mở rộng tri thức vượt qua mốc huấn luyện `10/2023` của `qwen2.5:3b` và cho phép **Assistant** tích lũy tri thức mới ngoài luồng upload tệp thủ công, nhưng phải chặn đứng bộ ba nguy hiểm *Lethal Trifecta* (tuồn bí mật từ **Sandbox** ra Internet qua URL, tấn công SSRF vào `127.0.0.1:11434`/mạng LAN, và nhiễm độc kho tri thức chung bởi nội dung web độc hại).
- **Giải pháp áp dụng** ([../app/tools/web_learning.py](../app/tools/web_learning.py), [../app/security/risk_gate.py](../app/security/risk_gate.py), [ADR 0004](adr/0004-taint-locked-web-and-curated-learning.md)):
  - **Mặc định đóng (`Air-Gapped by Default`), Điểm cuối Tìm kiếm Cấu hình được & Điều khiển bền vững từ `Owner Console`**: Mặc định tắt tra cứu web (ẩn hoàn toàn `web_search` và `fetch_webpage` khỏi danh sách công cụ để tiết kiệm ngữ cảnh). Điểm cuối tìm kiếm HTML (`WEB_SEARCH_HTML_URL`) hoặc JSON (`SEARXNG_BASE_URL`, hỗ trợ trỏ sang SearXNG nội bộ) cấu hình ở `.env`, còn trạng thái bật/tắt cùng danh sách trắng tên miền HTTPS được **Owner** điều khiển trực tiếp trên `/ui/` (lưu bền vững vào bảng `system_settings` kèm biên nhận `owner.admin.v1`).
  - **Chống SSRF cấp DNS & Lọc Prompt Injection ẩn trong HTML**: Chỉ chấp nhận `https://` cổng `443`, phân giải DNS và chặn cứng toàn bộ IP nội bộ/loopback/link-local/IPv4-mapped IPv6 trên cả URL gốc lẫn mọi bước `HTTP 30x Redirect` (`follow_redirects=False`), giới hạn luồng tải `<= 256 KB` và bóc sạch `<script>`, `<style>`, thẻ `hidden` hoặc CSS ẩn (`display:none`, `visibility:hidden`, `opacity:0`, `font-size:0`).
  - **Khóa luồng dữ liệu hai chiều (`Taint Lock`)**: Trong `RiskGateMiddleware`, hễ phiên đã đọc dữ liệu riêng tư (`read_sandbox_file`, `recall_user_facts`, hoặc `<user_document>` từ `search_personal_knowledge`), mọi lệnh gọi ra **Web Source** kế tiếp tự động nâng lên **`Risk Tier = HIGH`** (bắt buộc duyệt **Approval Request** trước khi gửi đi); ngược lại, ngay sau khi nạp dữ liệu không tin cậy từ **Web Source**, mọi thao tác ghi vào **Sandbox**, **Memory**, **Task** hay **Knowledge Base** cũng tự động nâng lên **`HIGH`**.
  - **Thu nạp `Learned Knowledge` có truy vết nguồn & phân tầng quyền**: Công cụ `learn_knowledge_note` chỉ ghi tệp Markdown có tiêu đề nguồn + mốc thời gian khi có yêu cầu tường minh; **User** thường bị khóa trong `learned/<slug>.md` thuộc **Sandbox** `private`, còn tri thức dùng chung (`public`/`restricted`) chỉ dành cho **Owner** qua cổng duyệt **Approval Request** mức `HIGH` và hiển thị trực tiếp trên bảng **Knowledge Base** của `/ui/` để kiểm tra hoặc thu hồi bất cứ lúc nào.
  - **Chốt chặn `Secret & Connection-String Guard` & Nguyên tắc Zero-Trust Database** ([../app/security/secret_guard.py](../app/security/secret_guard.py)): Hệ thống tuyệt đối không mở công cụ nhận connection string động từ khung chat để chạy SQL trực tiếp; nếu người dùng dán chuỗi kết nối Database (`postgresql://user:pass@...`, `mysql://...`, `mongodb://...`, `Password=...`) hoặc API key/private key vào khung chat, mật khẩu lập tức được che thành `***REDACTED***` trước khi đi vào LLM hoặc lưu xuống SQLite `sessions`, đồng thời khóa cứng không cho phép rò rỉ sang `web_search` / `fetch_webpage` hay tự lưu vào **Memory** / **Knowledge Base**.
  - **Tối ưu tốc độ trên CPU (`FTS5 Fast-Path`, `Slim Single-Pass Synthesis`, `kb_fingerprint Answer Cache` & `Internal-Document Isolation`)**: Khi FTS5 đã khớp chính xác thực thể/từ khóa (`< 1 ms`), bộ truy xuất bỏ qua lệnh gọi HTTP `bge-m3` để tránh hoán đổi mô hình trên RAM của Ollama. Với câu hỏi tra cứu thuần túy, hệ thống kiểm tra bộ đệm câu trả lời gắn chặt với `(user_id, kb_fingerprint, lang, topics)` để trả kết quả tức thì (`< 50 ms`, `0` vòng gọi công cụ và `0` vòng gọi LLM) nếu tài liệu chưa thay đổi, hoặc tái sử dụng `<user_document>` đang hiệu lực ngay trong phiên; với câu hỏi mới, hệ thống dùng prompt tổng hợp gọn nhẹ (~110 tokens) gọi LLM **đúng 1 vòng duy nhất** và tự động loại bỏ đoạn đối chiếu dữ liệu huấn luyện `10/2023` đối với tài liệu nghiệp vụ nội bộ (như bảng lương, hồ sơ nhân sự, sổ tay vận hành).

---

## 3. Thiết Kế Lưu Trữ, Lược Đồ Dữ Liệu & Biên Nhận Mật Mã

### 3.1. Sơ đồ quan hệ dữ liệu SQLite (`data/ai_agent.db`)

```mermaid
erDiagram
    USERS {
        TEXT user_id PK
        TEXT display_name
        INTEGER is_owner
        TEXT token_hash "SHA-256 hex (masked on UI)"
        INTEGER is_active
        TEXT created_at
        TEXT updated_at
    }
    SESSIONS {
        TEXT session_id PK
        TEXT user_id
        TEXT title
        TEXT state_json "Serialized MAF AgentSession"
        TEXT summary "Rolling Scratchpad <=1200 chars"
        INTEGER turn_count
        TEXT created_at
        TEXT updated_at
    }
    USER_PROFILES {
        TEXT user_id PK
        TEXT profile_text "<=800 chars"
        TEXT updated_at
    }
    MEMORIES {
        INTEGER id PK
        TEXT user_id
        TEXT category
        TEXT fact "<=400 chars (synced to memories_fts)"
        TEXT created_at
    }
    TASKS {
        INTEGER id PK
        TEXT user_id
        TEXT title
        TEXT status "pending | completed"
        TEXT due_date
        TEXT created_at
        TEXT updated_at
    }
    KNOWLEDGE_DOCUMENTS {
        TEXT doc_id PK "SHA-256(owner_id:path)[:16]"
        TEXT source_path
        TEXT display_source
        TEXT owner_id
        TEXT visibility "private | restricted | public"
        TEXT allowed_users_json
        TEXT content_hash
        INTEGER chunk_count
        TEXT ingested_at
    }
    KNOWLEDGE_CHUNKS {
        INTEGER id PK
        TEXT chunk_id UK
        TEXT doc_id FK
        TEXT section
        TEXT content "Child chunk (synced to FTS5 & ChromaDB)"
        TEXT parent_id "Parent section group key"
        TEXT parent_content "Full parent context for LLM"
    }
    PENDING_APPROVALS {
        TEXT approval_id PK
        TEXT session_id
        TEXT user_id
        TEXT tool_name
        TEXT arguments_json
        TEXT risk_tier
        INTEGER requires_owner
        TEXT status "pending | approved | rejected | expired | cancelled"
        TEXT decision_reason
        TEXT approval_receipt_hash
        TEXT created_at
        TEXT expires_at
    }
    SYSTEM_SETTINGS {
        TEXT key PK "web_policy"
        TEXT value_json "Runtime Owner guardrails"
        TEXT updated_at
    }

    USERS ||--o{ SESSIONS : "owns"
    USERS ||--o| USER_PROFILES : "has"
    USERS ||--o{ MEMORIES : "stores"
    USERS ||--o{ TASKS : "tracks"
    USERS ||--o{ KNOWLEDGE_DOCUMENTS : "owns"
    KNOWLEDGE_DOCUMENTS ||--|{ KNOWLEDGE_CHUNKS : "contains"
    SESSIONS ||--o{ PENDING_APPROVALS : "pauses_with"
```

### 3.2. Cấu trúc một Biên nhận Kiểm toán (`Receipt`) trong `data/audit_receipts.jsonl`

```json
{
  "type": "agent.tool_call.v1",
  "user_id": "alice",
  "impersonated_by": "owner",
  "session_id": "sess_9f31c0a4b211",
  "tool_name": "write_personal_note",
  "risk_tier": "medium",
  "outcome": "executed",
  "args_hash": "sha256:4a8d9e3b...",
  "result_hash": "sha256:c1702f91...",
  "parent_approval_ref": null,
  "timestamp": "2026-12-10T02:20:00Z",
  "sequence": 7,
  "previous_receipt_hash": "sha256:81e04b7c...",
  "signature": {
    "alg": "EdDSA",
    "sig": "pQ7v...",
    "public_key": "3mK9..."
  }
}
```
*(Bất kỳ chỉnh sửa nào dù chỉ 1 byte trên bất kỳ dòng nào trong tệp `.jsonl` đều làm lệch chữ ký `Ed25519` tại dòng đó hoặc làm đứt liên kết `previous_receipt_hash` ở dòng kế tiếp, bị `GET /api/v1/audit/verify` phát hiện tức thì).*

---

## 4. Chiến Lược Kiểm Thử Kép (Dual-Layer Verification)

Để đảm bảo hệ thống vừa kiểm thử tự động siêu tốc trong môi trường CI/Sandbox bị cô lập mạng, vừa đo lường trung thực năng lực suy luận của Local LLM thật trên phần cứng mục tiêu, dự án áp dụng kiến trúc kiểm thử 2 lớp:

1. **Lớp 1 — 75 Bài Kiểm thử Đơn vị & Hợp đồng Toàn Ngăn xếp In-Process (`pytest`)**:
   - Sử dụng khả năng tiêm phụ thuộc của `create_app(settings=..., chat_client=..., chroma_client=..., embed_fn=..., web_transport=..., dns_resolver=...)` kết hợp `OpenAIChatCompletionClient(async_client=AsyncOpenAI(..., httpx.MockTransport))` và `chromadb.PersistentClient(path=tmp_path)`.
   - Kiểm chứng tất định toàn bộ luồng FastAPI → Auth/Impersonation → MAF Middleware/Workflow → 4-Slot Parent-Child RAG (kể cả chế độ GPU `cross_encoder` + `llm_multi_query` và di trú DB cũ) → Taint Lock / Anti-SSRF / Secret Guard → SQLite WAL/FTS5 → ChromaDB → Ed25519 Receipts → Owner Console mà không cần mở socket mạng ra ngoài.
2. **Lớp 2 — Cổng Nghiệm thu 13 Kịch bản Thực chiến (`tests/eval_suite.py`)**:
   - Chạy trực tiếp trên `httpx.ASGITransport` nối vào máy chủ **Ollama thật** (`ai-agent-llm` + `bge-m3`) với thư mục dữ liệu tạm tự dọn sạch.
   - Đánh giá toàn diện 13 năng lực từ chào hỏi, lưu phiên SQLite, nhớ & gọi lại ký ức xuyên phiên, chuỗi hóa 3 công cụ, tự đồng bộ **Sandbox Note** vào RAG, truy vấn Hybrid Việt–Anh, cách ly **Access Policy** mức `private` & `restricted` trước prompt injection, chặn Path Traversal kèm biên nhận `denied`, phê duyệt xóa tệp HITL + hậu kiểm chuỗi `Ed25519`, đồ thị lập kế hoạch 4 bước, đến ưu tiên quy ước tài liệu trái ngược kiến thức phổ thông kèm đối chiếu `10/2023` (đạt **13/13 — 100%**).

---

## 5. Tổng Kết Đánh Đổi Kiến Trúc & Lộ Trình Nâng Cấp Tiếp Theo

### 5.1. Bảng Đánh Đổi Kiến Trúc Đã Chọn (*Trade-offs*)

| Quyết định đã chọn | Lợi ích đạt được | Giới hạn chấp nhận & Khi nào cần nâng cấp |
|---|---|---|
| **SQLite WAL + ChromaDB nhúng cục bộ** thay vì PostgreSQL + pgvector / Qdrant rời | Cài đặt 0 dịch vụ nền ngoài Ollama, sao lưu toàn bộ hệ thống chỉ bằng thư mục `data/`, độ trễ truy vấn < 5 ms. | Phù hợp cho cá nhân và nhóm nhỏ (< 20 **User** đồng thời trên một máy chủ). Nếu mở rộng lên hàng trăm người dùng ghi song song qua mạng, nâng cấp tầng DB sang PostgreSQL + `pgvector`. |
| **Lọc `doc_id` từ SQLite trước khi gọi ChromaDB + FTS5** | Một nguồn chân lý phân quyền duy nhất cho cả nhánh Vector lẫn Từ khóa; không lệ thuộc giới hạn cú pháp `where` của ChromaDB. | Với kho dưới ~50.000 tài liệu, truy vấn tập `doc_id` trong RAM mất chưa tới 2 ms. Khi kho vượt hàng trăm nghìn tài liệu, chuyển sang chỉ mục phân quyền phân trang hoặc bảng nối trực tiếp trên Postgres. |
| **Đường ống RAG 4 khớp cắm-rút (`Parent-Child` + `Heuristic` CPU / `Cross-Encoder` GPU)** ([ADR 0005](adr/0005-modular-four-slot-rag-pipeline.md)) | Bảo toàn tiêu đề phân cấp và cột bảng biểu ngay trên CPU với `0 ms` gọi thêm model; chuyển sang `BAAI/bge-reranker-v2-m3` + `llm_multi_query` trên GPU chỉ bằng biến `.env` và 1 nút bấm **Re-index**. | Đoạn cha lưu thêm trong SQLite làm tệp `.db` tăng nhẹ vài KB/trang văn bản; với PDF scan dạng ảnh hoặc bảng Excel nhiều sheet phức tạp, cần bổ sung bộ bóc tách OCR/Excel ở Khớp 1 (xem Mục 5.2). |
| **Tách bạch cấu hình vận hành động (`system_settings` / `users` trên `/ui/`) và hạ tầng (`.env`)** | Tránh trùng lặp hai nơi cấu hình xung đột nhau và không cần tiến trình web tự ghi đè tệp `.env` trên đĩa; lựa chọn Model Chat, Users/Tokens và Chính sách Web trên `/ui/` được lưu bền vững trong SQLite qua các lần khởi động lại. | Tệp `.env` chỉ giữ 26 biến hạ tầng & giới hạn phần cứng khởi động (`BACKEND_HOST`, `BACKEND_PORT`, `DATA_DIR`, `LOCAL_LLM_BASE_URL`, `RAG_*`, `MAX_*`...). |
| **Tách biệt mô hình qua chuẩn `/v1` & `Modelfile.ai-agent`** | Khi chuyển sang máy có GPU rời (`qwen2.5:7b` / `14b` / `32b`) hoặc nạp bản QLoRA Fine-Tune `.gguf`, không phải sửa bất kỳ dòng code Python nào trong `app/` (xem [GPU_UPGRADE_AND_MODEL_GUIDE.md](GPU_UPGRADE_AND_MODEL_GUIDE.md)). | Lưu giữ khối `TEMPLATE` gọi công cụ chuẩn của `qwen2.5` trong `Modelfile` khi nhập tệp `.gguf` tùy chỉnh vào Ollama. |

### 5.2. Lộ Trình Các Hạng Mục Có Thể Nâng Cấp Thêm Về Sau (*Future Upgrade Roadmap*)

Toàn bộ các nâng cấp dưới đây đều được thiết kế để **cắm thẳng vào các khớp nối (seams) có sẵn** mà không phải đập đi xây lại API, giao diện hay tầng bảo mật:

1. **Nâng cấp Khớp 2 & Khớp 4 của RAG ngay khi lắp GPU (`Cross-Encoder Reranker` + `Multi-Query`)** — *Độ ưu tiên cao nhất khi có GPU*:
   - **Điểm cắm sẵn có**: `app/rag/pipeline.py` (`rerank_candidates`, `plan_search_queries`) + biến `.env` `RAG_RERANKER_MODE="cross_encoder"`, `RAG_RERANKER_URL`, `RAG_QUERY_PLANNER="llm_multi_query"`, `RAG_PARENT_MAX_CHARS=2800`.
   - **Giá trị**: Tăng độ chính xác chọn đoạn lên mức tối đa khi kho tài liệu vượt hàng nghìn trang và xử lý mượt câu hỏi so sánh gộp nhiều chủ đề.
2. **Nâng cấp Khớp 1 của RAG cho Tài liệu Văn phòng Phức tạp (`PDF Scan OCR`, `DOCX`, `XLSX` nhiều Sheet)**:
   - **Điểm cắm sẵn có**: Hàm `_extract_file_chunks` trong [../app/rag/ingestor.py](../app/rag/ingestor.py) (đầu ra chuẩn `list[RawChunk(section, content, parent_id, parent_content)]`).
   - **Hướng mở rộng**: Tích hợp `openpyxl` / `python-docx` cho tệp Word & Excel nhiều sheet (tự chuyển từng vùng bảng thành bảng Markdown có lặp dòng header y hệt `.csv` hiện tại), và tích hợp `Docling` / `Marker` hoặc mô hình thị giác `Qwen2.5-VL` trên GPU để đọc PDF bản scan dấu đỏ, hóa đơn và sơ đồ kỹ thuật.
3. **Contextual Retrieval lúc Nạp Tài liệu (*Anthropic Contextual Chunk Headers* trên GPU)**:
   - **Điểm cắm sẵn có**: Khớp 1 trong `KnowledgeIngestor.ingest_file` trước khi gọi `self._embed_fn(...)`.
   - **Hướng mở rộng**: Khi có GPU tốc độ cao (`vLLM`), tùy chọn cho model đọc lướt toàn tài liệu lúc upload để sinh thêm 1–2 câu tóm tắt ngữ cảnh tổng thể gắn vào đầu mỗi mảnh con (giải quyết triệt để các đại từ mơ hồ như *"Công ty"*, *"Quy định trên"*, *"Quý này"* nằm rải rác ở giữa hợp đồng dài).
4. **Tìm kiếm Web Nội bộ Tự chủ Riêng tư (`Self-Hosted SearXNG`)**:
   - **Điểm cắm sẵn có**: Biến `SEARXNG_BASE_URL` đã được hỗ trợ sẵn trong [../app/tools/web_learning.py](../app/tools/web_learning.py) và `.env.example`.
   - **Hướng mở rộng**: Dựng 1 container `SearXNG` nội bộ để tổng hợp kết quả từ Google/Bing/Wikipedia qua JSON API tốc độ cao, không bị giới hạn tần suất (rate-limit/403) như khi cạo HTML công cộng.
5. **Semantic Answer Cache & Bộ Đánh giá Chất lượng RAG Định lượng (`RAGAS` / Golden Dataset)**:
   - **Điểm cắm sẵn có**: `lookup_cached_grounded_answer` trong [../app/rag/retriever.py](../app/rag/retriever.py) và bộ khung [../tests/eval_suite.py](../tests/eval_suite.py).
   - **Hướng mở rộng**: Mở rộng cache sang so khớp tương đồng vector câu hỏi (vẫn khóa chặt theo `(user_id, kb_fingerprint)`) và bổ sung tập ~50–100 câu hỏi chuẩn nghiệp vụ thực tế của bạn để chấm điểm tự động *Context Recall* & *Faithfulness* mỗi khi đổi cấu hình chunk hoặc nâng model mới.
6. **Mở rộng Quy mô Đa Người dùng Lớn (`PostgreSQL + pgvector` / `Qdrant`, `SSO / OIDC` & `RBAC Group Policy`)**:
   - **Điểm cắm sẵn có**: [../app/security/access_policy.py](../app/security/access_policy.py) (`Principal`, `can_read_document`) và `app/memory/db.py`.
   - **Hướng mở rộng**: Khi mở cho cả phòng ban/công ty (> 30–50 người dùng đồng thời), thêm thuộc tính `groups: tuple[str, ...]` vào `Principal` (phân quyền theo phòng ban `group:hr`, `group:engineering` bên cạnh `allowed_users`) và chuyển backend lưu trữ từ SQLite/Chroma sang PostgreSQL + `pgvector`.
7. **(Tùy chọn chuyên biệt trên GPU `14B–32B`) `LightRAG` / `GraphRAG` cho Bài toán Truy vết Mạng lưới Quan hệ**:
   - Chỉ bổ sung như một nhánh truy xuất phụ bên cạnh FTS5 + Vector ở Khớp 3 khi kho tri thức phát sinh bài toán điều tra bắc cầu qua nhiều thực thể rời rạc (*Nhân sự ↔ Dự án ↔ Hợp đồng ↔ Nhà cung cấp*).
