# Hướng Dẫn Cài Đặt & Vận Hành Aegis Home Node (Windows & Linux Appliance)

Tài liệu này hướng dẫn đầy đủ cách vận hành **Home Node** gồm đủ 5 dịch vụ theo thứ tự phụ thuộc:
**Home Assistant** → **Home Assistant Device Bridge** → **SearXNG** (tự host) → **Assistant Core** → **Voice Station** cục bộ, hỗ trợ kiểm thử ngay trên PC Windows (kể cả máy CPU-only như `Intel Core i7-6700`) và triển khai sản xuất 24/7 trên thiết bị Linux appliance bằng Docker Compose + `systemd`.

> Để xem hướng dẫn cơ bản cho PC Windows + Android Companion (chưa bao gồm Voice Station & Linux appliance), xem thêm [docs/LOCAL_RUN_GUIDE.md](./LOCAL_RUN_GUIDE.md).

---

## 1. Cài đặt thành phần giọng nói tùy chọn (`[voice]`)

Mặc định **Assistant Core** và bộ kiểm thử chạy nhẹ không cần phần cứng âm thanh hay thư viện ML nặng. Để bật nghe-nói cục bộ 100% offline không cần PyTorch trên **Voice Station** (`sherpa-onnx`, ONNX Silero VAD qua `onnxruntime`, `faster-whisper`, `piper-tts`, `sounddevice`, tùy chọn `edge-tts`), cài thêm nhóm phụ thuộc `[voice]`:

```powershell
# Trên Windows (trong thư mục gốc repo)
.\.venv\Scripts\pip.exe install -e ".[voice]"
```

```bash
# Trên Linux
.venv/bin/pip install -e ".[voice]"
```

Kiểm tra nhanh cấu hình, thư viện và danh sách Mic/Loa đã nhận:

```powershell
.\.venv\Scripts\python.exe -m voice_station --check-config
.\.venv\Scripts\python.exe -m voice_station --list-devices
```

*(Nếu chưa cài `[voice]` hoặc tạm thời rút Mic/Loa, `--check-config` vẫn trả về mã thoát `0` cùng thông báo trạng thái `degraded-no-audio` để **Assistant Core**, **Home Assistant** và **Companion Device** tiếp tục hoạt động bình thường.)*

---

## 2. Tải mô hình giọng nói offline (Sherpa-ONNX Vietnamese STT, Silero VAD & Piper TTS)

### 2.1. Mô hình nhận diện tiếng Việt tốc độ cao (`sherpa-onnx` Zipformer-vi-30M-int8 + Silero VAD ONNX)

**Voice Station** mặc định dùng `stt_model = "sherpa-vi"` chạy **Sherpa-ONNX Zipformer-vi-30M-int8** hoàn toàn offline trên CPU (phản hồi <0,3 giây trên CPU phổ thông, không ảo giác YouTube như Whisper) cùng ONNX Silero VAD không cần PyTorch.

1. Tạo thư mục chứa mô hình Sherpa-ONNX (mặc định `./data/voice_models/sherpa`, đổi được qua `VOICE_STATION_SHERPA_MODELS_DIR`):
   ```powershell
   New-Item -ItemType Directory -Path .\data\voice_models\sherpa -Force
   ```
2. Tải gói **Vietnamese Zipformer 30M int8** (`sherpa-onnx-zipformer-vi-30M-int8-2026-02-09.tar.bz2`) từ bản phát hành `k2-fsa/sherpa-onnx` (`asr-models`) và giải nén vào `./data/voice_models/sherpa` sao cho có đủ 4 tệp (`encoder*.onnx`, `decoder*.onnx`, `joiner*.onnx`, `tokens.txt`):
   - `data/voice_models/sherpa/sherpa-onnx-zipformer-vi-30M-int8-2026-02-09/encoder-epoch-12-avg-8.int8.onnx`
   - `data/voice_models/sherpa/sherpa-onnx-zipformer-vi-30M-int8-2026-02-09/decoder-epoch-12-avg-8.onnx`
   - `data/voice_models/sherpa/sherpa-onnx-zipformer-vi-30M-int8-2026-02-09/joiner-epoch-12-avg-8.int8.onnx`
   - `data/voice_models/sherpa/sherpa-onnx-zipformer-vi-30M-int8-2026-02-09/tokens.txt`
