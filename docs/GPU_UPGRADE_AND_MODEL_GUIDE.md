# Cẩm Nang Nâng Cấp Máy Chủ GPU, Mở Rộng Model & Quy Trình Fine-Tune (`ai_agent`)

> **Mục đích tài liệu**: Cẩm nang thực hành từng bước (*Operational Runbook*) dùng khi bạn đầu tư máy chủ mới có **GPU NVIDIA rời** để: (1) di chuyển toàn vẹn dữ liệu & chuỗi kiểm toán từ máy CPU hiện tại sang máy chủ mới, (2) nâng cấp lên các **Local LLM** lớn hơn (`7B` → `14B` → `32B` → `72B`) trên **Ollama** hoặc **vLLM**, (3) khóa bảo mật mạng LAN/Internet, và (4) tự huấn luyện **QLoRA Fine-Tune → GGUF** ngay trên GPU riêng.
>
> **Từ điển miền chuẩn & Tài liệu liên quan**: Tuân thủ nghiêm ngặt các thuật ngữ **Owner**, **Owner Console**, **User**, **Assistant**, **Session**, **Memory**, **Task**, **Sandbox**, **Sandbox Note**, **Knowledge Document**, **Knowledge Base**, **Access Policy**, **Risk Tier**, **Approval Request**, **Receipt** tại [../GLOSSARY.md](../GLOSSARY.md). Xem thêm hồ sơ kiến trúc lõi tại [TECHNICAL_ARCHITECTURE.md](TECHNICAL_ARCHITECTURE.md) và cẩm nang quản lý Key & MCP tại [INTEGRATION_AND_MCP_GUIDE.md](INTEGRATION_AND_MCP_GUIDE.md).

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

- **Mô hình A — Chuyển toàn bộ sang Máy chủ GPU mới (*Khuyến nghị cho vận hành 24/7*)**: Độ trễ mạng giữa Backend và GPU bằng `0 ms`, cổng suy luận `11434` khóa kín trên `127.0.0.1`, dễ bảo mật nhất.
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
  1. `ai_agent.db` (chứa 8 bảng: `users`, `sessions`, `user_profiles`, `memories`, `tasks`, `knowledge_documents`, `knowledge_chunks`, `pending_approvals`).
  2. `chroma/` (chỉ mục vector `bge-m3` 1024 chiều).
  3. `workspace_sandbox/` (tệp làm việc riêng của từng **User**).
  4. `knowledge_uploads/` (tài liệu gốc `.md`/`.txt`/`.pdf` đã upload).
  5. `keys/agent_ed25519.key` & `agent_ed25519.pub` (**bắt buộc giữ nguyên cặp khóa này** để các biên nhận **Receipt** mới nối tiếp hợp lệ với chuỗi chữ ký cũ!).
  6. `audit_receipts.jsonl` (sổ cái kiểm toán bất biến).

---

## 3. Cài Đặt Máy Chủ GPU Mới (Ubuntu Linux Server & Windows)

### Phương án 3A: Triển khai trên Ubuntu Linux Server 22.04 / 24.04 LTS (Khuyến nghị cho Server 24/7)

- [ ] **3A.1 — Kiểm tra Driver NVIDIA & cài đặt Ollama nhận GPU**:
  ```bash
  nvidia-smi
  curl -fsSL https://ollama.com/install.sh | sh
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
- [ ] **3B.3 — Kiểm tra GPU thực sự gánh 100% mô hình**: Khi gọi thử model, chạy `ollama ps` — cột `PROCESSOR` phải hiển thị **`100% GPU`** (thay vì `100% CPU`).

---

## 4. Nâng Cấp Model Chat, Mở Rộng Ngữ Cảnh 16K–32K & Re-index Vector

### 4.1. Nâng cấp Model Chat trên Ollama (Ví dụ lên `qwen2.5:14b`)

- [ ] **Bước 4.1.1 — Kéo model mới và model embedding `bge-m3` về máy chủ GPU**:
  ```bash
  ollama pull qwen2.5:14b
  ollama pull bge-m3
  ```
- [ ] **Bước 4.1.2 — Sửa [../Modelfile.ai-agent](../Modelfile.ai-agent) để nâng cửa sổ ngữ cảnh lên `16384` (hoặc `32768` nếu VRAM ≥ 24 GB)**:
  ```dockerfile
  FROM qwen2.5:14b
  PARAMETER num_ctx 16384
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

