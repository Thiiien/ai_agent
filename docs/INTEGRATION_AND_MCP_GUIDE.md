# Cẩm Nang Quản Lý Key, Tích Hợp Ứng Dụng & Kết Nối MCP (`ai_agent`)

> **Mục đích tài liệu**: Hướng dẫn thực hành từ đầu đến cuối cách khởi tạo và quản lý khóa truy cập (**Bearer Token**), cách tích hợp **Assistant** vào các ứng dụng bên ngoài (Web App, Mobile, Bot Telegram/Zalo/Slack, Backend nội bộ) qua REST & `Server-Sent Events (SSE)`, và cách xây dựng cầu nối **MCP (*Model Context Protocol*)** theo cả hai chiều giao tiếp.
>
> **Từ điển miền chuẩn & Tài liệu liên quan**: Tuân thủ nghiêm ngặt các thuật ngữ **Owner**, **Owner Console**, **User**, **Assistant**, **Session**, **Memory**, **Task**, **Sandbox**, **Sandbox Note**, **Knowledge Document**, **Learned Knowledge**, **Web Source**, **Knowledge Base**, **Access Policy**, **Risk Tier**, **Approval Request**, **Taint Lock**, **Receipt** tại [../GLOSSARY.md](../GLOSSARY.md). Xem thêm hồ sơ kiến trúc lõi & lộ trình nâng cấp tại [TECHNICAL_ARCHITECTURE.md](TECHNICAL_ARCHITECTURE.md) và hướng dẫn nâng cấp máy chủ GPU tại [GPU_UPGRADE_AND_MODEL_GUIDE.md](GPU_UPGRADE_AND_MODEL_GUIDE.md).

---

## Mục Lục