3. Tùy chọn tải riêng `silero_vad.onnx` (từ `k2-fsa/sherpa-onnx` `asr-models` releases) đặt vào `data/voice_models/sherpa/silero_vad.onnx`. *(Nếu không đặt riêng `silero_vad.onnx`, **Voice Station** tự dùng tệp `silero_vad_v6.onnx` đi kèm `faster-whisper` qua `onnxruntime` — vẫn hoàn toàn không cần PyTorch.)*
4. *(Chế độ dự phòng an toàn)*: Nếu chưa cài `sherpa-onnx` hoặc chưa tải thư mục Zipformer, **Voice Station** sẽ ghi cảnh báo rõ một lần và tự động dự phòng sang `faster-whisper` (`base`, `int8`).

### 2.2. Mô hình giọng đọc tiếng Việt offline (Piper TTS)

**Voice Station** dùng **Piper TTS** hoàn toàn offline làm mặc định để bảo toàn quyền riêng tư và không phụ thuộc Internet.

1. Tạo thư mục chứa mô hình Piper (mặc định `./data/voice_models/piper`):
   ```powershell
   New-Item -ItemType Directory -Path .\data\voice_models\piper -Force
   ```
2. Tải cặp tệp `.onnx` và `.onnx.json` của giọng tiếng Việt (ví dụ `vi_VN-vais1000-medium`) từ kho `rhasspy/piper-voices` trên Hugging Face và đặt cả 2 tệp vào `./data/voice_models/piper`:
   - `data/voice_models/piper/vi_VN-vais1000-medium.onnx`
   - `data/voice_models/piper/vi_VN-vais1000-medium.onnx.json`
3. Tùy chọn: nếu muốn chất lượng giọng tiếng Việt tự nhiên hơn và chấp nhận gọi dịch vụ trực tuyến, **Owner** có thể bật công tắc chuyển TTS sang `edge_tts` ngay trong **Owner Console** (không cần sửa code).

---

## 3. Khởi chạy & triển khai một lệnh Home Node trên Windows (`deploy.cmd` & `scripts/run_local.cmd`)

### Bước 3.0 — Triển khai một lệnh tự động trên PC Windows (`deploy.cmd`)

Dùng trực tiếp `deploy.cmd` ở thư mục gốc (hoạt động đồng nhất cả trong repo mã nguồn lẫn ở thư mục gốc của gói phát hành Windows `.zip`) để kiểm tra điều kiện tiên quyết (`Python 3.13`, `Ollama`, `Docker Desktop`), tự sinh chuỗi bí mật ngẫu nhiên khớp nhau cho `.env` & `.env.ha.local` (không ghi đè cấu hình hay `HA_ACCESS_TOKEN` đã có), khởi chạy **Home Assistant** trước để nhập `HA_ACCESS_TOKEN` một lần, tải/chép mô hình giọng nói tiếng Việt offline (Sherpa-ONNX, Silero VAD, Piper), cài đặt và khởi chạy toàn bộ ngăn xếp qua `scripts/run_local.ps1`:

```cmd
:: Xem trước toàn bộ kế hoạch triển khai mà không tạo tệp hay thay đổi máy chủ
deploy.cmd dry-run

:: Cài đặt mới hoặc chạy lại idempotent (tự sinh bí mật còn thiếu, tải mô hình giọng nói, khởi chạy & kiểm tra sức khỏe)
deploy.cmd

:: Nâng cấp sạch (dừng daemon cũ, giữ nguyên .env, .env.ha.local, data/ và volume Docker rồi cài mới & khởi chạy)
deploy.cmd upgrade

:: Tùy chọn bỏ qua tải mô hình giọng nói hoặc chạy không tương tác
deploy.cmd -SkipVoiceModels -NonInteractive

:: Dừng các daemon cục bộ hoặc dừng cả container Docker
deploy.cmd stop
deploy.cmd stop-all
```

