# Aegis Home Node — Linux Appliance Deployment Bundle

This directory packages the **Home Node** services for always-on Ubuntu/Debian hardware using prebuilt container images (no Git or Python source code required on the appliance host):

1. **Home Assistant** (`homeassistant`, `network_mode: host` for mDNS, Matter, and Bluetooth LE discovery)
2. **Home Assistant Device Bridge** (`ha-bridge`, published loopback-only on `127.0.0.1:9120` so host-networked Home Assistant can post `/ha/events` to `http://127.0.0.1:9120/ha/events`)
3. **SearXNG** (`searxng`, internal Docker network only — not exposed to LAN — serving private **Web Source** JSON search to **Assistant Core** at `http://searxng:8080` using `searxng/settings.yml` and `SEARXNG_SECRET`)
4. **Assistant Core** (`assistant-core`, port `8001` + **Owner Console** at `/ui/`)
5. **Voice Station** (`voice-station`, headless-safe in base `docker-compose.yml`; add `-f docker-compose.audio.yml` for `/dev/snd` ALSA + read-write PipeWire/PulseAudio socket passthrough)
6. Optional **Ollama** container (`--profile local-llm`) if you do not run Ollama directly on the host.

## Quick Start — One-Command Production Deploy (`deploy.sh`)

On a fresh Ubuntu 22.04/24.04 or Debian 12 host, unpack the Linux **Home Node** release archive and run:

```bash
sudo bash deploy.sh
```

`deploy.sh` installs Docker Engine + Compose v2 if missing, copies bundle assets to `/opt/aegis/deploy/home-node`, initializes `.env.home-node` (`chmod 600`) with random secrets (preserving existing secrets and volumes on re-runs), loads a sibling offline `*-images.tar` archive or pulls from GHCR, starts **Home Assistant** first to capture `HA_ACCESS_TOKEN` once, auto-detects `/dev/snd` audio hardware, provisions Ollama models (`qwen2.5:3b`, `bge-m3`, `ai-agent-llm`) and offline Vietnamese voice models, installs the matching `systemd` unit, and verifies stack health.

Common options:

```bash
# Preview the exact planned steps and Compose command with zero host changes
bash deploy.sh --dry-run

# Upgrade an existing install (preserves .env.home-node secrets & volumes)
sudo bash deploy.sh --upgrade

# Use host Ollama (http://host.docker.internal:11434/v1) instead of Docker Ollama
sudo bash deploy.sh --host-ollama

# Opt-in LAN-only UFW firewall (preserves SSH before enabling; allows LAN on 8001 & 8123 only)
sudo bash deploy.sh --configure-ufw
```

Other flags: `--audio`, `--headless`, `--skip-voice-models`, `--install-dir <path>`, `--non-interactive`.

## Manual Deployment Steps (Ubuntu 22.04 / 24.04 or Debian 12)

- Docker Engine + Docker Compose v2 plugin (`docker compose version`)
- Audio subsystem (PipeWire or PulseAudio) with your service user in the `audio` group (`sudo usermod -aG audio $USER`)
- Unpack this bundle to `/opt/aegis/deploy/home-node` (or adjust `WorkingDirectory` and env paths in `systemd/aegis-home-node.service`)

## 1. Configure Environment Secrets

```bash
cd /opt/aegis/deploy/home-node
cp .env.home-node.example .env.home-node
chmod 600 .env.home-node
```

Edit `.env.home-node` and replace every `<CHANGE_ME_...>` placeholder with strong random secrets (at least 16–32 chars). Set `AEGIS_IMAGE_REGISTRY` / `AEGIS_IMAGE_TAG` if using a pinned release tag or private registry, keep `VOICE_STATION_CPU_THREADS=4` on multi-core CPU-only mini-PCs (lower to `2` on dual-core hosts), and verify `AUDIO_UID=$(id -u)`.

> **Security Note:** `Assistant Core` refuses to bind `BACKEND_HOST=0.0.0.0` until an **Owner** token is configured (via `API_TOKENS=owner:...` in `.env.home-node` or `python -m app.security.reset_owner_key`).

## 2. Deploy Prebuilt Images (Online or Offline)

### Online (GHCR / Registry)

```bash
docker compose --env-file .env.home-node pull
# On Linux hosts WITH microphone/speaker (/dev/snd + PipeWire/PulseAudio):
docker compose --env-file .env.home-node -f docker-compose.yml -f docker-compose.audio.yml up -d
# On headless Linux hosts WITHOUT /dev/snd (degraded-no-audio mode):
docker compose --env-file .env.home-node up -d
```

### Offline / Air-Gapped Image Archive

Transfer the exported image `.tar` archive alongside the bundle and load it before starting Compose:

```bash
docker load -i aegis-home-node-linux-<version>-images.tar
docker compose --env-file .env.home-node -f docker-compose.yml -f docker-compose.audio.yml up -d
```

To also run Ollama inside Docker:

```bash
docker compose --env-file .env.home-node -f docker-compose.yml -f docker-compose.audio.yml --profile local-llm up -d
```

### Local Developer Source Builds (Repository Checkout Only)

Developers building images locally from the source repository can layer `docker-compose.build.yml`:

```bash
docker compose --env-file .env.home-node -f docker-compose.yml -f docker-compose.build.yml build
docker compose --env-file .env.home-node -f docker-compose.yml -f docker-compose.build.yml up -d
```

## 3. Place Offline Speech Models & Verify Health

Copy your offline Sherpa-ONNX Vietnamese Zipformer + `silero_vad.onnx` models into `sherpa/` and your Piper `.onnx` + `.onnx.json` voice pair into `piper/` inside the `aegis_voice_models` volume, then verify service health:

```bash
docker compose --env-file .env.home-node ps
docker compose --env-file .env.home-node exec voice-station python -m voice_station --check-config
docker compose --env-file .env.home-node exec voice-station python -m voice_station --list-devices
```

Open the **Owner Console** at `http://<home-node-lan-ip>:8001/ui/` → **Home Node & Giọng nói** to verify microphone/speaker detection, set your custom wake name, and test voice playback.

## 4. Enable Auto-Start & Power-Loss Recovery (systemd)

```bash
sudo cp /opt/aegis/deploy/home-node/systemd/aegis-home-node.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now aegis-home-node.service
sudo systemctl status aegis-home-node.service
```

After a crash or power outage, `systemd` and Docker's `restart: unless-stopped` policy bring all **Home Node** services back up in dependency order (`homeassistant` + `searxng` → `ha-bridge` → `assistant-core` → `voice-station`).
