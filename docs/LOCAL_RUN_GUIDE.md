# Hướng Dẫn Chạy Aegis Trên Máy Local (PC Windows + Android)

Tài liệu này hướng dẫn từng bước khởi chạy trọn bộ hệ thống **Home Node** cục bộ gồm: **Ollama** (LLM cục bộ), **Docker Home Assistant**, **Home Assistant `Device Bridge`** (`127.0.0.1:9120`), **Docker SearXNG** (`127.0.0.1:8888`, tìm kiếm **Web Source** JSON cục bộ), **Assistant Core** (`127.0.0.1:8001`), **Voice Station** cục bộ (`python -m voice_station`) và ứng dụng **`Companion Device`** trên điện thoại Android qua USB (`adb reverse`).

> **Mới — Hướng dẫn đầy đủ cho Home Node, Voice Station & Linux Appliance:** xem [docs/HOME_NODE_GUIDE.md](./HOME_NODE_GUIDE.md) để cài `[voice]` (ONNX Silero VAD không cần PyTorch, `sherpa-onnx` Zipformer tiếng Việt / `faster-whisper`, Piper TTS tiếng Việt), cấu hình tên đánh thức/Mic/Loa trong **Owner Console**, tối ưu CPU (`VOICE_STATION_CPU_THREADS=4`), chọn loa hội nghị có AEC cho barge-in, và triển khai Ubuntu/Debian bằng Docker Compose + `systemd` tại [deploy/home-node/](../deploy/home-node/README.md).

---

## 1. Yêu cầu môi trường (cài 1 lần)

1. **Python 3.13 + virtualenv `.venv`** tại thư mục gốc repo:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip.exe install -r requirements.txt
   ```
2. **Ollama** chạy trên `127.0.0.1:11434` kèm model chat (`ai-agent-llm`) và embedding (`bge-m3`).
3. **Docker Desktop** (chạy Home Assistant cục bộ).
4. **Flutter SDK + Android Platform Tools (`adb`)** (nếu build/chạy ứng dụng di động).
5. Điện thoại Android đã bật **Gỡ lỗi USB (USB Debugging)** và cắm cáp vào PC.

---

## 2. Cấu hình ban đầu (làm 1 lần)

### Bước 2.1 — Kiểm tra file `.env` của `Assistant Core`
Sao chép từ `.env.example` (nếu chưa có `.env`) và đảm bảo các giá trị cơ bản:
```env
LOCAL_LLM_BASE_URL="http://localhost:11434/v1"
LOCAL_EMBEDDING_MODEL_ID="bge-m3"
LOCAL_EMBEDDING_BASE_URL="http://127.0.0.1:11434/v1"
BACKEND_HOST="127.0.0.1"
BACKEND_PORT=8001
```
*(Nếu bạn chạy server embedding tách riêng ở cổng `11435`, giữ `LOCAL_EMBEDDING_BASE_URL="http://127.0.0.1:11435/v1"` và khởi chạy dịch vụ đó trước.)*

### Bước 2.2 — Tạo container Docker Home Assistant (nếu chưa có)
```powershell
docker volume create aegis_ha_test_config
docker run -d --name aegis-home-assistant --restart unless-stopped `
  -p 127.0.0.1:8123:8123 `
  -v aegis_ha_test_config:/config `
  ghcr.io/home-assistant/home-assistant:stable
```
Mở `http://127.0.0.1:8123`, hoàn tất tạo tài khoản lần đầu, sau đó vào **Hồ sơ (Profile) → Bảo mật → Mã truy cập dài hạn (Long-Lived Access Token)** để tạo `HA_ACCESS_TOKEN`.