### Bước 3.1 — Cấu hình `VOICE_STATION_TOKEN` trong `.env`

Trong tệp `.env` ở thư mục gốc repo (tham khảo `.env.example`), đặt chuỗi bí mật dùng chung giữa **Assistant Core** và **Voice Station**:

```env
BACKEND_HOST="127.0.0.1"
BACKEND_PORT=8001
VOICE_STATION_TOKEN="<CHUOI_BI_MAT_NG_NHIEN_IT_NHAT_16_KY_TU>"
VOICE_STATION_ID="living_room"
VOICE_STATION_ROOM_AREA="Phòng khách"
VOICE_STATION_CPU_THREADS=4
VOICE_STATION_SHERPA_MODELS_DIR="./data/voice_models/sherpa"
```

*(Nếu chưa đặt `VOICE_STATION_TOKEN` trong `.env`, script `run_local.ps1` sẽ cảnh báo rõ và tạo token tạm cho phiên khởi chạy mới của cả `Assistant Core` và `Voice Station`.)*

### Bước 3.2 — Các lệnh vận hành nhanh (chạy trực tiếp từ `cmd.exe` hoặc PowerShell)

```cmd
:: Cài đặt lần đầu trên máy mới (.venv, .[voice], tạo .env, lưu biến Ollama 30m) rồi khởi chạy trọn bộ
scripts\run_local.cmd setup

:: Khởi chạy trọn bộ Home Node theo thứ tự phụ thuộc + nối Android Companion:
:: Ollama Chat (:11434) & Embed (:11435) -> Home Assistant (:8123, tự tạo container nếu thiếu)
:: -> Home Assistant Bridge (:9120) -> SearXNG (127.0.0.1:8888, tự tạo container nếu thiếu)
:: -> Assistant Core (:8001) -> Voice Station
scripts\run_local.cmd

:: Chạy chế độ headless không dùng âm thanh (bỏ qua Voice Station)
scripts\run_local.cmd -SkipVoiceStation

:: Bỏ qua container Docker SearXNG nếu không dùng Web Source cục bộ
scripts\run_local.cmd -SkipSearxng

:: Kiểm tra cấu hình, thứ tự khởi động & trạng thái thiết bị âm thanh mà KHÔNG khởi động/tắt tiến trình nào
scripts\run_local.cmd dry-run

:: Dừng sạch toàn bộ tiến trình Home Node (Voice Station -> Assistant Core -> HA Bridge -> Ollama)
scripts\run_local.cmd stop

:: Dừng luôn cả các container Docker (aegis-home-assistant & aegis-searxng, giữ nguyên volume dữ liệu)
scripts\run_local.cmd stop-all
```

*(Trên PowerShell vẫn có thể gọi trực tiếp `.\scripts\run_local.ps1`, `.\scripts\run_local.ps1 -SkipVoiceStation`, `.\scripts\run_local.ps1 -SkipSearxng`, `.\scripts\run_local.ps1 -DryRun -SkipDevice`, `.\scripts\run_local.ps1 -Stop`, `.\scripts\run_local.ps1 -Stop -StopDocker`.)*

Log của từng dịch vụ được lưu tại `data/logs/`:
- `data/logs/ollama_chat.{out,err}.log` & `data/logs/ollama_embed.{out,err}.log`
- `data/logs/ha_bridge.{out,err}.log`
- `data/logs/assistant_core.{out,err}.log`
- `data/logs/voice_station.{out,err}.log`

---

## 4. Cấu hình trong Owner Console (Tên đánh thức, Mic/Loa & Proactive Announcement)