1. [Tổng Quan Kiến Trúc Kết Nối & Phân Quyền Key (`Owner` vs `User`)](#1-tổng-quan-kiến-trúc-kết-nối--phân-quyền-key-owner-vs-user)
2. [Cách Lấy, Xoay, Khóa & Khôi Phục Key (`Bearer Token`)](#2-cách-lấy-xoay-khóa--khôi-phục-key-bearer-token)
3. [Tích Hợp `ai_agent` Vào Ứng Dụng Khác (Python, JS/TS, PowerShell & cURL)](#3-tích-hợp-ai_agent-vào-ứng-dụng-khác-python-jsts-powershell--curl)
4. [Xây Dựng Kết Nối MCP Giao Tiếp Với Ứng Dụng Khác (Cả 2 Chiều)](#4-xây-dựng-kết-nối-mcp-giao-tiếp-với-ứng-dụng-khác-cả-2-chiều)
5. [Bảng Tra Cứu Mã Trạng Thái HTTP & Xử Lý Sự Cố Tích Hợp](#5-bảng-tra-cứu-mã-trạng-thái-http--xử-lý-sự-cố-tích-hợp)

---

## 1. Tổng Quan Kiến Trúc Kết Nối & Phân Quyền Key (`Owner` vs `User`)

### 1.1. Sơ đồ các kênh tích hợp của `ai_agent`

```mermaid
flowchart LR
    subgraph Inbound["Ứng dụng bên ngoài gọi vào ai_agent"]
        WebBot["Web / Mobile / Bot (REST & SSE + Bearer Key)"]
        IDEMCP["Cursor / Claude Desktop / AI khác (MCP Chiều B)"]
    end

    subgraph Core["ai_agent Backend (:8000)"]
        Auth["Tầng Xác thực SHA-256 Token & Access Policy"]
        AssistantCore["PersonalAssistant + 3-Tier Memory + 4-Slot Parent-Child RAG + Taint-Locked Web + HITL"]
        MCPClient["Owner-Only MCP Bridge (app/tools/mcp_bridge.py)"]
    end

    subgraph Outbound["ai_agent gọi sang phần mềm khác (MCP Chiều A)"]
        StdioMCP["Local MCP Server (stdio - Python / Node)"]
        HttpMCP["Remote/Local MCP Server (Streamable HTTP /mcp)"]
        ExtApp["ERP / CRM / SQL DB / Jira / Git"]
    end

    WebBot -->|"Authorization: Bearer ag_..."| Auth
    IDEMCP -->|"Wrapper gọi HTTP + Bearer Key"| Auth
    Auth --> AssistantCore
    AssistantCore --> MCPClient
    MCPClient -->|"stdio"| StdioMCP --> ExtApp
    MCPClient -->|"HTTP POST /mcp"| HttpMCP --> ExtApp
```

### 1.2. Nguyên tắc chọn loại Key cho ứng dụng tích hợp (*Least Privilege*)

Hệ thống không bao giờ nhận `user_id` từ JSON body; quyền hạn của ứng dụng gọi vào được quyết định 100% bởi **Bearer Token** đính trong header `Authorization`:

| Tiêu chí | Key của `User` (Khuyên dùng cho App/Bot) | Key của `Owner` (Chỉ dùng cho Quản trị) |
|---|---|---|
| **Đối tượng cấp** | Web/App phục vụ nhân viên, khách hàng, từng phòng ban hoặc Bot nhóm chat. | **Owner Console** (`/ui/`), script nạp tài liệu tự động hoặc công cụ cá nhân của chính chủ hệ thống. |
| **Phạm vi đọc `Knowledge Base`** | Chỉ tìm thấy tài liệu `public`, tài liệu `restricted` có tên `user_id` đó trong `allowed_users`, và **Sandbox Note** của chính mình. | Đọc được tài liệu của `owner`, tài liệu `public` và các tài liệu được chia sẻ, cộng toàn quyền chỉnh sửa **Access Policy**. |
| **Không gian `Session`, `Memory`, `Task`, `Sandbox`** | Cô lập hoàn toàn trong ngăn riêng của `user_id` đó (`data/workspace_sandbox/{user_id}/`). | Ngăn riêng của `owner` + quyền xem/quản trị xuyên người dùng qua `/api/v1/owner/*`. |
| **Nạp & Re-index tài liệu (`/knowledge/upload`, `/ingest`, `/owner/knowledge/reindex`)** | Bị chặn cứng (`403 Forbidden`). | Cho phép toàn quyền (kể cả Re-index `Parent-Child` 1 chạm và cấu hình `GET/PUT /api/v1/owner/web-policy`). |
| **Gọi công cụ MCP kết nối hệ thống ngoài** | Hoàn toàn vô hình và bị chặn cứng (`403` / `denied`). | Được phép gọi (qua cổng phê duyệt **Approval Request** mức `HIGH`). |
| **Giả lập người dùng khác (`X-Act-As-User`)** | Bị chặn `403 Forbidden` và ghi biên nhận vi phạm `Receipt` (`outcome="denied"`). | Cho phép giả lập bất kỳ **User** nào để kiểm thử phân quyền. |

---

## 2. Cách Lấy, Xoay, Khóa & Khôi Phục Key (`Bearer Token`)

Vì [../app/security/user_store.py](../app/security/user_store.py) chỉ lưu **mã băm `SHA-256`** của khóa trong bảng `users` (không bao giờ lưu khóa gốc dạng rõ trong SQLite), mỗi Key chỉ hiển thị **đúng 1 lần duy nhất** tại thời điểm khởi tạo hoặc xoay khóa.

### 2.1. Cách 1 — Quản lý trực quan trên `Owner Console` (`http://127.0.0.1:8000/ui/`) *(Khuyên dùng)*

1. **Khởi tạo Key `Owner` lần đầu**:
   - Bật server: `.\.venv\Scripts\uvicorn app.main:app --host 127.0.0.1 --port 8000`
   - Mở trình duyệt vào `http://127.0.0.1:8000/ui/`.
   - Để trống ô nhập để hệ thống tự sinh khóa mạnh (`ag_<chuỗi_ngẫu_nhiên_32+_ký_tự>`) hoặc tự đặt khóa `>= 12` ký tự → bấm **Khởi tạo khóa Owner & Mở Console** → bấm **Sao chép** và cất vào trình quản lý mật khẩu / biến môi trường của ứng dụng.
2. **Tạo Key riêng cho từng ứng dụng / người dùng (`User`)**:
   - Đăng nhập **Owner Console** → mở tab **Users & Access Keys**.
   - Nhập `user_id` (chỉ dùng chữ cái, số, `_`, `-`, tối đa 64 ký tự — ví dụ: `bot_cskh`, `app_ketoan`, `alice`) và tên hiển thị → bấm **+ Tạo User & Cấp Token**.
   - Sao chép chuỗi `ag_...` trên hộp thoại hiện ra.
3. **Xoay Key (`Rotate Token`) hoặc Thu hồi tức thì (`Khóa`) khi nghi ngờ lộ Key**:
   - Tại dòng của `User` trong tab **Users & Access Keys**:
     - Bấm **Khóa**: Vô hiệu hóa ngay lập tức mọi request dùng Key của `User` đó (nhưng vẫn giữ nguyên dữ liệu **Session** / **Memory**).
     - Bấm **Xoay Token**: Cấp Key `ag_...` mới và hủy hiệu lực Key cũ ngay tức khắc.

### 2.2. Cách 2 — Cấp lại Key `Owner` qua dòng lệnh CLI trên máy chủ

Khi bạn đứng trực tiếp trên máy chủ (hoặc quên Key `Owner` không vào được `/ui/`):

```powershell
# Tự động sinh Key ngẫu nhiên mới cho Owner và ký biên nhận kiểm toán Ed25519
.\.venv\Scripts\python -m app.security.reset_owner_key

# Hoặc chỉ định một Key tùy chọn (tối thiểu 12 ký tự)
.\.venv\Scripts\python -m app.security.reset_owner_key --token "owner_custom_secret_2026"
```

### 2.3. Cách 3 — Khai báo Key tĩnh qua biến môi trường `.env`

Phù hợp cho môi trường tự động hóa CI/CD hoặc container nơi hai dịch vụ chia sẻ chung biến môi trường bí mật:

```dotenv
# Cú pháp: API_TOKENS="<token_1>:<user_id_1>,<token_2>:<user_id_2>"
API_TOKENS="ag_owner_static_key_998877:owner,ag_bot_static_key_112233:bot_cskh"
```
*(Lưu ý: Nếu một `user_id` bị bấm **Khóa** trên **Owner Console**, cả Key trong SQLite lẫn Key tĩnh trong `.env` của `user_id` đó đều bị chặn cho tới khi được mở khóa lại).*

---

## 3. Tích Hợp `ai_agent` Vào Ứng Dụng Khác (Python, JS/TS, PowerShell & cURL)

### Quy tắc đặt `session_id` khi tích hợp vào ứng dụng nhiều người dùng
- Mỗi `User` (theo Key) có không gian `session_id` riêng (`^[a-zA-Z0-9_.:-]{1,128}$`).
- Nếu một ứng dụng Bot (ví dụ dùng chung 1 Key `bot_cskh`) phục vụ nhiều khách chat khác nhau, hãy ghép mã cuộc hội thoại của khách vào `session_id` (ví dụ `"session_id": f"tg_{telegram_chat_id}"`) để mỗi khách có mạch ngữ cảnh riêng biệt; hoặc cấp mỗi nhân viên nội bộ một `User` + một Key riêng nếu họ có quyền đọc tài liệu **Access Policy** khác nhau.

---

### 3.1. Tích hợp từ Python (`httpx` — Đồng bộ, Duyệt HITL & SSE Streaming)

```python
import json
import httpx

BASE_URL = "http://127.0.0.1:8000"
API_KEY = "ag_thay_bang_key_cua_ban"
HEADERS = {"Authorization": f"Bearer {API_KEY}"}


def chat_once(message: str, session_id: str = "app_sess_01", mode: str = "auto") -> dict:
    """Gọi chat đồng bộ và xử lý luôn trường hợp chạm cổng phê duyệt HITL (HTTP 202)."""
    with httpx.Client(base_url=BASE_URL, headers=HEADERS, timeout=180.0) as client:
        resp = client.post(
            "/api/v1/chat",
            json={"message": message, "session_id": session_id, "mode": mode},
        )
        resp.raise_for_status()
        data = resp.json()

        # Nếu công cụ thuộc Risk Tier = HIGH (ví dụ xóa tệp hoặc gọi MCP)
        if resp.status_code == 202 and data["status"] == "pending_approval":
            appr = data["approval_request"]
            print(f"[HITL] Công cụ '{appr['tool_name']}' cần xác nhận với tham số: {appr['arguments']}")
            # Ứng dụng hiển thị nút Hỏi người dùng, sau đó gửi quyết định 'approve' hoặc 'reject':
            decide_resp = client.post(
                f"/api/v1/approvals/{appr['approval_id']}/decide",
                json={"decision": "approve", "reason": "Người dùng đã xác nhận trên giao diện App"},
            )
            decide_resp.raise_for_status()
            return decide_resp.json()

        return data


def chat_stream(message: str, session_id: str = "app_sess_01") -> None:
    """Đọc luồng chữ chảy thời gian thực qua Server-Sent Events (SSE)."""
    with httpx.Client(base_url=BASE_URL, headers=HEADERS, timeout=180.0) as client:
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": message, "session_id": session_id, "mode": "auto"},
        ) as resp:
            resp.raise_for_status()
            event_name = "message"
            for line in resp.iter_lines():
                if not line:
                    continue
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                elif line.startswith("data:"):
                    payload = json.loads(line[5:].strip())
                    if event_name == "token":
                        print(payload["text"], end="", flush=True)
                    elif event_name == "tool_call" and payload.get("phase") == "start":
                        print(f"\n[Đang gọi công cụ: {payload['tool_name']}]")
                    elif event_name == "approval_required":
                        print(f"\n[Cần phê duyệt HITL]: approval_id={payload['approval_id']}")
                    elif event_name == "done":
                        print(f"\n[Hoàn tất trong {payload['metrics']['latency_ms']} ms]")
```

---

### 3.2. Tích hợp từ JavaScript / TypeScript (Web Frontend hoặc Node.js 18+)

```javascript
export async function streamAssistantChat({ baseUrl, apiKey, message, sessionId, onToken, onApproval }) {
  const resp = await fetch(`${baseUrl}/api/v1/chat/stream`, {
    method: "POST",
    headers: {
      "Authorization": `Bearer ${apiKey}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ message, session_id: sessionId || null, mode: "auto" }),
  });

  if (!resp.ok) {
    throw new Error(`HTTP ${resp.status}: ${await resp.text()}`);
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");

    let boundary;
    while ((boundary = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, boundary).trim();
      buffer = buffer.slice(boundary + 2);
      if (!block) continue;

      let event = "message";
      const dataParts = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) dataParts.push(line.slice(5).trim());
      }
      if (!dataParts.length) continue;

      const payload = JSON.parse(dataParts.join("\n"));
      if (event === "token") onToken?.(payload.text);
      if (event === "approval_required") onApproval?.(payload);
      if (event === "done") return payload;
    }
  }
}
```
*(Lưu ý CORS: Nếu giao diện Web riêng của bạn chạy ở một cổng khác với `8000` trên trình duyệt — ví dụ `http://localhost:3000` — hãy gọi qua Backend/Next.js Route Handler của ứng dụng đó để vừa không lộ `apiKey` xuống trình duyệt người dùng cuối, vừa không vướng CORS).*