### Bước 2.3 — Tạo file `.env.ha.local` (đã được `.gitignore` bỏ qua, tuyệt đối không commit)
```env
AEGIS_CORE_URL=http://127.0.0.1:8001
AEGIS_OWNER_TOKEN=<OWNER_API_KEY_CUA_BAN>
AEGIS_BRIDGE_ID=home_assistant
AEGIS_BRIDGE_HOST=127.0.0.1
AEGIS_BRIDGE_PORT=9120
AEGIS_BRIDGE_TOKEN=<CHUOI_BI_MAT_TU_DAT>
AEGIS_BRIDGE_WEBHOOK_SECRET=<CHUOI_BI_MAT_TU_DAT>
HA_BASE_URL=http://127.0.0.1:8123
HA_EVENT_SECRET=<CHUOI_BI_MAT_TU_DAT>
HA_ACCESS_TOKEN=<HA_LONG_LIVED_ACCESS_TOKEN>
```

---

## 3. Khởi chạy nhanh hàng ngày bằng 1 lệnh trên `cmd.exe` (Khuyến nghị)

Sử dụng wrapper [run_local.cmd](../scripts/run_local.cmd) (gọi [run_local.ps1](../scripts/run_local.ps1)) tại thư mục gốc repo — tự khởi chạy đầy đủ **Ollama (`11434` & `11435`)** → **Docker Home Assistant (`8123`, tự tạo container nếu chưa có)** → **HA Bridge (`9120`)** → **Docker SearXNG (`127.0.0.1:8888`, tự tạo container nếu chưa có)** → **Assistant Core (`8001`)** → **Voice Station** + nối Android USB:

```cmd
:: Cài đặt lần đầu (.venv, .[voice], tạo .env nếu thiếu, lưu biến Ollama 30m) + chạy trọn bộ
scripts\run_local.cmd setup

:: Khởi chạy trọn bộ Home Node + Android Companion
scripts\run_local.cmd

:: Chạy không có Voice Station (chế độ headless khi chưa cắm Mic/Loa)
scripts\run_local.cmd -SkipVoiceStation

:: Bỏ qua container Docker SearXNG (127.0.0.1:8888) nếu chưa bật Web Source cục bộ
scripts\run_local.cmd -SkipSearxng

:: Kiểm tra cấu hình, thứ tự phụ thuộc & thiết bị âm thanh mà không chạm vào tiến trình đang chạy
scripts\run_local.cmd dry-run

:: Khi có thay đổi code Flutter: build lại Release AOT APK, cài lên máy và mở app
scripts\run_local.cmd -BuildApk

:: Chỉ chạy Ollama + SearXNG + Assistant Core + Voice Station + Android (bỏ qua Docker HA & Bridge)
scripts\run_local.cmd -SkipBridge

:: Tắt Voice Station, Assistant Core, HA Bridge & Ollama khi xong việc
scripts\run_local.cmd stop

:: Tắt luôn cả các container Docker (aegis-home-assistant & aegis-searxng, giữ nguyên volume cấu hình)
scripts\run_local.cmd stop-all
```

Log chạy nền được ghi tại `data/logs/ollama_*.log`, `data/logs/ha_bridge.*.log`, `data/logs/assistant_core.*.log` và `data/logs/voice_station.*.log`.

### Chạy trên PC Windows sạch không cần mã nguồn (Windows Release Bundle & `deploy.cmd`)
Nếu muốn cài đặt trọn gói một lệnh trên PC Windows khác mà không cần `git clone` repo (hoặc chạy trực tiếp tại thư mục gốc repo):
1. Tải `aegis-home-node-windows-<version>.zip` từ **GitHub Releases** (hoặc tự đóng gói offline bằng `python scripts/build_release.py --target windows`) và giải nén vào thư mục tùy chọn.
2. Chạy trình triển khai một lệnh `deploy.cmd` ở thư mục gốc:
   ```cmd
   :: Xem trước kế hoạch triển khai không tạo tệp hay đụng Docker
   deploy.cmd dry-run

   :: Cài đặt mới hoặc chạy lại an toàn (kiểm tra Python/Ollama/Docker, tự sinh bí mật .env & .env.ha.local, nhập HA_ACCESS_TOKEN 1 lần, tải mô hình giọng nói tiếng Việt, cài dist\ai_agent-*.whl[voice], khởi chạy toàn bộ)
   deploy.cmd

   :: Nâng cấp (dừng daemon cũ, giữ nguyên .env/.env.ha.local/data/volume rồi cài lại & khởi chạy)
   deploy.cmd upgrade

   :: Dừng daemon cục bộ hoặc dừng cả container Docker
   deploy.cmd stop
   deploy.cmd stop-all
   ```
   Script tự cài đặt từ gói `dist\ai_agent-*.whl[voice]` đi kèm thay vì cài editable từ mã nguồn, đồng thời gắn `AEGIS_RUNTIME_DIR` qua `scripts\run_local.ps1` để **Assistant Core** tải đúng giao diện **Owner Console** (`ui/`) và `prompts/`.