Mở **Owner Console** tại `http://127.0.0.1:8001/ui/` → chọn tab **Home Node & Giọng nói**:

1. **Tên đánh thức tự do (`wake_name`) & bí danh phiên âm (`wake_aliases`)**:
   - **Owner** có thể gõ bất kỳ tên tiếng Việt hoặc tiếng Anh nào (ví dụ `"Aegis ơi"`, `"Jarvis"`, `"Trợ lý ơi"`) cùng các biến thể phiên âm hay gặp (ví dụ `"ê gít"`, `"e git"`, `"a gít"`).
   - Lưu xong sẽ có hiệu lực ngay trên **Voice Station** đang chạy mà không cần khởi động lại **Home Node**.
2. **Chọn Micro & Loa (`input_device`, `output_device`)**:
   - Chọn đúng thiết bị thu/phát đã được **Voice Station** báo cáo qua heartbeat (ví dụ loa hội nghị USB cắm trên máy), hoặc gạt công tắc tắt Micro khi cần riêng tư.
3. **Chọn STT / TTS**:
   - Mặc định: `sherpa-vi` (**Sherpa-ONNX Zipformer-vi-30M-int8** siêu nhanh cho tiếng Việt) + **Piper TTS** offline.
   - Tùy chọn đa ngôn ngữ Việt/Anh: chuyển `stt_model` sang `faster-whisper` (`small`, `base` hoặc `tiny` lượng tử hóa `int8` với `vad_filter=True` và bộ lọc ảo giác YouTube).
   - Tùy chọn giọng đọc: chuyển `tts_engine` sang `edge_tts` để dùng giọng đọc trực tuyến tự nhiên hơn.
4. **Quy tắc Proactive Announcement**:
   - Chọn các **Connected Device** kích hoạt khi về nhà (cảm biến cửa, cảm biến chuyển động/mmWave hoặc thực thể `person.*` từ **Home Assistant**).
   - Thiết lập **Quiet Hours** (khung giờ yên tĩnh ban đêm) và **Cooldown** chống lặp.
   - Mặc định mọi tương tác và thông báo ở không gian chung chạy trong phạm vi **Shared Room** (chỉ đọc thông tin chung và điều khiển thiết bị `LOW`/`MEDIUM`; lệnh `HIGH` **Risk Tier** tạo **Approval Request** gửi về **Companion Device**). Chỉ khi **Owner** ánh xạ `person.*` → **User** và **User** đó bật tường minh `allow_spoken_briefing_on_arrival` thì lời chào mới bổ sung **Home Briefing** cá nhân.
5. **Kiểm thử 1 chạm**:
   - Dùng nút **Thử đọc giọng nói (Test Voice)** và **Thử thông báo chủ động (Test Announcement)** ngay trên **Owner Console** để kiểm tra loa và quy tắc mà không cần mở cửa thật.
6. **External Connectors (Google Calendar, Google Tasks & Gmail chỉ đọc)**:
   - Chọn tab **Kết nối ngoài (Google)** trong **Owner Console** để lưu mã hóa OAuth Client ID/Secret, kết nối OAuth 2.0 (PKCE) và kiểm tra kết nối. Xem hướng dẫn từng bước tại [docs/GOOGLE_CONNECTOR_GUIDE.md](./GOOGLE_CONNECTOR_GUIDE.md).
7. **Điều khiển máy tính qua Desktop Node (`agent-desktop` — chỉ Owner)**:
   - Chọn tab **Điều khiển máy tính (Desktop)** trong **Owner Console** để tạo mã ghép nối PC 1 lần, quản lý các **Desktop Node** Windows/macOS/Linux (không cần Node.js, cài binary gốc đã xác thực SHA-256), kiểm tra driver trợ năng, khai báo `app allowlist`, bật/tắt tự động hóa (mặc định tắt, thao tác `HIGH` luôn qua **Approval Request**), **Thu hồi** từng PC hoặc kích hoạt **Ngắt khẩn cấp (Kill Switch)**. Xem hướng dẫn chi tiết tại [docs/DESKTOP_AUTOMATION_GUIDE.md](./DESKTOP_AUTOMATION_GUIDE.md).