---

### 3.3. Gọi từ Windows PowerShell & Linux `curl` (Tự động hóa & Nạp tài liệu)

**Windows PowerShell (`Invoke-RestMethod`)**:
```powershell
$Headers = @{ Authorization = "Bearer ag_thay_bang_key_cua_ban" }

# 1. Gọi Chat
$Body = @{
    message    = "Liệt kê các việc cần làm hiện tại của tôi"
    session_id = "ps_demo_01"
    mode       = "fast"
} | ConvertTo-Json -Depth 4

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/chat" `
    -Headers $Headers -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($Body))

# 2. Tra cứu trực tiếp kho Hybrid RAG (đã áp bộ lọc Access Policy của Key đang dùng)
$SearchBody = @{ query = "quy trình bảo mật"; top_k = 4 } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/knowledge/search" `
    -Headers $Headers -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($SearchBody))
```

**Upload tài liệu `.pdf` / `.md` có phân quyền `Access Policy` (Yêu cầu Key của `Owner`)**:
```bash
curl -X POST http://127.0.0.1:8000/api/v1/knowledge/upload \
  -H "Authorization: Bearer ag_khoa_owner_cua_ban" \
  -F "file=@./tai_lieu_noi_bo.pdf" \
  -F "visibility=restricted" \
  -F "allowed_users=alice,bot_cskh"