---

## 4. Chạy thủ công từng bước (khi cần xem log trực tiếp trên từng terminal)

1. **Bật Docker Home Assistant**:
   ```powershell
   docker start aegis-home-assistant
   ```
2. **Terminal 1 — Chạy `Assistant Core` (`127.0.0.1:8001`)**:
   ```powershell
   .\.venv\Scripts\python.exe -m app.main
   ```
3. **Terminal 2 — Chạy Home Assistant `Device Bridge` (`127.0.0.1:9120`)** *(chạy sau khi Terminal 1 đã mở cổng 8001)*:
   ```powershell
   Get-Content .env.ha.local | ForEach-Object {
     if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
       [Environment]::SetEnvironmentVariable($matches[1], $matches[2].Trim(), 'Process')
     }
   }
   .\.venv\Scripts\python.exe -m bridges.home_assistant
   ```
4. **Terminal 3 — Nối USB `adb reverse` & mở (hoặc build mới) App Android**:
   ```powershell
   adb devices
   adb reverse tcp:8001 tcp:8001

   # (Chỉ cần chạy khi sửa code Flutter)
   cd aegis_companion
   flutter build apk --release --target-platform android-arm64
   adb install -r build\app\outputs\flutter-apk\app-release.apk
   cd ..

   # Mở app trên điện thoại
   adb shell am start -W -n vn.aegis.aegis_companion/.MainActivity
   ```
5. **Ghép nối lần đầu trên điện thoại** *(chỉ làm 1 lần, máy sẽ tự lưu vào Secure Vault)*:
   - Mở **Owner Console** tại `http://127.0.0.1:8001/owner` hoặc nhập thủ công trên app:
     - **Máy chủ**: `http://127.0.0.1:8001` (khi nối qua USB `adb reverse`)
     - **User**: `owner`
     - **Token**: `<OWNER_API_KEY_CUA_BAN>`
6. **Thêm thiết bị thật (`Device Onboarding`)**:
   - Trên màn hình **Trang chủ** hoặc **Cá nhân & Thiết bị**, bấm **"+ Thêm thiết bị"** để tự quét Wi-Fi LAN & Bluetooth LE xung quanh, hoặc tìm tích hợp thủ công.

---

## 5. Xử lý nhanh lỗi thường gặp

| Triệu chứng | Nguyên nhân & Cách khắc phục |
|---|---|
| App báo **"Assistant Core tạm thời ngoại tuyến"** dù PC đang chạy | Rút/cắm lại cáp USB làm mất `adb reverse`. Chạy lại `adb reverse tcp:8001 tcp:8001` hoặc chạy lại `.\scripts\run_local.ps1`. |
| `HA Bridge` báo `ConnectError` lúc khởi động | `Assistant Core` chưa mở cổng `8001` kịp. Đợi `8001` mở rồi chạy lại `bridges.home_assistant` (script `run_local.ps1` đã tự chờ sẵn). |
| Bấm **"+ Thêm thiết bị"** không thấy thiết bị Bluetooth | Kiểm tra Bluetooth trên điện thoại đã bật và đã cấp quyền *Thiết bị lân cận* (`BLUETOOTH_SCAN` / `BLUETOOTH_CONNECT`). Lưu ý: thiết bị BLE thuần cần cầu nối hỗ trợ Bluetooth (ví dụ custom bridge Python dùng `bleak` trên Windows hoặc Bluetooth Proxy). |
| Không tìm thấy `flutter` hoặc `adb` | Kiểm tra đã thêm thư mục `flutter\bin` và Android `platform-tools` vào biến môi trường `PATH` của Windows. |