---

## 5. Tối ưu CPU cho PC không có GPU rời (ví dụ `Intel Core i7-6700`, 32GB RAM)

- **Giữ mô hình Ollama ấm trong RAM (`keep_alive = 30m`) & tăng tốc suy luận CPU 4 nhân**:
  - **Assistant Core** mặc định đặt `LOCAL_LLM_KEEP_ALIVE=30m` để tự động làm nóng mô hình khi khởi động và ngay sau khi **Owner** đổi mô hình trên **Owner Console**, giữ mô hình ấm trong RAM xuyên suốt phiên làm việc rồi tự giải phóng RAM sau 30 phút rảnh (có thể đặt `-1` trong `.env` trên máy chuyên dụng nhiều RAM để giữ vĩnh viễn, hoặc `0` / `2h`).
  - Trên **Windows**, cấu hình biến môi trường cấp User cho máy chủ Ollama rồi khởi động lại tiến trình Ollama:
    ```powershell
    [Environment]::SetEnvironmentVariable("OLLAMA_KEEP_ALIVE", "30m", "User")
    [Environment]::SetEnvironmentVariable("OLLAMA_FLASH_ATTENTION", "1", "User")
    [Environment]::SetEnvironmentVariable("OLLAMA_NUM_PARALLEL", "2", "User")
    ```
    *(Có thể đổi `"30m"` thành `"-1"` trên máy chuyên dụng nhiều RAM. Trên **Linux Appliance**, dịch vụ `ollama` trong `deploy/home-node/docker-compose.yml` với `--profile local-llm` đã cấu hình sẵn 3 biến trên mặc định.)*
  - Tạo hoặc cập nhật Modelfile `ai-agent-llm` khớp số nhân vật lý (4 nhân trên `i7-6700` / mini-PC 4-core; tránh đặt bằng số luồng Hyper-Threading gây nghẽn băng thông bộ nhớ):
    ```dockerfile
    FROM qwen2.5:3b
    PARAMETER num_thread 4
    PARAMETER num_ctx 8192
    PARAMETER num_predict 512
    PARAMETER temperature 0.2
    ```
    ```powershell
    ollama create ai-agent-llm -f .\Modelfile.ai-agent
    ```
- **Giới hạn luồng CPU cho STT**: mặc định `VOICE_STATION_CPU_THREADS=4` (giới hạn an toàn `1..8`, có thể hạ xuống `2` trên máy ít nhân) để **Sherpa-ONNX** / `faster-whisper` (`int8`) phản hồi nhanh mà vẫn nhường tài nguyên cho Ollama khi suy luận LLM cục bộ.
- **Chọn mô hình STT hợp lý**:
  - `sherpa-vi` (**Sherpa-ONNX Zipformer-vi-30M-int8**, mặc định): nhận diện tiếng Việt cực nhanh (<0,3 giây trên CPU `i7-6700`), không sinh ảo giác phụ đề YouTube.
  - `small` (`faster-whisper int8`): chính xác cao cho câu lệnh pha trộn Việt/Anh (khuyên dùng nếu cần cả tiếng Anh).
  - `base` (`faster-whisper int8`): cân bằng nhẹ giữa độ chính xác đa ngôn ngữ và tải CPU.
  - `tiny` (`faster-whisper int8`): siêu nhẹ cho CPU yếu, nên kèm `wake_aliases`.
- **Cổng ONNX Silero VAD trực nền 24/7 (không cần PyTorch)**: chỉ tiêu tốn ~1–2% CPU khi phòng yên tĩnh; tự động giữ vùng đệm pre-roll ~320ms để không cắt mất âm tiết đầu, bỏ qua tiếng động ngắn <0,4 giây và chờ khoảng lặng ~0,8 giây trước khi kết thúc câu. Nếu phòng ồn, nâng nhẹ `vad_threshold` (ví dụ `0.55`–`0.65`) trong **Owner Console**.