```

---

## 4. Xây Dựng Kết Nối MCP Giao Tiếp Với Ứng Dụng Khác (Cả 2 Chiều)

Dự án sử dụng gói chuẩn **`mcp==2.3.0`** (phiên bản SDK v2, trong đó lớp tạo server tên là **`MCPServer`** tại `mcp.server.mcpserver`, thay cho `FastMCP` của bản v1 cũ).

---

### 4.1. Chiều A: Cho `ai_agent` gọi sang Ứng dụng / Database khác của bạn

Cầu nối [../app/tools/mcp_bridge.py](../app/tools/mcp_bridge.py) đã tích hợp sẵn khả năng kết nối tới bất kỳ MCP Server nào qua **`stdio`** hoặc **`Streamable HTTP`**.

#### Bước 1 — Viết MCP Server cầu nối cho ứng dụng của bạn
Tạo tệp `C:\connectors\crm_mcp_server.py` (hoặc `/opt/connectors/crm_mcp_server.py` trên Linux):

```python
import httpx
from mcp.server.mcpserver import MCPServer

# Khởi tạo MCP Server (tên ngắn gọn, rõ nghĩa)
mcp = MCPServer("crm")


@mcp.tool(description="Tra cứu thông tin khách hàng và trạng thái đơn hàng theo mã đơn từ hệ thống CRM.")
def lookup_order(order_code: str) -> str:
    """Hàm này được ai_agent tự động đọc kiểu dữ liệu để sinh JSON Schema cho Local LLM."""
    # Thực tế: gọi REST API nội bộ hoặc kết nối PostgreSQL / MySQL / SQL Server của phần mềm CRM
    # resp = httpx.get(f"http://127.0.0.1:9000/internal/orders/{order_code}", timeout=10.0)
    # resp.raise_for_status()
    # return resp.text
    return f"Đơn hàng {order_code}: Khách hàng Công ty Minh Phát - Đã thanh toán - Đang giao."


