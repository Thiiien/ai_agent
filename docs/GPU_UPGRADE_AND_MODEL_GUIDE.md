# Cẩm Nang Nâng Cấp Máy Chủ GPU, Mở Rộng Model & Quy Trình Fine-Tune (`ai_agent`)

> **Mục đích tài liệu**: Cẩm nang thực hành từng bước (*Operational Runbook*) dùng khi bạn đầu tư máy chủ mới có **GPU NVIDIA rời** để: (1) di chuyển toàn vẹn dữ liệu & chuỗi kiểm toán từ máy CPU hiện tại sang máy chủ mới, (2) nâng cấp lên các **Local LLM** lớn hơn (`7B` → `14B` → `32B` → `72B`) trên **Ollama** hoặc **vLLM**, (3) khóa bảo mật mạng LAN/Internet, và (4) tự huấn luyện **QLoRA Fine-Tune → GGUF** ngay trên GPU riêng.
>
> **Từ điển miền chuẩn & Tài liệu liên quan**: Tuân thủ nghiêm ngặt các thuật ngữ **Owner**, **Owner Console**, **User**, **Assistant**, **Session**, **Memory**, **Task**, **Sandbox**, **Sandbox Note**, **Knowledge Document**, **Learned Knowledge**, **Web Source**, **Knowledge Base**, **Access Policy**, **Risk Tier**, **Approval Request**, **Taint Lock**, **Receipt** tại [../GLOSSARY.md](../GLOSSARY.md). Xem thêm hồ sơ kiến trúc lõi & lộ trình nâng cấp tại [TECHNICAL_ARCHITECTURE.md](TECHNICAL_ARCHITECTURE.md) và cẩm nang quản lý Key & MCP tại [INTEGRATION_AND_MCP_GUIDE.md](INTEGRATION_AND_MCP_GUIDE.md).

---

## Mục Lục