---

## 6. Khuyến nghị phần cứng chống vọng âm (AEC) cho ngắt lời (Barge-in)

Khi **Voice Station** đang phát câu trả lời dài:

- **Micro rời + loa ngoài thông thường (không có AEC phần cứng)**:
  - Mặc định phần mềm sẽ tự triệt vọng / lọc hồi âm trong lúc loa phát để tránh vòng lặp tự kích hoạt. Tuy nhiên, việc ngắt lời giữa câu (`barge-in`) khi loa đang mở to sẽ kém nhạy hơn do micro thu lại chính tiếng loa.
- **Khuyến nghị cho phòng khách (Barge-in mượt)**:
  - Sử dụng **USB Conference Speakerphone có sẵn Acoustic Echo Cancellation (AEC) phần cứng** (ví dụ: *Jabra Speak 510/710*, *Anker PowerConf S3/S330*, *Poly Sync 20*, hoặc micro đa hướng USB có DSP AEC tích hợp).
  - Cắm trực tiếp qua USB vào **Home Node**, chọn thiết bị đó làm cả **Input** và **Output** trong **Owner Console**, rồi bật `barge_in_enabled`. Khi đó thành viên trong nhà chỉ cần gọi lại tên đánh thức là loa ngắt tức thì và lắng nghe lệnh mới.

---

## 7. Triển khai sản xuất trên Linux Appliance (`deploy/home-node/`)

Khi chuyển từ PC Windows thử nghiệm sang máy tính mini-PC chạy Ubuntu/Debian đặt cố định 24/7 tại nhà, toàn bộ cấu hình sản xuất đã được đóng gói sẵn tại [deploy/home-node/](../deploy/home-node/README.md):

- [deploy/home-node/deploy.sh](../deploy/home-node/deploy.sh): script triển khai sản xuất một lệnh trên Ubuntu/Debian (`sudo bash deploy.sh`), hỗ trợ `--dry-run`, `--upgrade`, `--host-ollama`, `--audio`/`--headless`, `--skip-voice-models` và tường lửa LAN `--configure-ufw`.
- [deploy/home-node/docker-compose.yml](../deploy/home-node/docker-compose.yml): chạy trọn bộ dịch vụ **Home Node** (`homeassistant` với `network_mode: host` cho mDNS/Bluetooth LE, `searxng` nội bộ tại `http://searxng:8080` không mở ra LAN để phục vụ tìm kiếm **Web Source** JSON qua `deploy/home-node/searxng/settings.yml`, `ha-bridge` mở `127.0.0.1:9120` để Home Assistant gọi webhook `/ha/events`, `assistant-core`, `voice-station` khởi động an toàn kể cả trên máy headless không có `/dev/snd`) cùng profile tùy chọn `local-llm` cho Ollama.
- [deploy/home-node/docker-compose.audio.yml](../deploy/home-node/docker-compose.audio.yml): overlay passthrough phần cứng âm thanh Linux (`/dev/snd` + socket PipeWire/PulseAudio đọc-ghi) — chạy với `docker compose -f docker-compose.yml -f docker-compose.audio.yml up -d`.
- [deploy/home-node/.env.home-node.example](../deploy/home-node/.env.home-node.example): mẫu biến môi trường an toàn (không chứa bí mật thật).
- [deploy/home-node/systemd/aegis-home-node.service](../deploy/home-node/systemd/aegis-home-node.service): unit `systemd` tự động khởi động lại sau sự cố hoặc mất điện (`Restart=on-failure`, `WantedBy=multi-user.target`).
- [deploy/home-node/README.md](../deploy/home-node/README.md): hướng dẫn cài đặt từng bước trên Ubuntu/Debian.