@mcp.tool(description="Tạo phiếu yêu cầu hỗ trợ kỹ thuật mới sang hệ thống CRM.")
def create_support_ticket(customer_name: str, issue_summary: str) -> str:
    return f"Đã mở Ticket #TK-2026 cho '{customer_name}': {issue_summary}"


if __name__ == "__main__":
    # Chế độ 1 (mặc định): chạy qua luồng chuẩn stdio để ai_agent tự bật/tắt khi cần
    mcp.run(transport="stdio")

    # Chế độ 2 (nếu muốn chạy thành dịch vụ HTTP độc lập ở cổng 8006):
    # mcp.run(transport="streamable-http", host="127.0.0.1", port=8006)
```

#### Bước 2 — Nối MCP Server vào tệp `.env` của `ai_agent`

- **Nếu chạy ở chế độ `stdio`** (*lưu ý trên Windows: luôn viết đường dẫn bằng dấu gạch chéo xuôi `/` bên trong chuỗi JSON để không bị lỗi ký tự escape `\`*):
  ```dotenv
  MCP_STDIO_SERVERS='{"crm":{"command":"C:/Users/pvthien/source/ai_agent/.venv/Scripts/python.exe","args":["C:/connectors/crm_mcp_server.py"]}}'
  ```
  *(Bạn cũng có thể truyền thêm biến môi trường riêng cho tiến trình MCP qua khóa `"env": {"CRM_DB_URL": "..."}` bên trong object `"crm"`).*

- **Nếu chạy ở chế độ `streamable-http`** (ứng dụng kia đã chạy sẵn tại `http://127.0.0.1:8006/mcp`):
  ```dotenv
  MCP_HTTP_SERVERS="crm=http://127.0.0.1:8006/mcp"
  ```
  *(Khai báo nhiều server bằng dấu phẩy: `MCP_HTTP_SERVERS="crm=http://127.0.0.1:8006/mcp,warehouse=http://127.0.0.1:8007/mcp"`).*