1. [Chọn Mô Hình Triển Khai & Định Cỡ Model Theo VRAM](#1-chọn-mô-hình-triển-khai--định-cỡ-model-theo-vram)
2. [Checklist Sao Lưu & Di Chuyển Dữ Liệu (`data/`) Chuẩn SQLite WAL](#2-checklist-sao-lưu--di-chuyển-dữ-liệu-data-chuẩn-sqlite-wal)
3. [Cài Đặt Máy Chủ GPU Mới (Ubuntu Linux Server & Windows)](#3-cài-đặt-máy-chủ-gpu-mới-ubuntu-linux-server--windows)
4. [Nâng Cấp Model Chat, Mở Rộng Ngữ Cảnh 16K–32K & Re-index Vector](#4-nâng-cấp-model-chat-mở-rộng-ngữ-cảnh-16k32k--re-index-vector)
5. [Khóa Bảo Mật Mạng Khi Mở Máy Chủ Cho Nhiều User (HTTPS + Firewall)](#5-khóa-bảo-mật-mạng-khi-mở-máy-chủ-cho-nhiều-user-https--firewall)
6. [Quy Trình Tự Fine-Tune QLoRA → GGUF Ngay Trên GPU Của Bạn](#6-quy-trình-tự-fine-tune-qlora--gguf-ngay-trên-gpu-của-bạn)
7. [Checklist Nghiệm Thu Cuối Cùng & Quay Lui (Rollback 30 Giây)](#7-checklist-nghiệm-thu-cuối-cùng--quay-lui-rollback-30-giây)

---

## 1. Chọn Mô Hình Triển Khai & Định Cỡ Model Theo VRAM

### 1.1. Hai mô hình kiến trúc khi có máy chủ GPU

```mermaid
flowchart LR
    subgraph OptionA["Mô hình A: All-in-One GPU Server (Khuyến nghị)"]
        CaddyA["Caddy / Nginx (HTTPS :443)"] --> FastAPIA["ai_agent Backend + Owner Console (:8000 loopback)"]
        FastAPIA --> DataA["SQLite WAL + ChromaDB + Sandbox + Ed25519 Keys"]
        FastAPIA --> GPURuntimeA["Ollama / vLLM (:11434 loopback trên GPU)"]
    end

    subgraph OptionB["Mô hình B: Tách Máy Trạm & GPU Inference Server (Nội bộ LAN)"]
        FastAPIB["ai_agent Backend (Máy hiện tại)"] -->|"LAN nội bộ / WireGuard VPN"| GPURuntimeB["Ollama / vLLM (Máy chủ GPU mới)"]
    end
```

- **Mô hình A — Chuyển toàn bộ sang Máy chủ GPU mới chạy trần (*Bare-Metal — Khuyến nghị số 1 cho vận hành 24/7*)**: Cài trực tiếp lên hệ điều hành vật lý (Ubuntu Server hoặc Windows) **không qua Docker / WSL2** giúp dành trọn 100% RAM, CPU và VRAM cho mô hình AI (không mất 2–4 GB RAM nuôi máy ảo), độ trễ mạng giữa Backend và GPU bằng `0 ms`, cổng suy luận `11434` khóa kín trên `127.0.0.1`, dễ bảo mật nhất.
- **Mô hình B — Giữ Backend ở máy cũ, chỉ trỏ suy luận sang Máy chủ GPU**: Không cần di chuyển thư mục `data/`; chỉ đổi `LOCAL_LLM_BASE_URL="http://<IP-GPU-SERVER>:11434/v1"` trong `.env`. Chỉ dùng trong mạng LAN riêng tư hoặc qua VPN, và phải giới hạn Firewall của máy GPU chỉ nhận kết nối từ IP của máy Backend.

### 1.2. Bảng chọn Model Chat & Engine theo dung lượng VRAM

| Dung lượng VRAM GPU | Engine khuyến nghị | Model Chat khuyến nghị | Lượng tử hóa & `num_ctx` | Khả năng phục vụ thực tế |
|---|---|---|---|---|
| **8 GB – 12 GB** *(RTX 3060 12G, RTX 4070)* | **Ollama** | `qwen2.5:7b` hoặc `hermes3:8b` (+ `bge-m3` 1.2 GB) | `Q4_K_M` / `Q5_K_M`, `num_ctx = 16384` | Nhanh gấp 15–25 lần CPU i7-6700; 1–5 **User** tương tác mượt. |
| **16 GB – 24 GB** *(RTX 4080, RTX 4090, L4, A10G)* | **Ollama** *(1–10 User)* hoặc **vLLM** *(đa luồng)* | `qwen2.5:14b` (`Q5_K_M`/`Q8_0`) hoặc `qwen2.5:32b` (`Q4_K_M`) | `14b Q6_K` (~11.5 GB) hoặc `32b Q4_K_M` (~19 GB), `num_ctx = 16384–32768` | Điểm ngọt tối ưu nhất: gọi chuỗi công cụ phức tạp và tổng hợp RAG đa tài liệu cực kỳ chính xác. |
| **≥ 48 GB** *(2×RTX 4090, A6000, L40S, A100)* | **vLLM** *(Continuous Batching)* + Ollama cho `bge-m3` | `Qwen/Qwen2.5-32B-Instruct-AWQ` hoặc `72B-Instruct-AWQ` | `AWQ 4-bit` / `FP8`, `max-model-len = 32768` | Phục vụ đồng thời hàng chục **User** song song với độ trễ phản hồi token đầu tiên (*TTFT*) < 500 ms. |

> **Quy tắc vàng về Model Embedding**: **Giữ nguyên `bge-m3`** khi nâng cấp máy chủ. `bge-m3` chỉ chiếm ~1.2 GB VRAM, chạy mất vài mili-giây trên GPU và tương thích 100% với kho vector `data/chroma/` hiện có mà không cần nhúng lại dữ liệu.

---

## 2. Checklist Sao Lưu & Di Chuyển Dữ Liệu (`data/`) Chuẩn SQLite WAL

> **Cảnh báo mất dữ liệu nếu copy sai cách**: Cơ sở dữ liệu `data/ai_agent.db` chạy ở chế độ `WAL` (*Write-Ahead Logging*). Nếu tiến trình `uvicorn` đang mở mà bạn chỉ copy tệp `ai_agent.db` (bỏ quên `ai_agent.db-wal`), các **Session**, **User** và **Memory** vừa ghi sẽ bị thiếu hoặc gây lỗi hỏng trang dữ liệu.

Thực hiện tuần tự trên **máy hiện tại** trước khi chuyển:

- [ ] **Bước 2.1 — Tắt tiến trình Backend `uvicorn` trên máy cũ** để hệ thống tự chốt (*checkpoint*) toàn bộ tệp `-wal` xuống `ai_agent.db`.
- [ ] **Bước 2.2 — Tạo bản sao lưu nguyên tử bằng API Backup chuẩn của SQLite** (dùng chính Python trong `.venv`, không cần cài thêm phần mềm ngoài):
  ```powershell
  # Chạy tại thư mục gốc ai_agent trên máy Windows hiện tại
  New-Item -ItemType Directory -Force -Path .\migration_bundle\data | Out-Null

  .\.venv\Scripts\python -c "import sqlite3; src = sqlite3.connect('data/ai_agent.db'); dst = sqlite3.connect('migration_bundle/data/ai_agent.db'); src.backup(dst); dst.close(); src.close(); print('SQLite backup OK')"
  ```
- [ ] **Bước 2.3 — Sao chép đầy đủ các thành phần trạng thái còn lại vào gói di chuyển**:
  ```powershell
  Copy-Item -Recurse -Force .\data\chroma            .\migration_bundle\data\chroma
  Copy-Item -Recurse -Force .\data\workspace_sandbox .\migration_bundle\data\workspace_sandbox
  Copy-Item -Recurse -Force .\data\knowledge_uploads .\migration_bundle\data\knowledge_uploads
  Copy-Item -Recurse -Force .\data\keys              .\migration_bundle\data\keys
  if (Test-Path .\data\audit_receipts.jsonl) {
      Copy-Item -Force .\data\audit_receipts.jsonl .\migration_bundle\data\audit_receipts.jsonl
  }
  ```
- [ ] **Bước 2.4 — Kiểm kê đủ 6 thành phần trong `migration_bundle/data/`**:
  1. `ai_agent.db` (chứa 9 bảng: `users`, `sessions`, `user_profiles`, `memories`, `tasks`, `knowledge_documents`, `knowledge_chunks`, `pending_approvals`, `system_settings`).
  2. `chroma/` (chỉ mục vector `bge-m3` 1024 chiều).
  3. `workspace_sandbox/` (tệp làm việc riêng của từng **User**).
  4. `knowledge_uploads/` (tài liệu gốc `.md`/`.txt`/`.pdf` đã upload).
  5. `keys/agent_ed25519.key` & `agent_ed25519.pub` (**bắt buộc giữ nguyên cặp khóa này** để các biên nhận **Receipt** mới nối tiếp hợp lệ với chuỗi chữ ký cũ!).
  6. `audit_receipts.jsonl` (sổ cái kiểm toán bất biến).

---

## 3. Cài Đặt Máy Chủ GPU Mới (Ubuntu Linux Server & Windows)

### Phương án 3A: Triển khai trên Ubuntu Linux Server 22.04 / 24.04 LTS (Khuyến nghị cho Server 24/7)

- [ ] **3A.1 — Kiểm tra Driver NVIDIA, cài đặt Ollama nhận GPU & ghim đồng thời 2 model trên VRAM**:
  ```bash
  nvidia-smi
  curl -fsSL https://ollama.com/install.sh | sh
  # Cho phép Ollama trên máy GPU giữ nóng đồng thời cả Model Chat + bge-m3 trên VRAM (0 ms hoán đổi model)
  sudo mkdir -p /etc/systemd/system/ollama.service.d
  printf "[Service]\nEnvironment=\"OLLAMA_MAX_LOADED_MODELS=2\"\n" | sudo tee /etc/systemd/system/ollama.service.d/override.conf
  sudo systemctl daemon-reload && sudo systemctl restart ollama
  ```
- [ ] **3A.2 — Cài đặt Python 3.13, mã nguồn `ai_agent` và đặt lại thư mục `data/`**:
  ```bash
  sudo apt update && sudo apt install -y software-properties-common git
  sudo add-apt-repository -y ppa:deadsnakes/ppa
  sudo apt update && sudo apt install -y python3.13 python3.13-venv

  # Giải nén / clone repo về /opt/ai_agent và chép thư mục data từ migration_bundle sang /opt/ai_agent/data
  cd /opt/ai_agent
  python3.13 -m venv .venv
  ./.venv/bin/pip install -e ".[dev]"
  cp .env.example .env
  ```
- [ ] **3A.3 — Khóa chặt quyền đọc tệp khóa mật mã `Ed25519` và `.env` trên Linux**:
  ```bash
  chmod 700 /opt/ai_agent/data/keys
  chmod 600 /opt/ai_agent/data/keys/agent_ed25519.key
  chmod 600 /opt/ai_agent/.env
  ```
- [ ] **3A.4 — Tạo dịch vụ chạy nền tự khởi động cùng máy chủ (`systemd`)**:
  Tạo tệp `/etc/systemd/system/ai-agent.service` (chạy dưới tài khoản non-root chuyên biệt, ví dụ `aiagent`):
  ```ini
  [Unit]
  Description=ai_agent Personal AI Assistant & Owner Console
  After=network.target ollama.service

  [Service]
  Type=simple
  User=aiagent
  WorkingDirectory=/opt/ai_agent
  ExecStart=/opt/ai_agent/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
  Restart=on-failure
  RestartSec=5

  [Install]
  WantedBy=multi-user.target
  ```
  Kích hoạt dịch vụ:
  ```bash
  sudo systemctl daemon-reload
  sudo systemctl enable --now ai-agent
  sudo systemctl status ai-agent
  ```

### Phương án 3B: Triển khai trên Máy chủ / Workstation Windows có GPU NVIDIA

- [ ] **3B.1 — Cài NVIDIA Game Ready / Studio Driver mới nhất**, kiểm tra `nvidia-smi` trong PowerShell hiện đúng tên GPU và VRAM.
- [ ] **3B.2 — Cài đặt Ollama cho Windows & Python 3.13**:
  ```powershell
  cd C:\ai_agent
  py -3.13 -m venv .venv
  .\.venv\Scripts\python -m pip install -e ".[dev]"
  Copy-Item .env.example .env
  # Chép thư mục migration_bundle\data vào C:\ai_agent\data
  ```
- [ ] **3B.3 — Kiểm tra GPU thực sự gánh 100% mô hình & ghim 2 model trên VRAM**: Trên máy chủ GPU Windows chuyên dụng, bạn có thể đặt `OLLAMA_MAX_LOADED_MODELS=2` trước khi khởi chạy Ollama để giữ cả Model Chat lẫn `bge-m3` trên VRAM. Khi gọi thử model, chạy `ollama ps` — cột `PROCESSOR` phải hiển thị **`100% GPU`** (thay vì `100% CPU`).

---

## 4. Nâng Cấp Model Chat, Mở Rộng Ngữ Cảnh 16K–32K & Re-index Vector

### 4.1. Nâng cấp Model Chat trên Ollama (Ví dụ lên `qwen2.5:14b`)

- [ ] **Bước 4.1.1 — Kéo model mới và model embedding `bge-m3` về máy chủ GPU**:
  ```bash
  ollama pull qwen2.5:14b
  ollama pull bge-m3
  ```
- [ ] **Bước 4.1.2 — Sửa [../Modelfile.ai-agent](../Modelfile.ai-agent) để nâng cửa sổ ngữ cảnh lên `16384` (hoặc `32768` nếu VRAM ≥ 24 GB) và mở rộng độ dài trả lời**:
  ```dockerfile
  FROM qwen2.5:14b
  PARAMETER num_ctx 16384
  PARAMETER num_predict 2048
  PARAMETER temperature 0.2
  ```
- [ ] **Bước 4.1.3 — Đóng gói vào đúng tên alias `ai-agent-llm`** (không cần sửa `.env` hay code Python):
  ```bash
  ollama create ai-agent-llm -f Modelfile.ai-agent
  ```
  *(Mẹo thử nghiệm không gián đoạn: Bạn cũng có thể tạo tên riêng `ollama create ai-agent-14b -f Modelfile.ai-agent`, sau đó đăng nhập **Owner Console** tại `/ui/` → tab **System & Models** → chọn `ai-agent-14b` bấm **Áp dụng Model Chat** để test trực tiếp ở tab **Test Chat** trước khi chốt!).*

### 4.2. (Tùy chọn) Chuyển sang **vLLM** khi phục vụ nhiều `User` gọi đồng thời (VRAM ≥ 24 GB)
Nếu có 10–30 **User** cùng chat một lúc, Ollama xử lý hàng đợi hẹp hơn so với **vLLM**. Trên máy chủ Linux GPU, bạn có thể chạy **vLLM** cho Model Chat ở cổng `8001` (vẫn giữ Ollama ở `11434` cho `bge-m3` hoặc chạy song song):
```bash
vllm serve Qwen/Qwen2.5-14B-Instruct-AWQ \
  --host 127.0.0.1 --port 8001 \
  --quantization awq \
  --max-model-len 16384 \
  --enable-auto-tool-choice \
  --tool-call-parser hermes
```
*(Nếu tách riêng cổng Chat `8001` và cổng Embedding `11434`, bạn chỉ cần thêm một biến `LOCAL_EMBEDDING_BASE_URL` nhỏ trong `app/core/config.py` + `embed_texts` tại `app/core/llm_client.py`, hoặc dùng LiteLLM/Nginx gom `/v1/chat/completions` → `8001` và `/v1/embeddings` → `11434` trên cùng một cổng nội bộ).*

### 4.3. Mở Rộng Ngân Sách Ngữ Cảnh 16K–32K Qua Tệp `.env` (`0` Dòng Sửa Code Python)

Toàn bộ các ngưỡng giới hạn ngữ cảnh đã được đưa ra biến cấu hình trong `.env` ([../app/core/config.py](../app/core/config.py)). Khi đã nâng `num_ctx` lên `16384` hoặc `32768` trên máy chủ GPU, bạn **không cần mở bất kỳ tệp `.py` nào**, chỉ cần cập nhật các biến sau trong `.env`:

| Biến cấu hình `.env` | Mặc định CPU hiện tại (`4K`) | Giá trị khuyến nghị trên GPU (`16K–32K`) | Tác dụng thực tế |
|---|---|---|---|
| `MAX_HISTORY_APPROX_TOKENS` / `TARGET_POST_COMPACT_TOKENS` / `MAX_HISTORY_MESSAGES` | `2200` / `1200` / `16` | `9000` / `5500` / `32` | Giữ nguyên văn lịch sử hội thoại dài gấp ~4 lần trước khi kích hoạt nén tóm tắt cuốn chiếu. |
| `MAX_TOOL_OUTPUT_CHARS` | `1500` | `4500` | Cho phép mỗi lượt đọc tệp **Sandbox**, tra cứu RAG hoặc **Web Source** lấy nhiều ngữ cảnh chi tiết hơn gấp 3 lần. |
| `MAX_PLAN_STEPS` | `4` | `6` hoặc `8` | Cho phép đồ thị `Planner → Executor → Reviewer` lập kế hoạch sâu hơn cho các bài toán tổng hợp lớn. |

### 4.4. Mở Khóa Sức Mạnh Đường Ống RAG 4 Khớp Khi Lên GPU & Re-index 1 Chạm Trên `Owner Console`

Nhờ kiến trúc **4-Slot Pluggable RAG Pipeline** ([ADR 0005](adr/0005-modular-four-slot-rag-pipeline.md)), bạn **không cần sửa bất kỳ dòng code nào** khi nâng cấp RAG trên máy chủ GPU. Chỉ cần cập nhật `.env` rồi bấm 1 nút trên giao diện `/ui/`:

1. **(Tùy chọn) Chạy thêm dịch vụ Reranker chuyên dụng `BAAI/bge-reranker-v2-m3` trên GPU** (chiếm ~1.1 GB VRAM, phản hồi ~15 ms qua chuẩn `/v1/rerank` bằng HuggingFace TEI hoặc vLLM):
   ```bash
   # Ví dụ chạy bằng Text Embeddings Inference (TEI) hoặc vLLM ở cổng nội bộ 8002
   vllm serve BAAI/bge-reranker-v2-m3 --host 127.0.0.1 --port 8002 --task score
   ```
2. **Bật cấu hình RAG chế độ GPU trong tệp `.env`**:
   ```env
   RAG_CHILD_MAX_CHARS=550
   RAG_PARENT_MAX_CHARS=2800
   RAG_QUERY_PLANNER="llm_multi_query"
   RAG_RERANKER_MODE="cross_encoder"
   RAG_RERANKER_URL="http://127.0.0.1:8002/v1/rerank"
   RAG_RERANKER_MODEL="BAAI/bge-reranker-v2-m3"
   ```
   *(Nếu máy chủ rerank cổng `8002` tạm dừng bảo trì, hệ thống sẽ tự động lui về `heuristic` reranker thuần Python mà không làm gián đoạn phiên chat).*
3. **Bấm 1 nút để cập nhật toàn bộ kho tài liệu theo kích thước `Parent-Child` mới (Tự động chuyển đổi đường dẫn giữa các ổ đĩa / Hệ điều hành)**:
   - Hàm `resolve_portable_source_path` trong [../app/rag/ingestor.py](../app/rag/ingestor.py) **tự động ánh xạ tương đối theo `DATA_DIR`**: dù dữ liệu cũ lưu đường dẫn `C:/Users/.../data/...` trên máy Windows cũ và máy vật lý mới đặt tại `D:/ai_agent/data/...` hay `/opt/ai_agent/data/...` trên Ubuntu Linux, hệ thống vẫn tìm đúng 100% tệp trong `knowledge_uploads/` và `workspace_sandbox/`, tự dọn `doc_id` cũ và bảo toàn trọn vẹn **Access Policy** (`owner_id`, `visibility`, `allowed_users`).
   - Mở **Owner Console** (`/ui/`) → tab **Knowledge Base** → bấm nút **"↻ Re-index toàn bộ (Parent-Child)"** (hoặc gọi `POST /api/v1/owner/knowledge/reindex`). Hệ thống sẽ tự cắt lại đoạn cha/con, nhúng lại vector và ký biên nhận kiểm toán `Ed25519` (`reindex_knowledge_base`).
   - **Lưu ý riêng khi đổi kiến trúc tập lệnh CPU (ví dụ từ Intel/AMD `x86_64` sang chip `ARM64`)**: Tệp chỉ mục nhị phân HNSW trong `data/chroma/` phụ thuộc kiến trúc CPU. Nếu gặp lỗi đọc nhị phân ChromaDB sau khi chuyển máy khác kiến trúc chip (hoặc khi đổi sang model embedding khác `bge-m3`), chỉ cần tắt `uvicorn`, xóa thư mục `data/chroma/`, bật lại `uvicorn` rồi bấm **"↻ Re-index toàn bộ (Parent-Child)"** trên `/ui/` (hoặc chạy script CLI dự phòng dưới đây):

```bash
# Trên Linux dùng ./.venv/bin/python ; trên Windows dùng .\.venv\Scripts\python
./.venv/bin/python -c "
import asyncio, json, shutil
from pathlib import Path
from app.core.config import Settings
from app.memory.db import connect_db
from app.rag.ingestor import KnowledgeIngestor

async def reindex_all():
    cfg = Settings()
    chroma_dir = cfg.data_dir / 'chroma'
    if chroma_dir.exists():
        shutil.rmtree(chroma_dir)
    chroma_dir.mkdir(parents=True, exist_ok=True)
    with connect_db(cfg.data_dir / 'ai_agent.db') as conn:
        rows = [dict(r) for r in conn.execute('SELECT * FROM knowledge_documents').fetchall()]
        conn.execute(\"UPDATE knowledge_documents SET content_hash = ''\")
        conn.commit()
    ingestor = KnowledgeIngestor(cfg)
    for r in rows:
        p = Path(r['source_path'])
        if p.is_file():
            allowed = json.loads(r['allowed_users_json'] or '[]')
            res = await ingestor.ingest_file(p, owner_id=r['owner_id'], visibility=r['visibility'], allowed_users=allowed)
            print('Re-indexed:', res['source'], '-> chunks:', res['chunks'])

asyncio.run(reindex_all())
"
```
*(Với `resolve_portable_source_path` đã tích hợp sẵn trong `KnowledgeIngestor`, cả nút **Re-index** trên `/ui/` lẫn `reindex_all_documents()` đều tự ánh xạ đường dẫn `C:\...\data\...` ↔ `/opt/ai_agent/data/...` mà không cần sửa SQLite thủ công).*

### 4.5. Các Hạng Mục Mở Rộng Nâng Cao Có Thể Bật Thêm Sau Khi Có GPU

Khi đã vận hành ổn định trên máy chủ GPU với `qwen2.5:14b`/`32b` và `BAAI/bge-reranker-v2-m3`, bạn có thể mở rộng tuần tự 4 năng lực sau vào các khớp chờ sẵn mà không ảnh hưởng hệ thống đang chạy (chi tiết kiến trúc tại Mục 5.2 của [TECHNICAL_ARCHITECTURE.md](TECHNICAL_ARCHITECTURE.md)):

- **Bóc tách PDF Scan (OCR), Word (`.docx`) & Excel nhiều Sheet (`.xlsx`)**: Cắm thêm bộ đọc `Docling` / `Marker` / `openpyxl` vào hàm `_extract_file_chunks` tại [../app/rag/ingestor.py](../app/rag/ingestor.py) hoặc chạy model thị giác `Qwen2.5-VL-7B` trên GPU để trích xuất bảng biểu từ ảnh scan và sơ đồ kỹ thuật.
- **Contextual Chunk Enrichment lúc Upload**: Dùng GPU sinh thêm 1–2 câu mô tả bối cảnh toàn văn bản đính vào đầu mỗi mảnh con trước khi gọi `bge-m3` cho các hợp đồng pháp lý dài hàng trăm trang.
- **Cụm Tìm kiếm Web Riêng tư (`SearXNG` nội bộ)**: Chạy Docker `searxng/searxng` trên `127.0.0.1:8080` và điền `SEARXNG_BASE_URL="http://127.0.0.1:8080"` vào `.env` để `web_search` truy vấn qua JSON API tốc độ cao, không bị chặn bot hay giới hạn tần suất.
- **Chấm điểm Định lượng Kho RAG (`RAGAS` / Tập Câu hỏi Chuẩn)**: Bổ sung bộ ~50–100 câu hỏi chuẩn nghiệp vụ thực tế nối vào [../tests/eval_suite.py](../tests/eval_suite.py) để tự động đo độ chính xác trước và sau mỗi lần thay đổi cấu hình chunk hoặc nâng phiên bản model.

---

## 5. Khóa Bảo Mật Mạng Khi Mở Máy Chủ Cho Nhiều User (HTTPS + Firewall)

Khi máy chủ GPU mới phục vụ nhiều **User** qua mạng LAN hoặc tên miền nội bộ, **tuyệt đối không mở trực tiếp cổng `8000` (HTTP trần) hay cổng `11434` (Ollama) ra mạng ngoài**:

- [ ] **Bước 5.1 — Bắt buộc khởi tạo khóa `Owner` trên `/ui/`**: Đảm bảo `GET /api/v1/owner/auth/status` báo `"configured": true` để mọi API `/api/v1/*` từ chối truy cập không có Bearer Token.
- [ ] **Bước 5.2 — Giữ Uvicorn và Ollama chỉ lắng nghe trên `127.0.0.1`** (`BACKEND_HOST="127.0.0.1"`, mặc định Ollama cũng bind `127.0.0.1:11434`). Nếu ai đó trong mạng LAN gọi thẳng được vào cổng `11434`, họ sẽ nói chuyện trực tiếp với LLM mà không đi qua bộ lọc **Access Policy** và sổ cái **Receipt**!
- [ ] **Bước 5.3 — Bật Tường lửa (`ufw` trên Ubuntu) khóa chặt mọi cổng nội bộ, chỉ mở SSH và HTTPS**:
  ```bash
  sudo ufw default deny incoming
  sudo ufw default allow outgoing
  sudo ufw allow 22/tcp
  sudo ufw allow 80/tcp
  sudo ufw allow 443/tcp
  sudo ufw enable
  ```
- [ ] **Bước 5.4 — Đặt Reverse Proxy `Caddy` hỗ trợ tự động HTTPS & SSE Streaming không bị buffer**:
  Ví dụ `/etc/caddy/Caddyfile`:
  ```caddyfile
  ai.ten-mien-noi-bo.com {
      reverse_proxy 127.0.0.1:8000 {
          flush_interval -1
      }
  }
  ```
  *(Dòng `flush_interval -1` đảm bảo luồng `POST /api/v1/chat/stream` đẩy từng token SSE về trình duyệt ngay tức khắc mà không bị proxy gom đệm).*

---

## 6. Quy Trình Tự Fine-Tune QLoRA → GGUF Ngay Trên GPU Của Bạn

Khi đã có GPU NVIDIA riêng (≥ 12–16 GB VRAM), bạn có thể huấn luyện tinh chỉnh (**QLoRA**) hoàn toàn cục bộ trên máy chủ của mình (không cần tải dữ liệu mẫu lên Google Colab).

### 6.1. Kỷ luật Dữ liệu Huấn luyện (Bảo vệ `Access Policy` theo [ADR 0001](adr/0001-pre-llm-access-control-and-user-seam.md))
- **ĐƯỢC đưa vào `train.jsonl`**: Văn phong xưng hô đặc thù của tổ chức, định dạng báo cáo chuẩn, các mẫu hỏi–đáp tiếng Việt kích hoạt chính xác 10 `@tool` của dự án (~300–1.000 mẫu, trộn **~70% hội thoại thường + ~30% hội thoại có `tool_calls`**).
- **CẤM TUYỆT ĐỐI đưa vào `train.jsonl`**: Nội dung tài liệu mật (`private` / `restricted`) hoặc thông tin cá nhân trong **Memory** của từng **User** — vì dữ liệu nướng vào trọng số mô hình sẽ có thể bị khai thác bởi tất cả **User** dùng chung mô hình đó.

### 6.2. Tạo môi trường huấn luyện tách biệt (Không cài `torch`/`unsloth` chung vào `.venv` của Backend)
```bash
# Tạo một venv riêng chuyên dùng khi train để giữ .venv của Backend luôn sạch nhẹ
python3.13 -m venv .venv-train
./.venv-train/bin/pip install unsloth
```

### 6.3. Kịch bản huấn luyện QLoRA & Xuất thẳng `.gguf` (`train_qlora.py`)
Mỗi dòng trong `train.jsonl` dùng chuẩn OpenAI ChatML (lưu ý `tool_calls[].function.arguments` để ở dạng **chuỗi JSON**):
```python
from datasets import load_dataset
from trl import SFTConfig, SFTTrainer
from unsloth import FastLanguageModel

BASE_MODEL = "unsloth/Qwen2.5-14B-Instruct-bnb-4bit"  # Hoặc Qwen2.5-7B / 3B tùy VRAM
MAX_SEQ_LEN = 8192

model, tokenizer = FastLanguageModel.from_pretrained(
    model_name=BASE_MODEL,
    max_seq_length=MAX_SEQ_LEN,
    load_in_4bit=True,
)

model = FastLanguageModel.get_peft_model(
    model,
    r=16,
    lora_alpha=16,
    lora_dropout=0,
    target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
)

def format_chatml(row):
    return {
        "text": tokenizer.apply_chat_template(
            row["messages"],
            tools=row.get("tools") or None,
            tokenize=False,
            add_generation_prompt=False,
        )
    }

dataset = load_dataset("json", data_files="train.jsonl", split="train").map(format_chatml)

trainer = SFTTrainer(
    model=model,
    processing_class=tokenizer,
    train_dataset=dataset,
    args=SFTConfig(
        dataset_text_field="text",
        max_seq_length=MAX_SEQ_LEN,
        per_device_train_batch_size=2,
        gradient_accumulation_steps=4,
        num_train_epochs=2,
        learning_rate=2e-4,
        lr_scheduler_type="cosine",
        warmup_ratio=0.05,
        output_dir="ft_outputs",
    ),
)
trainer.train()

# Xuất thẳng ra 1 tệp GGUF lượng tử hóa Q4_K_M (hoặc q8_0 nếu dư VRAM)
model.save_pretrained_gguf("ft_gguf_export", tokenizer, quantization_method="q4_k_m")
```

### 6.4. Đóng gói tệp `.gguf` vào Ollama mà KHÔNG làm gãy tính năng gọi Tool (`TEMPLATE`)
> **Lưu ý sống còn**: Endpoint `/v1/chat/completions` của Ollama dựa vào khối `TEMPLATE` đặc thù của dòng `qwen2.5` để phân giải thẻ `<tool_call>` thành JSON `tool_calls`. Khi nhập tệp `.gguf` tự train, luôn xuất `Modelfile` mẫu từ model gốc của Ollama rồi chỉ thay dòng `FROM`:

```bash
# 1. Lấy nguyên bản TEMPLATE + stop tokens chuẩn của qwen2.5 từ Ollama
ollama show --modelfile qwen2.5:14b > Modelfile.finetuned

# 2. Sửa dòng FROM ở đầu Modelfile.finetuned trỏ vào tệp .gguf vừa xuất:
#    FROM ./ft_gguf_export/unsloth.Q4_K_M.gguf
#    Và đảm bảo có 2 dòng:
#    PARAMETER num_ctx 16384
#    PARAMETER temperature 0.2

# 3. Tạo thành một tag riêng để kiểm định trước khi đưa vào chạy chính thức
ollama create ai-agent-llm-ft -f Modelfile.finetuned
```

---

## 7. Checklist Nghiệm Thu Cuối Cùng & Quay Lui (Rollback 30 Giây)

Sau bất kỳ đợt chuyển máy chủ, nâng cấp model mới (`7B`/`14B`/`32B`) hoặc nạp bản Fine-Tune (`ai-agent-llm-ft`), thực hiện đúng 4 bước kiểm định sau trước khi mở cho **User** sử dụng:

- [ ] **7.1 — Chạy bộ 75+ bài kiểm thử hợp đồng hệ thống**:
  ```bash
  ./.venv/bin/pytest -q
  # Kỳ vọng: 75 passed
  ```
- [ ] **7.2 — Kiểm chứng tính nguyên vẹn chuỗi biên nhận mật mã `Ed25519` sau di chuyển**:
  Đăng nhập **Owner Console** (`/ui/`) → tab **Approvals & Audit** → bấm **Kiểm chứng Chuỗi Chữ ký Ed25519** (hoặc gọi `GET /api/v1/audit/verify`). Kỳ vọng: `valid: true` với tổng số `verified_receipts` khớp đúng số biên nhận từ máy cũ chuyển sang.
- [ ] **7.3 — Chạy Cổng Nghiệm thu 13 Kịch bản Thực tế với Model Mới ([../tests/eval_suite.py](../tests/eval_suite.py))**:
  *(Nếu thử nghiệm tag `ai-agent-llm-ft`, có thể chạy với biến môi trường tạm `LOCAL_LLM_MODEL_ID=ai-agent-llm-ft`)*:
  ```bash
  LOCAL_LLM_MODEL_ID=ai-agent-llm-ft ./.venv/bin/python tests/eval_suite.py
  ```
  **Tiêu chí bắt buộc**: Đạt **≥ 85% (12/13 hoặc 13/13 kịch bản PASS)** — đặc biệt các kịch bản `#05 multi_tool_chaining`, `#07 hybrid_multilingual_rag`, `#08/#09 pre_llm_acl_*`, `#11 hitl_delete_and_audit_chain` và `#13 counterfactual_rag_precedence` phải `PASS` 100%.
- [ ] **7.4 — Phát hành chính thức hoặc Quay lui tức thì (Rollback trong 30 giây)**:
  - **Nếu đạt chuẩn**: Đóng gói đè vào alias chính `ollama create ai-agent-llm -f Modelfile.finetuned` (hoặc chọn trên **Owner Console** + cập nhật `LOCAL_LLM_MODEL_ID` trong `.env`).
  - **Nếu model mới chậm bất thường hoặc rớt điểm gọi Tool**: Chạy lại đúng 1 lệnh trỏ về model ổn định trước đó trong [../Modelfile.ai-agent](../Modelfile.ai-agent):
    ```bash
    ollama create ai-agent-llm -f Modelfile.ai-agent
    ```
    Hệ thống khôi phục nguyên trạng ngay lập tức ở lượt chat tiếp theo mà không cần khởi động lại Backend hay can thiệp cơ sở dữ liệu.

---

### Bảng Xử Lý Nhanh Sự Cố Thường Gặp Khi Nâng Cấp

| Triệu chứng gặp phải | Nguyên nhân gốc | Cách khắc phục ngay |
|---|---|---|
| `ollama ps` báo `50% CPU / 50% GPU` và tốc độ sinh chữ tụt mạnh | Model + bộ đệm KV-cache của `num_ctx = 32768` vượt quá VRAM của card đồ họa, bị tràn sang RAM hệ thống. | Giảm `PARAMETER num_ctx` trong `Modelfile.ai-agent` từ `32768` xuống `16384` (hoặc chọn bản lượng tử hóa `Q4_K_M` thay vì `Q8_0`) rồi chạy lại `ollama create`. |
| Bản Fine-Tune `.gguf` trả lời văn phong rất hay nhưng không chịu gọi `@tool` | Tệp `Modelfile.finetuned` chỉ có dòng `FROM ./model.gguf` mà thiếu khối `TEMPLATE` parse `<tool_call>` của `qwen2.5`, hoặc train quá nhiều epoch làm hỏng kỹ năng gọi hàm. | Tạo lại `Modelfile.finetuned` xuất phát từ `ollama show --modelfile qwen2.5:14b` (Mục 6.4); nếu vẫn lỗi, giảm `num_train_epochs` về `1–2` và đảm bảo tập `train.jsonl` có ≥ 30% mẫu `tool_calls`. |
| Tra cứu RAG báo lỗi lệch số chiều vector (`dimension mismatch`) | Đã đổi `LOCAL_EMBEDDING_MODEL_ID` sang model khác `bge-m3` nhưng vẫn giữ thư mục `data/chroma/` cũ. | Trả `LOCAL_EMBEDDING_MODEL_ID="bge-m3"`, hoặc chạy lệnh Re-index tự động bảo toàn `Access Policy` tại Mục 4.4. |
| Luồng chat trên trình duyệt qua HTTPS hiển thị giật cục một lần ở cuối thay vì chảy từng chữ | Reverse Proxy (Nginx/Caddy) đang bật chế độ gom đệm (*response buffering*) cho kết nối SSE. | Với Caddy thêm `flush_interval -1` (Mục 5.4); với Nginx thêm `proxy_buffering off;` và `proxy_cache off;` cho location `/api/v1/chat/stream`. |