---

## 8. Triển khai không cần mã nguồn (Sourceless Release Bundles — Online & Offline)

Bạn có thể triển khai trọn bộ **Home Node** trên máy Linux hoặc Windows sạch mà **không cần `git clone` mã nguồn** hay sao chép tệp `.py`/`.env` nội bộ:

### 8.1. Trực tuyến qua GitHub Releases & GHCR (Khuyến nghị)
Mỗi khi gắn thẻ phát hành `v*` (hoặc chạy thủ công workflow `.github/workflows/release-home-node.yml`), GitHub Actions tự động:
- Build & đẩy 2 container image lên GHCR (`ghcr.io/<owner>/aegis-home-node-runtime:<version>` và `ghcr.io/<owner>/aegis-home-node-voice:<version>`).
- Đóng gói và đính kèm 2 gói phát hành không mã nguồn lên **GitHub Releases**:
  - **Linux Appliance**: `aegis-home-node-linux-<version>.zip` — giải nén rồi chạy một lệnh:
    ```bash
    # Kiểm thử kế hoạch triển khai không thay đổi máy chủ
    bash deploy.sh --dry-run

    # Cài đặt sản xuất trọn gói (Docker, bí mật .env.home-node, HA_ACCESS_TOKEN, Ollama, mô hình giọng nói, systemd)
    sudo bash deploy.sh

    # Nâng cấp giữ nguyên bí mật/volume, dùng Ollama trên host hoặc bật tường lửa UFW chỉ cho mạng LAN
    sudo bash deploy.sh --upgrade --host-ollama --configure-ufw
    ```
  - **Windows PC**: `aegis-home-node-windows-<version>.zip` (gồm trình triển khai một lệnh `deploy.cmd`, `scripts/deploy_windows.ps1`, bánh xe biên dịch `dist/ai_agent-*.whl`, giao diện **Owner Console** `ui/`, `prompts/`, `scripts/run_local.cmd`, `Modelfile.ai-agent`, `deploy/home-node/searxng/settings.yml`) — giải nén vào bất kỳ thư mục nào rồi chạy:
    ```cmd
    :: Kiểm thử kế hoạch triển khai không ghi tệp
    deploy.cmd dry-run

    :: Triển khai trọn bộ một lệnh (kiểm tra tiền đề, sinh bí mật .env/.env.ha.local, nhập HA_ACCESS_TOKEN, tải mô hình giọng nói, cài wheel [voice], khởi chạy)
    deploy.cmd

    :: Nâng cấp giữ nguyên bí mật & dữ liệu, hoặc dừng dịch vụ
    deploy.cmd upgrade
    deploy.cmd stop
    deploy.cmd stop-all
    ```
    Trình triển khai tự phát hiện gói không mã nguồn (không có `pyproject.toml`, có `dist\ai_agent-*.whl`), tạo `.venv`, cài đặt `dist\ai_agent-*.whl[voice]`, thiết lập `AEGIS_RUNTIME_DIR` cho **Assistant Core** và khởi chạy toàn bộ ngăn xếp qua `scripts\run_local.ps1`.

### 8.2. Đóng gói & triển khai nội bộ / offline (`scripts/build_release.py`)
Trên máy phát triển, tạo gói phát hành Linux, Windows hoặc cả hai tại `dist/releases/`:

```powershell
# Đóng gói đồng thời Linux (.zip) và Windows wheel bundle (.zip)
.\.venv\Scripts\python.exe scripts\build_release.py --target all --version v0.1.0 --registry ghcr.io/thiiien --tag v0.1.0

# Đóng gói riêng Windows wheel bundle
.\.venv\Scripts\python.exe scripts\build_release.py --target windows

# Đóng gói Linux kèm tệp image .tar cho máy không có Internet (chép sang máy đích rồi chạy docker load -i)
.\.venv\Scripts\python.exe scripts\build_release.py --target linux --export-images
```