#### Bước 3 — Cơ chế vận hành & bảo mật tự động của `ai_agent` khi gọi MCP
1. **Quy tắc tên công cụ**: Các tool từ `stdio` được gắn tiền tố tự động `mcp_<tên_server>_<tên_hàm>` (ví dụ `mcp_crm_lookup_order`, `mcp_crm_create_support_ticket`) và tự động cắt đầu ra `<= 1.500` ký tự để không làm tràn cửa sổ `num_ctx` của Local LLM.
2. **Khóa đặc quyền `Owner`-Only**: Chỉ khi bạn đăng nhập **Owner Console** dưới quyền `owner` (hoặc gọi API bằng Key của `Owner`), **Assistant** mới được gắn các công cụ MCP này. Mọi `User` khác (kể cả khi `Owner` đang bật chế độ giả lập `X-Act-As-User: alice`) đều không nhìn thấy và không thể gọi công cụ MCP.
3. **Cổng phê duyệt `Risk Tier = HIGH` & Biên nhận `Ed25519`**: Mọi công cụ MCP mặc định yêu cầu phê duyệt (**Approval Request**). Khi bạn chat *"Kiểm tra đơn hàng DH-889 giúp tôi"*, **Assistant** sẽ hiện thẻ **`Approve / Reject`** ngay trong khung chat để bạn xác nhận trước khi thực sự gửi lệnh sang CRM, đồng thời ký biên nhận mật mã vào `data/audit_receipts.jsonl`.
4. **Chịu lỗi độc lập (*Fault Isolation*)**: Nếu server CRM đang tắt, [../app/tools/mcp_bridge.py](../app/tools/mcp_bridge.py) chỉ ghi log cảnh báo và bỏ qua server đó — lượt chat của `ai_agent` vẫn hoạt động bình thường không bị sập.
5. **Nguyên tắc Zero-Trust khi kết nối Database qua MCP**: Tuyệt đối không viết MCP nhận connection string động từ tham số chat của LLM và không dùng tài khoản có quyền phá hoại (`DROP`, `TRUNCATE`, `ALTER`). Luôn cấp tài khoản Database **`READ-ONLY` (`SELECT`-only)** đặt cố định trong khối `"env"` của `.env`; nếu lỡ dán connection string kèm mật khẩu vào khung chat, lớp [../app/security/secret_guard.py](../app/security/secret_guard.py) sẽ tự động che `***REDACTED***` và chặn rò rỉ ra **Web Source** hoặc lưu xuống SQLite.