### 4.3. Tinh chỉnh 3 hằng số "Tiết kiệm CPU" để phát huy tối đa GPU & Cửa sổ 16K–32K

Khi đã nâng `num_ctx` lên `16384` hoặc `32768` trên GPU, bạn có thể mở rộng 3 hằng số giới hạn trong mã nguồn để **Assistant** đọc được tệp dài hơn và nhớ nguyên văn nhiều lượt hội thoại hơn:

| Tệp mã nguồn | Hằng số | Giá trị CPU hiện tại (`8K`) | Giá trị khuyến nghị trên GPU (`16K–32K`) | Tác dụng |
|---|---|---|---|---|
| [../app/memory/session_store.py](../app/memory/session_store.py) | `MAX_HISTORY_APPROX_TOKENS` / `TARGET_POST_COMPACT_TOKENS` / `MAX_HISTORY_MESSAGES` | `2200` / `1200` / `16` (`4K` CPU) | `9000` / `5500` / `32` | Giữ nguyên văn lịch sử hội thoại dài gấp ~4 lần trước khi kích hoạt nén tóm tắt cuốn chiếu. |
| [../app/tools/notes_files.py](../app/tools/notes_files.py) | `MAX_TOOL_OUTPUT_CHARS` | `1500` | `4500` | Cho phép mỗi lượt đọc tệp **Sandbox** hoặc kết quả tra cứu RAG lấy nhiều ngữ cảnh chi tiết hơn gấp 3 lần. |
| [../app/agents/workflows.py](../app/agents/workflows.py) | `MAX_PLAN_STEPS` | `4` | `6` hoặc `8` | Cho phép đồ thị `Planner → Executor → Reviewer` lập kế hoạch sâu hơn cho các bài toán tổng hợp lớn. |

### 4.4. Quy trình Re-index Vector An toàn (CHỈ cần chạy nếu đổi Model Embedding khác `bge-m3` hoặc lỗi nhị phân ChromaDB khác kiến trúc OS)

Bảng `knowledge_documents` trong SQLite đã lưu giữ đầy đủ đường dẫn gốc, `owner_id`, `visibility` và `allowed_users_json` của mọi tài liệu. Nếu cần tái tạo sạch kho vector `data/chroma/` mà **vẫn bảo toàn 100% phân quyền `Access Policy` của từng tài liệu**, tắt `uvicorn` và chạy lệnh một dòng sau từ gốc repo:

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
*(Lưu ý: Nếu chuyển từ Windows `C:\Users\...\data\...` sang Linux `/opt/ai_agent/data/...`, các tài liệu cũ có `source_path` kiểu Windows có thể nạp lại nhanh qua `POST /api/v1/knowledge/ingest` trên thư mục `/opt/ai_agent/data/knowledge_uploads` hoặc ánh xạ lại tiền tố `source_path` sang `/opt/ai_agent/data` trước khi chạy lệnh trên).*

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

- [ ] **7.1 — Chạy bộ 60 bài kiểm thử hợp đồng hệ thống**:
  ```bash
  ./.venv/bin/pytest -q
  # Kỳ vọng: 60 passed
  ```
- [ ] **7.2 — Kiểm chứng tính nguyên vẹn chuỗi biên nhận mật mã `Ed25519` sau di chuyển**:
  Đăng nhập **Owner Console** (`/ui/`) → tab **Approvals & Audit** → bấm **Kiểm chứng Chuỗi Chữ ký Ed25519** (hoặc gọi `GET /api/v1/audit/verify`). Kỳ vọng: `valid: true` với tổng số `verified_receipts` khớp đúng số biên nhận từ máy cũ chuyển sang.
- [ ] **7.3 — Chạy Cổng Nghiệm thu 12 Kịch bản Thực tế với Model Mới ([../tests/eval_suite.py](../tests/eval_suite.py))**:
  *(Nếu thử nghiệm tag `ai-agent-llm-ft`, có thể chạy với biến môi trường tạm `LOCAL_LLM_MODEL_ID=ai-agent-llm-ft`)*:
  ```bash
  LOCAL_LLM_MODEL_ID=ai-agent-llm-ft ./.venv/bin/python tests/eval_suite.py
  ```
  **Tiêu chí bắt buộc**: Đạt **≥ 85% (11/12 hoặc 12/12 kịch bản PASS)** — đặc biệt các kịch bản `#05 multi_tool_chaining`, `#07 hybrid_multilingual_rag`, `#08/#09 pre_llm_acl_*` và `#11 hitl_delete_and_audit_chain` phải `PASS` 100%.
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