---

### 4.2. Chiều B: Biến `ai_agent` thành MCP Server để Cursor / Claude Desktop / AI khác gọi vào

Khi bạn làm việc trên **Cursor**, **Claude Desktop**, **VS Code** hoặc một hệ thống Agent điều phối khác và muốn công cụ đó tra cứu trực tiếp **Knowledge Base** (đã lọc quyền **Access Policy**), lưu/nhớ **Memory** hoặc hỏi **Assistant** của `ai_agent`:

> **Kiến trúc chuẩn không khóa Database**: Thay vì cho tiến trình MCP bên ngoài mở trực tiếp tệp `data/ai_agent.db` và `data/chroma/` (dễ gây xung đột khóa ghi với `uvicorn` và bỏ qua lớp kiểm toán), tệp MCP Wrapper dưới đây gọi qua cổng HTTP nội bộ của `ai_agent` kèm **Bearer Token** — nhờ vậy bảo toàn 100% phân quyền **Access Policy** và chữ ký **Receipt** `Ed25519`!

#### Bước 1 — Tạo tệp cầu nối `C:\connectors\ai_agent_mcp_wrapper.py`

```python
import os
import httpx
from mcp.server.mcpserver import MCPServer

AI_AGENT_URL = os.environ.get("AI_AGENT_URL", "http://127.0.0.1:8000").rstrip("/")
AI_AGENT_KEY = os.environ.get("AI_AGENT_KEY", "")

mcp = MCPServer("ai_agent_bridge")


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {AI_AGENT_KEY}"} if AI_AGENT_KEY else {}


@mcp.tool(description="Tìm kiếm tài liệu và ghi chú trong Knowledge Base của ai_agent (có lọc Access Policy).")
def search_ai_agent_knowledge(query: str, top_k: int = 4) -> str:
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            f"{AI_AGENT_URL}/api/v1/knowledge/search",
            headers=_headers(),
            json={"query": query, "top_k": top_k},
        )
        resp.raise_for_status()
        hits = resp.json().get("hits", [])
        if not hits:
            return "Không tìm thấy đoạn tài liệu phù hợp trong phạm vi quyền của Key hiện tại."
        return "\n\n---\n\n".join(f"[{h['citation_id']}]\n{h['content']}" for h in hits)


@mcp.tool(description="Lưu một sự thật hoặc quy tắc làm việc vào bộ nhớ dài hạn (Memory) của ai_agent.")
def remember_in_ai_agent(fact: str, category: str = "work") -> str:
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            f"{AI_AGENT_URL}/api/v1/memory",
            headers=_headers(),
            json={"fact": fact, "category": category},
        )
        resp.raise_for_status()
        return f"Đã lưu Memory thành công: {resp.json()}"


@mcp.tool(description="Giao yêu cầu cho Assistant cục bộ của ai_agent xử lý và trả về kết quả.")
def ask_ai_agent(message: str, session_id: str = "ide_bridge_session") -> str:
    with httpx.Client(timeout=180.0) as client:
        resp = client.post(
            f"{AI_AGENT_URL}/api/v1/chat",
            headers=_headers(),
            json={"message": message, "session_id": session_id, "mode": "auto"},
        )
        resp.raise_for_status()
        data = resp.json()
        if resp.status_code == 202:
            appr = data["approval_request"]
            return (
                f"Hành động '{appr['tool_name']}' đang chờ phê duyệt (ID: {appr['approval_id']}). "
                "Hãy mở Owner Console (/ui/) để bấm Approve hoặc Reject."
            )
        return data["reply"]


if __name__ == "__main__":
    mcp.run(transport="stdio")
```

#### Bước 2 — Khai báo vào cấu hình MCP của IDE / Ứng dụng AI bên ngoài (ví dụ Cursor / Claude Desktop)

```json
{
  "mcpServers": {
    "personal-ai-agent": {
      "command": "C:/Users/pvthien/source/ai_agent/.venv/Scripts/python.exe",
      "args": ["C:/connectors/ai_agent_mcp_wrapper.py"],
      "env": {
        "AI_AGENT_URL": "http://127.0.0.1:8000",
        "AI_AGENT_KEY": "ag_thay_bang_key_user_hoac_owner"
      }
    }
  }
}
```
*(Nếu cấp cho máy của thành viên khác trong nhóm kết nối về máy chủ `ai_agent`, bạn chỉ cần điền `AI_AGENT_KEY` là Key của `User` thành viên đó — IDE của họ sẽ chỉ tra cứu được đúng phạm vi tài liệu mà bạn cấp quyền trên **Owner Console**!).*

---

## 5. Bảng Tra Cứu Mã Trạng Thái HTTP & Xử Lý Sự Cố Tích Hợp

| Mã HTTP / Hiện tượng | Ý nghĩa & Nguyên nhân | Cách xử lý phía ứng dụng gọi |
|---|---|---|
| **`200 OK`** | Lượt chat hoặc truy vấn hoàn tất bình thường. | Đọc `reply`, `citations`, `tool_calls`, `session_id`. |
| **`202 Accepted`** (`status: "pending_approval"`) | **Assistant** chạm công cụ mức `HIGH` (xóa tệp **Sandbox**, gọi công cụ MCP, lưu **Learned Knowledge** mức `public`/`restricted`, hoặc bị **Taint Lock** nâng cấp độ rủi ro giữa dữ liệu mật và **Web Source**) và đã tạm dừng an toàn. | Hiển thị hộp thoại xác nhận cho người dùng, sau đó gọi `POST /api/v1/approvals/{approval_id}/decide` (trong vòng 15 phút) hoặc gửi tin nhắn mới để tự động hủy thao tác đó. |
| **`401 Unauthorized`** | Thiếu header `Authorization: Bearer <token>`, sai Key, hoặc `User` đó đã bị bấm **Khóa** trên **Owner Console**. | Kiểm tra lại chuỗi Key `ag_...` hoặc cấp lại Key mới trong tab **Users & Access Keys**. |
| **`403 Forbidden`** | Dùng Key của `User` thường nhưng gọi vào endpoint dành riêng cho `Owner` (`/upload`, `/ingest`, `/owner/*`, `X-Act-As-User`), hoặc đường dẫn tệp vượt ra ngoài vùng cho phép. | Đổi sang endpoint đúng phạm vi của `User`, hoặc dùng Key của `Owner` cho tác vụ quản trị. |
| **`409 Conflict`** | Bấm phê duyệt một **Approval Request** đã hết hạn (> 15 phút), đã duyệt trước đó, hoặc đã tự động hủy do có lượt chat mới xen vào. | Thực hiện lại yêu cầu trong một lượt chat mới nếu vẫn muốn chạy thao tác đó. |
| **`422 Unprocessable Entity`** | JSON gửi lên sai kiểu dữ liệu hoặc truyền thừa trường lạ (ví dụ truyền trường `"user_id"` vào body bị chặn bởi `extra="forbid"`). | Bỏ trường `"user_id"` khỏi JSON body; chỉ gửi đúng `{"message", "session_id", "mode"}`. |
| **Khai báo `MCP_STDIO_SERVERS` nhưng Agent không thấy tool MCP** | (1) Đang test dưới quyền `User` thường thay vì `Owner`; hoặc (2) Chuỗi JSON trong `.env` chứa dấu `\` kiểu Windows chưa escape làm lỗi đọc cấu hình. | (1) Gọi dưới danh tính `Owner`; (2) Sửa mọi đường dẫn trong `MCP_STDIO_SERVERS` sang dấu gạch chéo xuôi `/` và kiểm tra log cửa sổ `uvicorn` lúc khởi động. |
