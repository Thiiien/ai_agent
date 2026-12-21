#!/usr/bin/env bash
set -euo pipefail

# Aegis Home Node — One-Command Linux Production Deployer (Ubuntu 22.04/24.04 & Debian 12)
# Supports fresh installs, idempotent re-runs, --upgrade, --dry-run, offline archives, and opt-in UFW.

DEFAULT_INSTALL_DIR="/opt/aegis/deploy/home-node"
SERVICE_NAME="aegis-home-node.service"
SYSTEMD_UNIT_PATH="/etc/systemd/system/${SERVICE_NAME}"

SHERPA_DIR_NAME="sherpa-onnx-zipformer-vi-30M-int8-2026-02-09"
SHERPA_TARBALL="${SHERPA_DIR_NAME}.tar.bz2"
SHERPA_URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/${SHERPA_TARBALL}"
SILERO_VAD_URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
PIPER_VOICE="vi_VN-vais1000-medium"
PIPER_ONNX_URL="https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/vi/vi_VN/vais1000/medium/${PIPER_VOICE}.onnx"
PIPER_JSON_URL="https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/vi/vi_VN/vais1000/medium/${PIPER_VOICE}.onnx.json"

UPGRADE=0
DRY_RUN=0
AUDIO_MODE="auto"
HOST_OLLAMA=0
SKIP_VOICE_MODELS=0
CONFIGURE_UFW=0
INSTALL_DIR="${DEFAULT_INSTALL_DIR}"
NON_INTERACTIVE=0
TARGET_USER=""
TARGET_UID="1000"
TARGET_LLM_URL="http://ollama:11434/v1"

usage() {
  cat <<'EOF'
Usage: sudo bash deploy.sh [OPTIONS]

One-command production deployer for Aegis Home Node on Ubuntu/Debian Linux.

Options:
  --upgrade              Upgrade an existing installation (preserves .env.home-node secrets & volumes)
  --dry-run              Print the planned deployment steps and Compose command without changing the host
  --audio                Force Linux audio passthrough (-f docker-compose.audio.yml)
  --headless             Force headless mode (omit docker-compose.audio.yml)
  --host-ollama          Use host Ollama (http://host.docker.internal:11434/v1) instead of Docker Ollama
  --skip-voice-models    Skip copying/downloading offline Vietnamese voice models
  --configure-ufw        Opt-in LAN-only UFW firewall rules (preserves SSH before enabling)
  --install-dir <path>   Target deployment directory (default: /opt/aegis/deploy/home-node)
  --non-interactive      Never pause for interactive prompts (e.g. HA_ACCESS_TOKEN)
  -h, --help             Show this help message and exit
EOF
}

log() {
  printf '[aegis-deploy] %s\n' "$*"
}

warn() {
  printf '[aegis-deploy] WARNING: %s\n' "$*" >&2
}

die() {
  printf '[aegis-deploy] ERROR: %s\n' "$*" >&2
  exit 1
}

parse_args() {
  local saw_audio=0
  local saw_headless=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --upgrade)
        UPGRADE=1
        ;;
      --dry-run)
        DRY_RUN=1
        ;;
      --audio)
        saw_audio=1
        AUDIO_MODE="audio"
        ;;
      --headless)
        saw_headless=1
        AUDIO_MODE="headless"
        ;;
      --host-ollama)
        HOST_OLLAMA=1
        ;;
      --skip-voice-models)
        SKIP_VOICE_MODELS=1
        ;;
      --configure-ufw)
        CONFIGURE_UFW=1
        ;;
      --install-dir)
        shift
        if [[ $# -eq 0 || -z "${1:-}" ]]; then
          printf '[aegis-deploy] ERROR: --install-dir requires a non-empty path\n' >&2
          exit 2
        fi
        INSTALL_DIR="$1"
        ;;
      --install-dir=*)
        INSTALL_DIR="${1#*=}"
        if [[ -z "${INSTALL_DIR}" ]]; then
          printf '[aegis-deploy] ERROR: --install-dir requires a non-empty path\n' >&2
          exit 2
        fi
        ;;
      --non-interactive)
        NON_INTERACTIVE=1
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        printf '[aegis-deploy] ERROR: Unknown option: %s\n' "$1" >&2
        usage >&2
        exit 2
        ;;
    esac
    shift
  done

  if [[ "$saw_audio" -eq 1 && "$saw_headless" -eq 1 ]]; then
    printf '[aegis-deploy] ERROR: --audio and --headless cannot be combined\n' >&2
    exit 2
  fi
}

read_env_value() {
  local file="$1"
  local key="$2"
  if [[ ! -r "$file" ]]; then
    return 0
  fi
  AEGIS_K="$key" awk '
    BEGIN { k = ENVIRON["AEGIS_K"]; val = "" }
    /^[[:space:]]*#/ || /^[[:space:]]*$/ { next }
    {
      pos = index($0, "=")
      if (pos == 0) next
      lhs = substr($0, 1, pos - 1)
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", lhs)
      if (lhs == k) {
        rhs = substr($0, pos + 1)
        sub(/\r$/, "", rhs)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", rhs)
        if ((substr(rhs, 1, 1) == "\"" && substr(rhs, length(rhs), 1) == "\"") ||
            (substr(rhs, 1, 1) == "\047" && substr(rhs, length(rhs), 1) == "\047")) {
          rhs = substr(rhs, 2, length(rhs) - 2)
        }
        val = rhs
      }
    }
    END { printf "%s", val }
  ' "$file"
}

upsert_env_value() {
  local file="$1"
  local key="$2"
  local value="$3"
  local tmp_file="${file}.tmp.$$"

  (
    umask 077
    AEGIS_K="$key" AEGIS_V="$value" awk '
      BEGIN { k = ENVIRON["AEGIS_K"]; v = ENVIRON["AEGIS_V"]; found = 0 }
      {
        line = $0
        sub(/\r$/, "", line)
        pos = index(line, "=")
        if (pos > 0 && line !~ /^[[:space:]]*#/) {
          lhs = substr(line, 1, pos - 1)
          gsub(/^[[:space:]]+|[[:space:]]+$/, "", lhs)
          if (lhs == k) {
            print k "=" v
            found = 1
            next
          }
        }
        print line
      }
      END {
        if (!found) {
          print k "=" v
        }
      }
    ' "$file" > "$tmp_file"
    chmod 600 "$tmp_file"
  )
  mv "$tmp_file" "$file"
}

resolve_env_read_source() {
  if [[ "$DRY_RUN" -eq 1 && ! -f "${ENV_FILE}" ]]; then
    printf '%s' "${SCRIPT_DIR}/.env.home-node.example"
  else
    printf '%s' "${ENV_FILE}"
  fi
}

is_placeholder() {
  local val="${1:-}"
  [[ -z "$val" || "$val" == *"<CHANGE_ME_"* ]]
}

generate_secret() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 24
  else
    od -An -tx1 -N 24 /dev/urandom | tr -d ' \n'
    printf '\n'
  fi
}

detect_target_user_and_uid() {
  if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]] && id -u "${SUDO_USER}" >/dev/null 2>&1; then
    TARGET_USER="${SUDO_USER}"
    TARGET_UID="$(id -u "${SUDO_USER}")"
  elif [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
    TARGET_USER="$(id -un)"
    TARGET_UID="$(id -u)"
  else
    TARGET_USER=""
    TARGET_UID="1000"
  fi
}

detect_lan_ip() {
  local ip=""
  if command -v hostname >/dev/null 2>&1; then
    ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
  fi
  if [[ -z "$ip" ]] && command -v ip >/dev/null 2>&1; then
    ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}' || true)"
  fi
  printf '%s' "${ip:-127.0.0.1}"
}

detect_ssh_port() {
  local port=""
  if [[ -n "${SSH_CONNECTION:-}" ]]; then
    port="$(printf '%s' "${SSH_CONNECTION}" | awk '{print $4}' || true)"
    if [[ "$port" =~ ^[0-9]+$ ]] && (( port >= 1 && port <= 65535 )); then
      printf '%s' "$port"
      return 0
    fi
  fi

  local cfg
  for cfg in /etc/ssh/sshd_config.d/*.conf /etc/ssh/sshd_config; do
    if [[ -r "$cfg" ]]; then
      port="$(awk '
        /^[[:space:]]*#/ || /^[[:space:]]*$/ { next }
        tolower($1) == "port" && $2 ~ /^[0-9]+$/ { print $2; exit }
      ' "$cfg" 2>/dev/null || true)"
      if [[ "$port" =~ ^[0-9]+$ ]] && (( port >= 1 && port <= 65535 )); then
        printf '%s' "$port"
        return 0
      fi
    fi
  done

  printf '22'
}

find_offline_image_tar() {
  local parent_dir
  parent_dir="$(dirname "${SCRIPT_DIR}")"
  local dir candidate
  for dir in "${SCRIPT_DIR}" "${parent_dir}" "${INSTALL_DIR}"; do
    if [[ -d "$dir" ]]; then
      for candidate in "${dir}"/aegis-home-node-linux-*-images.tar; do
        if [[ -f "$candidate" ]]; then
          printf '%s' "$candidate"
          return 0
        fi
      done
    fi
  done
  return 0
}

find_offline_voice_models_dir() {
  local parent_dir
  parent_dir="$(dirname "${SCRIPT_DIR}")"
  local dir
  for dir in "${SCRIPT_DIR}/voice_models" "${parent_dir}/voice_models"; do
    if [[ -d "${dir}/sherpa" || -d "${dir}/piper" ]]; then
      printf '%s' "$dir"
      return 0
    fi
  done
  return 0
}

resolve_docker_bin_for_systemd() {
  if [[ -x /usr/bin/docker ]]; then
    printf '/usr/bin/docker'
  elif [[ -x /usr/local/bin/docker ]]; then
    printf '/usr/local/bin/docker'
  else
    printf '/usr/bin/docker'
  fi
}

render_systemd_unit() {
  local docker_bin
  docker_bin="$(resolve_docker_bin_for_systemd)"
  cat <<EOF
[Unit]
Description=Aegis Home Node Appliance Stack (Home Assistant, HA Bridge, Assistant Core, Voice Station)
Documentation=https://github.com/aegis/ai_agent
Requires=docker.service
After=docker.service network-online.target sound.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${INSTALL_DIR}
ExecStartPre=${docker_bin} compose --env-file ${INSTALL_DIR}/.env.home-node ${COMPOSE_ARGS_STR} config -q
ExecStart=${docker_bin} compose --env-file ${INSTALL_DIR}/.env.home-node ${COMPOSE_ARGS_STR} up --remove-orphans
ExecStop=${docker_bin} compose --env-file ${INSTALL_DIR}/.env.home-node ${COMPOSE_ARGS_STR} down
Restart=on-failure
RestartSec=10
TimeoutStartSec=180
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
EOF
}

compose_cmd() {
  (
    cd "${INSTALL_DIR}"
    docker compose --env-file "${ENV_FILE}" "${COMPOSE_ARGS[@]}" "$@"
  )
}

step_prerequisites() {
  log "[1/11] Checking Docker Engine, Compose v2, and user groups"
  local has_docker=0
  local has_compose=0
  if command -v docker >/dev/null 2>&1; then
    has_docker=1
    if [[ "$DRY_RUN" -ne 1 ]] && docker compose version >/dev/null 2>&1; then
      has_compose=1
    fi
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    if [[ "$has_docker" -eq 1 ]]; then
      log "  [dry-run] Docker CLI found on PATH; would verify 'docker compose version' (or install via https://get.docker.com)."
    else
      log "  [dry-run] Would install Docker Engine + Compose v2 via https://get.docker.com and enable docker.service."
    fi
    if [[ -n "${TARGET_USER}" ]]; then
      log "  [dry-run] Would ensure user '${TARGET_USER}' is in groups: docker, audio (AUDIO_UID=${TARGET_UID})."
    else
      log "  [dry-run] Running without non-root SUDO_USER; AUDIO_UID defaults to ${TARGET_UID}."
    fi
    return 0
  fi

  if ! command -v curl >/dev/null 2>&1; then
    if command -v apt-get >/dev/null 2>&1; then
      apt-get update -y
      apt-get install -y curl ca-certificates
    else
      die "curl is required for Docker installation, Home Assistant readiness checks, and voice model downloads."
    fi
  fi

  if [[ "$has_docker" -eq 0 || "$has_compose" -eq 0 ]]; then
    log "  Installing Docker Engine + Compose v2 from https://get.docker.com ..."
    curl -fsSL https://get.docker.com | sh
  fi

  if command -v systemctl >/dev/null 2>&1; then
    systemctl enable --now docker >/dev/null 2>&1 || true
  fi

  if ! docker compose version >/dev/null 2>&1; then
    die "Docker Compose v2 plugin ('docker compose') is not available after Docker installation."
  fi

  if [[ -n "${TARGET_USER}" ]]; then
    if getent group docker >/dev/null 2>&1; then
      usermod -aG docker "${TARGET_USER}" || warn "Could not add ${TARGET_USER} to docker group"
    fi
    if getent group audio >/dev/null 2>&1; then
      usermod -aG audio "${TARGET_USER}" || warn "Could not add ${TARGET_USER} to audio group"
    fi
    log "  Added '${TARGET_USER}' to docker and audio groups."
  fi
}

step_sync_bundle() {
  log "[2/11] Syncing bundle assets to ${INSTALL_DIR}"
  local required_file
  for required_file in docker-compose.yml .env.home-node.example searxng/settings.yml Modelfile.ai-agent; do
    if [[ ! -f "${SCRIPT_DIR}/${required_file}" ]]; then
      die "Missing required bundle asset '${required_file}' in ${SCRIPT_DIR}"
    fi
  done

  local norm_script norm_install
  norm_script="${SCRIPT_DIR%/}"
  norm_install="${INSTALL_DIR%/}"

  if [[ "$DRY_RUN" -eq 1 ]]; then
    if [[ "${norm_script}" == "${norm_install}" ]]; then
      log "  [dry-run] Already running from ${INSTALL_DIR}; no asset copy required."
    else
      log "  [dry-run] Would copy bundle assets from ${SCRIPT_DIR} to ${INSTALL_DIR} (never overwriting existing .env.home-node)."
    fi
    return 0
  fi

  if [[ "${norm_script}" == "${norm_install}" ]]; then
    log "  Running in place at ${INSTALL_DIR}."
    return 0
  fi

  mkdir -p "${INSTALL_DIR}/searxng" "${INSTALL_DIR}/systemd"
  local rel_asset
  for rel_asset in \
    docker-compose.yml \
    docker-compose.audio.yml \
    .env.home-node.example \
    searxng/settings.yml \
    Modelfile.ai-agent \
    systemd/aegis-home-node.service \
    README.md \
    deploy.sh; do
    if [[ -f "${SCRIPT_DIR}/${rel_asset}" ]]; then
      cp -f "${SCRIPT_DIR}/${rel_asset}" "${INSTALL_DIR}/${rel_asset}"
    fi
  done
  chmod 755 "${INSTALL_DIR}/deploy.sh"
  log "  Copied bundle assets to ${INSTALL_DIR} (existing .env.home-node untouched)."
}

step_init_env() {
  log "[3/11] Configuring environment & secrets (${ENV_FILE})"
  local template_file="${INSTALL_DIR}/.env.home-node.example"
  if [[ "$DRY_RUN" -eq 1 && ! -f "$template_file" ]]; then
    template_file="${SCRIPT_DIR}/.env.home-node.example"
  fi
  local template_tag
  template_tag="$(read_env_value "${template_file}" "AEGIS_IMAGE_TAG")"

  if [[ "$DRY_RUN" -eq 1 ]]; then
    if [[ -f "${ENV_FILE}" ]]; then
      log "  [dry-run] Existing ${ENV_FILE} found; would preserve existing secrets and enforce chmod 600."
    else
      log "  [dry-run] Would initialize ${ENV_FILE} from .env.home-node.example with chmod 600 and random secrets via openssl rand -hex 24."
    fi
    log "  [dry-run] Would ensure AUDIO_UID=${TARGET_UID}, LOCAL_LLM_BASE_URL=${TARGET_LLM_URL}, AEGIS_IMAGE_TAG=${template_tag:-latest} (upgrade=${UPGRADE})."
    return 0
  fi

  if [[ ! -f "${ENV_FILE}" ]]; then
    (
      umask 077
      cp "${template_file}" "${ENV_FILE}"
      chmod 600 "${ENV_FILE}"
    )
    log "  Created ${ENV_FILE} (mode 0600)."
  else
    chmod 600 "${ENV_FILE}"
    # Append any new keys from the template that are missing in the existing env file.
    while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
      raw_line="${raw_line%$'\r'}"
      [[ -z "$raw_line" || "$raw_line" =~ ^[[:space:]]*# || "$raw_line" != *=* ]] && continue
      local k="${raw_line%%=*}"
      k="${k#"${k%%[![:space:]]*}"}"
      k="${k%"${k##*[![:space:]]}"}"
      if ! grep -Eq "^[[:space:]]*${k}=" "${ENV_FILE}"; then
        printf '%s\n' "${raw_line}" >> "${ENV_FILE}"
      fi
    done < "${template_file}"
    chmod 600 "${ENV_FILE}"
    log "  Preserved existing ${ENV_FILE} (mode 0600)."
  fi

  # Generate matching Owner token for API_TOKENS and AEGIS_OWNER_TOKEN only when placeholder/empty.
  local cur_api_tokens cur_owner_token owner_secret
  cur_api_tokens="$(read_env_value "${ENV_FILE}" "API_TOKENS")"
  cur_owner_token="$(read_env_value "${ENV_FILE}" "AEGIS_OWNER_TOKEN")"
  owner_secret=""
  if ! is_placeholder "${cur_owner_token}"; then
    owner_secret="${cur_owner_token}"
  elif ! is_placeholder "${cur_api_tokens}" && [[ "${cur_api_tokens}" == owner:* ]]; then
    owner_secret="${cur_api_tokens#owner:}"
    owner_secret="${owner_secret%%,*}"
  else
    owner_secret="$(generate_secret)"
  fi

  if is_placeholder "${cur_api_tokens}"; then
    upsert_env_value "${ENV_FILE}" "API_TOKENS" "owner:${owner_secret}"
  fi
  if is_placeholder "${cur_owner_token}"; then
    upsert_env_value "${ENV_FILE}" "AEGIS_OWNER_TOKEN" "${owner_secret}"
  fi

  local secret_key cur_val
  for secret_key in \
    AEGIS_BRIDGE_TOKEN \
    AEGIS_BRIDGE_WEBHOOK_SECRET \
    HA_EVENT_SECRET \
    VOICE_STATION_TOKEN \
    SEARXNG_SECRET; do
    cur_val="$(read_env_value "${ENV_FILE}" "${secret_key}")"
    if is_placeholder "${cur_val}"; then
      upsert_env_value "${ENV_FILE}" "${secret_key}" "$(generate_secret)"
    fi
  done

  if [[ -n "${TARGET_USER}" ]]; then
    upsert_env_value "${ENV_FILE}" "AUDIO_UID" "${TARGET_UID}"
  fi

  local cur_llm_url
  cur_llm_url="$(read_env_value "${ENV_FILE}" "LOCAL_LLM_BASE_URL")"
  if [[ -z "${cur_llm_url}" || "${cur_llm_url}" == "http://host.docker.internal:11434/v1" || "${cur_llm_url}" == "http://ollama:11434/v1" ]]; then
    upsert_env_value "${ENV_FILE}" "LOCAL_LLM_BASE_URL" "${TARGET_LLM_URL}"
  fi

  local cur_tag
  cur_tag="$(read_env_value "${ENV_FILE}" "AEGIS_IMAGE_TAG")"
  if [[ "$UPGRADE" -eq 1 && -n "${template_tag}" && "${template_tag}" != "latest" ]]; then
    if [[ "${cur_tag}" != "${template_tag}" ]]; then
      upsert_env_value "${ENV_FILE}" "AEGIS_IMAGE_TAG" "${template_tag}"
      log "  Updated AEGIS_IMAGE_TAG: ${cur_tag:-<unset>} -> ${template_tag}"
    fi
  elif [[ -z "${cur_tag}" ]]; then
    upsert_env_value "${ENV_FILE}" "AEGIS_IMAGE_TAG" "${template_tag:-latest}"
  fi

  chmod 600 "${ENV_FILE}"
}

step_load_or_pull_images() {
  log "[4/11] Loading offline container images or pulling from GHCR"
  local offline_tar
  offline_tar="$(find_offline_image_tar)"

  if [[ "$DRY_RUN" -eq 1 ]]; then
    if [[ -n "${offline_tar}" ]]; then
      log "  [dry-run] Detected offline image archive: ${offline_tar}"
      log "  [dry-run] Would run: docker load -i ${offline_tar}"
    else
      log "  [dry-run] No offline image .tar archive found; would run: docker compose --env-file ${ENV_FILE} ${COMPOSE_ARGS_STR} pull"
    fi
    return 0
  fi

  if [[ -n "${offline_tar}" ]]; then
    log "  Loading offline image archive: ${offline_tar}"
    docker load -i "${offline_tar}"
    return 0
  fi

  log "  Pulling container images via Docker Compose ..."
  if ! compose_cmd pull; then
    warn "Failed to pull container images."
    warn "If GHCR images are private, authenticate first:"
    warn "  echo <GHCR_PAT> | docker login ghcr.io -u <github-username> --password-stdin"
    warn "Or place the offline archive (aegis-home-node-linux-*-images.tar) beside deploy.sh and re-run."
    exit 1
  fi
}

step_bootstrap_home_assistant() {
  log "[5/11] Bootstrapping Home Assistant & checking HA_ACCESS_TOKEN"
  local env_read_source
  env_read_source="$(resolve_env_read_source)"
  local cur_ha_token
  cur_ha_token="$(read_env_value "${env_read_source}" "HA_ACCESS_TOKEN")"

  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "  [dry-run] Would run: docker compose --env-file ${ENV_FILE} ${COMPOSE_ARGS_STR} up -d homeassistant"
    log "  [dry-run] Would wait for http://127.0.0.1:8123 to become reachable."
    if ! is_placeholder "${cur_ha_token}"; then
      log "  [dry-run] HA_ACCESS_TOKEN already configured; would skip interactive prompt."
    elif [[ "$NON_INTERACTIVE" -eq 1 ]]; then
      log "  [dry-run] --non-interactive active; would skip HA_ACCESS_TOKEN prompt."
    else
      log "  [dry-run] Would pause once to prompt for HA_ACCESS_TOKEN if still placeholder."
    fi
    return 0
  fi

  compose_cmd up -d homeassistant

  log "  Waiting for Home Assistant at http://127.0.0.1:8123 ..."
  local attempt=0
  local max_attempts=60
  while (( attempt < max_attempts )); do
    if curl -fsS --max-time 3 http://127.0.0.1:8123/manifest.json >/dev/null 2>&1 \
      || curl -fsS --max-time 3 http://127.0.0.1:8123 >/dev/null 2>&1; then
      log "  Home Assistant is reachable at http://127.0.0.1:8123."
      break
    fi
    attempt=$((attempt + 1))
    sleep 3
  done

  if (( attempt >= max_attempts )); then
    warn "Home Assistant did not respond within $((max_attempts * 3))s; continuing."
  fi

  if ! is_placeholder "${cur_ha_token}"; then
    log "  HA_ACCESS_TOKEN already configured; skipping prompt."
    return 0
  fi

  if [[ "$NON_INTERACTIVE" -eq 1 || ! -t 0 ]]; then
    warn "HA_ACCESS_TOKEN is not set and running non-interactively; update ${ENV_FILE} and re-run deploy.sh when ready."
    return 0
  fi

  local lan_ip
  lan_ip="$(detect_lan_ip)"
  printf '\n'
  log "  Open Home Assistant at http://${lan_ip}:8123, finish onboarding, then go to:"
  log "  Profile -> Security -> Long-Lived Access Tokens -> Create Token."
  local ha_token=""
  read -r -s -p "[aegis-deploy] Paste HA_ACCESS_TOKEN (or press Enter to skip for now): " ha_token
  printf '\n'
  ha_token="${ha_token%$'\r'}"
  ha_token="${ha_token#"${ha_token%%[![:space:]]*}"}"
  ha_token="${ha_token%"${ha_token##*[![:space:]]}"}"
  if [[ -n "${ha_token}" ]]; then
    upsert_env_value "${ENV_FILE}" "HA_ACCESS_TOKEN" "${ha_token}"
    log "  Saved HA_ACCESS_TOKEN to ${ENV_FILE}."
  else
    warn "Skipped HA_ACCESS_TOKEN for now; set it later in ${ENV_FILE} and re-run deploy.sh."
  fi
}

step_start_stack() {
  log "[6/11] Starting full Aegis Home Node stack"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "  [dry-run] Would run: docker compose --env-file ${ENV_FILE} ${COMPOSE_ARGS_STR} up -d --remove-orphans"
    return 0
  fi

  compose_cmd up -d --remove-orphans
}

step_provision_ollama_models() {
  log "[7/11] Provisioning Ollama models (qwen2.5:3b, bge-m3, ai-agent-llm)"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    if [[ "$HOST_OLLAMA" -eq 1 ]]; then
      log "  [dry-run] Mode: host-ollama. Would run: ollama pull qwen2.5:3b, ollama pull bge-m3, ollama create ai-agent-llm -f ${INSTALL_DIR}/Modelfile.ai-agent"
    else
      log "  [dry-run] Mode: docker-local-llm (aegis-ollama). Would run: docker exec aegis-ollama ollama pull qwen2.5:3b, bge-m3, and ollama create ai-agent-llm from Modelfile.ai-agent"
    fi
    return 0
  fi

  if [[ "$HOST_OLLAMA" -eq 1 ]]; then
    if ! command -v ollama >/dev/null 2>&1; then
      warn "Host 'ollama' CLI not found on PATH. Install Ollama (curl -fsSL https://ollama.com/install.sh | sh) then run:"
      warn "  ollama pull qwen2.5:3b && ollama pull bge-m3 && ollama create ai-agent-llm -f ${INSTALL_DIR}/Modelfile.ai-agent"
      return 0
    fi
    ollama pull qwen2.5:3b
    ollama pull bge-m3
    ollama create ai-agent-llm -f "${INSTALL_DIR}/Modelfile.ai-agent"
    return 0
  fi

  local wait_try=0
  while (( wait_try < 30 )); do
    if docker exec aegis-ollama ollama list >/dev/null 2>&1; then
      break
    fi
    wait_try=$((wait_try + 1))
    sleep 2
  done

  docker exec aegis-ollama ollama pull qwen2.5:3b
  docker exec aegis-ollama ollama pull bge-m3
  docker cp "${INSTALL_DIR}/Modelfile.ai-agent" aegis-ollama:/tmp/Modelfile.ai-agent
  docker exec aegis-ollama ollama create ai-agent-llm -f /tmp/Modelfile.ai-agent
}

step_provision_voice_models() {
  log "[8/11] Provisioning offline Vietnamese voice models (Sherpa-ONNX, Silero VAD, Piper)"
  if [[ "$SKIP_VOICE_MODELS" -eq 1 ]]; then
    log "  Skipping voice model provisioning (--skip-voice-models)."
    return 0
  fi

  local offline_voice_dir
  offline_voice_dir="$(find_offline_voice_models_dir)"

  if [[ "$DRY_RUN" -eq 1 ]]; then
    if [[ -n "${offline_voice_dir}" ]]; then
      log "  [dry-run] Detected offline voice_models directory: ${offline_voice_dir}"
      log "  [dry-run] Would copy offline sherpa/ and piper/ models into aegis_voice_models volume and restart voice-station."
    else
      log "  [dry-run] Would download ${SHERPA_TARBALL}, silero_vad.onnx, and ${PIPER_VOICE}.onnx(.json) into aegis_voice_models volume and restart voice-station."
    fi
    return 0
  fi

  local updated=0
  docker exec aegis-voice-station mkdir -p /app/data/voice_models/sherpa /app/data/voice_models/piper

  if [[ -n "${offline_voice_dir}" ]]; then
    log "  Copying offline voice models from ${offline_voice_dir} ..."
    if [[ -d "${offline_voice_dir}/sherpa" ]]; then
      docker cp "${offline_voice_dir}/sherpa/." aegis-voice-station:/app/data/voice_models/sherpa/
      updated=1
    fi
    if [[ -d "${offline_voice_dir}/piper" ]]; then
      docker cp "${offline_voice_dir}/piper/." aegis-voice-station:/app/data/voice_models/piper/
      updated=1
    fi
  fi

  local need_sherpa=0
  local need_vad=0
  local need_piper=0
  docker exec aegis-voice-station test -f "/app/data/voice_models/sherpa/${SHERPA_DIR_NAME}/tokens.txt" || need_sherpa=1
  docker exec aegis-voice-station test -f "/app/data/voice_models/sherpa/silero_vad.onnx" || need_vad=1
  if ! docker exec aegis-voice-station test -f "/app/data/voice_models/piper/${PIPER_VOICE}.onnx" \
    || ! docker exec aegis-voice-station test -f "/app/data/voice_models/piper/${PIPER_VOICE}.onnx.json"; then
    need_piper=1
  fi

  if (( need_sherpa == 1 || need_vad == 1 || need_piper == 1 )); then
    local stage_dir
    stage_dir="$(mktemp -d -t aegis-voice-models.XXXXXX)"
    # shellcheck disable=SC2064
    trap "rm -rf '${stage_dir}'" RETURN

    if [[ "$need_sherpa" -eq 1 ]]; then
      if ! command -v bzip2 >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
        apt-get update -y
        apt-get install -y bzip2
      fi
      log "  Downloading ${SHERPA_TARBALL} ..."
      curl -fL --retry 3 --retry-delay 2 -o "${stage_dir}/${SHERPA_TARBALL}" "${SHERPA_URL}"
      tar -xjf "${stage_dir}/${SHERPA_TARBALL}" -C "${stage_dir}"
      docker cp "${stage_dir}/${SHERPA_DIR_NAME}" aegis-voice-station:/app/data/voice_models/sherpa/
      updated=1
    fi

    if [[ "$need_vad" -eq 1 ]]; then
      log "  Downloading silero_vad.onnx ..."
      curl -fL --retry 3 --retry-delay 2 -o "${stage_dir}/silero_vad.onnx" "${SILERO_VAD_URL}"
      docker cp "${stage_dir}/silero_vad.onnx" aegis-voice-station:/app/data/voice_models/sherpa/silero_vad.onnx
      updated=1
    fi

    if [[ "$need_piper" -eq 1 ]]; then
      log "  Downloading Piper Vietnamese voice (${PIPER_VOICE}) ..."
      curl -fL --retry 3 --retry-delay 2 -o "${stage_dir}/${PIPER_VOICE}.onnx" "${PIPER_ONNX_URL}"
      curl -fL --retry 3 --retry-delay 2 -o "${stage_dir}/${PIPER_VOICE}.onnx.json" "${PIPER_JSON_URL}"
      docker cp "${stage_dir}/${PIPER_VOICE}.onnx" "aegis-voice-station:/app/data/voice_models/piper/${PIPER_VOICE}.onnx"
      docker cp "${stage_dir}/${PIPER_VOICE}.onnx.json" "aegis-voice-station:/app/data/voice_models/piper/${PIPER_VOICE}.onnx.json"
      updated=1
    fi

    rm -rf "${stage_dir}"
    trap - RETURN
  else
    log "  Voice models already present in aegis_voice_models volume."
  fi

  if [[ "$updated" -eq 1 ]]; then
    log "  Restarting voice-station to pick up voice models ..."
    compose_cmd restart voice-station
  fi
}

step_install_systemd() {
  log "[9/11] Installing systemd service (${SYSTEMD_UNIT_PATH})"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "  [dry-run] Would write ${SYSTEMD_UNIT_PATH} with WorkingDirectory=${INSTALL_DIR} and Compose args: ${COMPOSE_ARGS_STR}"
    log "  [dry-run] Would run: systemctl daemon-reload && systemctl enable ${SERVICE_NAME}"
    if [[ "$UPGRADE" -eq 1 ]]; then
      log "  [dry-run] Upgrade mode: if ${SERVICE_NAME} is active, would run: systemctl restart ${SERVICE_NAME}"
    fi
    return 0
  fi

  mkdir -p "$(dirname "${SYSTEMD_UNIT_PATH}")"
  local tmp_unit="${SYSTEMD_UNIT_PATH}.tmp.$$"
  local unit_changed=0
  render_systemd_unit > "${tmp_unit}"
  chmod 644 "${tmp_unit}"
  if [[ ! -f "${SYSTEMD_UNIT_PATH}" ]] || ! cmp -s "${tmp_unit}" "${SYSTEMD_UNIT_PATH}"; then
    unit_changed=1
  fi
  mv "${tmp_unit}" "${SYSTEMD_UNIT_PATH}"

  if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload
    systemctl enable "${SERVICE_NAME}"
    if (( UPGRADE == 1 || unit_changed == 1 )) && systemctl is-active --quiet "${SERVICE_NAME}"; then
      log "  Restarting active ${SERVICE_NAME} to apply updated Compose configuration ..."
      systemctl restart "${SERVICE_NAME}"
    fi
    log "  Enabled ${SERVICE_NAME} for automatic boot & power-loss recovery."
  else
    warn "systemctl not found; wrote ${SYSTEMD_UNIT_PATH} without enabling."
  fi
}

install_ufw_docker_lan_rules() {
  local backend_port="$1"
  local rules_file="${2:-/etc/ufw/after.rules}"
  local tmp_file="${rules_file}.tmp.$$"

  mkdir -p "$(dirname "${rules_file}")"
  if [[ -f "${rules_file}" ]]; then
    awk '
      /^# BEGIN AEGIS-DOCKER-LAN$/ { skip = 1; next }
      /^# END AEGIS-DOCKER-LAN$/ { skip = 0; next }
      !skip { print }
    ' "${rules_file}" > "${tmp_file}"
  else
    : > "${tmp_file}"
  fi

  cat >> "${tmp_file}" <<EOF
# BEGIN AEGIS-DOCKER-LAN
*filter
:DOCKER-USER - [0:0]
-F DOCKER-USER
-A DOCKER-USER -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
-A DOCKER-USER -p tcp --dport ${backend_port} -s 127.0.0.0/8 -j RETURN
-A DOCKER-USER -p tcp --dport ${backend_port} -s 10.0.0.0/8 -j RETURN
-A DOCKER-USER -p tcp --dport ${backend_port} -s 172.16.0.0/12 -j RETURN
-A DOCKER-USER -p tcp --dport ${backend_port} -s 192.168.0.0/16 -j RETURN
-A DOCKER-USER -p tcp --dport ${backend_port} -j DROP
-A DOCKER-USER -j RETURN
COMMIT
# END AEGIS-DOCKER-LAN
EOF
  chmod 640 "${tmp_file}" 2>/dev/null || chmod 644 "${tmp_file}"
  mv "${tmp_file}" "${rules_file}"
}

step_configure_ufw() {
  log "[10/11] Firewall configuration (UFW)"
  if [[ "$CONFIGURE_UFW" -ne 1 ]]; then
    log "  Skipping UFW configuration (pass --configure-ufw to enable LAN-only rules)."
    return 0
  fi

  local ssh_port
  ssh_port="$(detect_ssh_port)"
  local env_read_source
  env_read_source="$(resolve_env_read_source)"
  local backend_port
  backend_port="$(read_env_value "${env_read_source}" "BACKEND_PORT")"
  backend_port="${backend_port:-8001}"

  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "  [dry-run] Detected SSH port: ${ssh_port}"
    log "  [dry-run] Would run: ufw default deny incoming && ufw default allow outgoing"
    log "  [dry-run] Would allow SSH BEFORE enabling UFW: ufw allow ${ssh_port}/tcp comment 'Aegis SSH'"
    log "  [dry-run] Would allow LAN CIDRs (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16) on ${backend_port}/tcp and 8123/tcp"
    log "  [dry-run] Would install idempotent DOCKER-USER LAN filter block (# BEGIN AEGIS-DOCKER-LAN) in /etc/ufw/after.rules for ${backend_port}/tcp (allow 127.0.0.0/8, LAN CIDRs, established/related; drop non-LAN)"
    log "  [dry-run] Internal ports remain closed to LAN: 9120, 11434, 11435, 8888"
    log "  [dry-run] Would run: ufw --force enable && ufw reload"
    return 0
  fi

  if ! command -v ufw >/dev/null 2>&1; then
    if command -v apt-get >/dev/null 2>&1; then
      apt-get update -y
      apt-get install -y ufw
    else
      die "ufw is not installed and apt-get is unavailable."
    fi
  fi

  ufw default deny incoming
  ufw default allow outgoing
  # Always allow SSH BEFORE enabling UFW so remote operators are never locked out.
  ufw allow "${ssh_port}/tcp" comment "Aegis SSH"
  local cidr
  for cidr in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16; do
    ufw allow from "${cidr}" to any port "${backend_port}" proto tcp comment "Aegis Assistant Core LAN"
    ufw allow from "${cidr}" to any port 8123 proto tcp comment "Aegis Home Assistant LAN"
  done
  install_ufw_docker_lan_rules "${backend_port}" /etc/ufw/after.rules
  ufw --force enable
  ufw reload
  log "  UFW enabled with DOCKER-USER LAN filter (SSH ${ssh_port}/tcp allowed; LAN-only ${backend_port}/tcp & 8123/tcp; internal ports 9120/11434/11435/8888 blocked)."
}

step_verify_health() {
  log "[11/11] Verifying stack health"
  local env_read_source
  env_read_source="$(resolve_env_read_source)"
  local backend_port lan_ip
  backend_port="$(read_env_value "${env_read_source}" "BACKEND_PORT")"
  backend_port="${backend_port:-8001}"
  lan_ip="$(detect_lan_ip)"

  local required_containers=(
    aegis-home-assistant
    aegis-searxng
    aegis-ha-bridge
    aegis-assistant-core
    aegis-voice-station
  )
  if [[ "$HOST_OLLAMA" -eq 0 ]]; then
    required_containers+=(aegis-ollama)
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "  [dry-run] Would run: docker compose --env-file ${ENV_FILE} ${COMPOSE_ARGS_STR} ps"
    log "  [dry-run] Would inspect required containers for running+healthy state: ${required_containers[*]}"
    log "  [dry-run] Would run: docker compose --env-file ${ENV_FILE} ${COMPOSE_ARGS_STR} exec -T voice-station python -m voice_station --check-config"
    log "  [dry-run] Owner Console URL: http://${lan_ip}:${backend_port}/ui/"
    return 0
  fi

  compose_cmd ps

  local timeout_sec=120
  local interval_sec=3
  local elapsed=0
  local pending_list=()
  while true; do
    pending_list=()
    local c state
    for c in "${required_containers[@]}"; do
      state="$(docker inspect -f '{{.State.Status}}:{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$c" 2>/dev/null || printf 'missing:none')"
      if [[ "$state" != "running:healthy" ]]; then
        pending_list+=("${c}(${state})")
      fi
    done

    if [[ "${#pending_list[@]}" -eq 0 ]]; then
      log "  All required containers are running and healthy: ${required_containers[*]}"
      break
    fi

    if (( elapsed >= timeout_sec )); then
      die "Required containers failed health check after ${timeout_sec}s: ${pending_list[*]}"
    fi

    sleep "${interval_sec}"
    elapsed=$((elapsed + interval_sec))
  done

  if ! compose_cmd exec -T voice-station python -m voice_station --check-config; then
    die "voice-station --check-config failed"
  fi

  printf '\n'
  log "Deployment complete."
  log "Owner Console:  http://${lan_ip}:${backend_port}/ui/"
  log "Home Assistant: http://${lan_ip}:8123"
}

main() {
  parse_args "$@"

  SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
  ENV_FILE="${INSTALL_DIR}/.env.home-node"

  if [[ "$DRY_RUN" -ne 1 && "${EUID:-$(id -u)}" -ne 0 ]]; then
    die "Please run with root privileges: sudo bash $0 $*"
  fi

  detect_target_user_and_uid

  local audio_enabled=0
  local audio_reason=""
  case "${AUDIO_MODE}" in
    audio)
      audio_enabled=1
      audio_reason="forced via --audio"
      ;;
    headless)
      audio_enabled=0
      audio_reason="forced via --headless"
      ;;
    auto)
      if [[ -e /dev/snd ]]; then
        audio_enabled=1
        audio_reason="auto-detected /dev/snd"
      else
        audio_enabled=0
        audio_reason="no /dev/snd detected (headless)"
      fi
      ;;
  esac

  COMPOSE_ARGS=(-f docker-compose.yml)
  if [[ "$audio_enabled" -eq 1 ]]; then
    COMPOSE_ARGS+=(-f docker-compose.audio.yml)
  fi
  if [[ "$HOST_OLLAMA" -eq 0 ]]; then
    COMPOSE_ARGS+=(--profile local-llm)
    TARGET_LLM_URL="http://ollama:11434/v1"
  else
    TARGET_LLM_URL="http://host.docker.internal:11434/v1"
  fi
  COMPOSE_ARGS_STR="${COMPOSE_ARGS[*]}"

  local mode_label="fresh-install"
  [[ "$UPGRADE" -eq 1 ]] && mode_label="upgrade"
  local ollama_label="docker-local-llm"
  [[ "$HOST_OLLAMA" -eq 1 ]] && ollama_label="host-ollama"

  log "Aegis Home Node Linux Deployer (mode=${mode_label}, dry_run=${DRY_RUN}, audio=${audio_enabled} [${audio_reason}], ollama=${ollama_label})"
  log "Planned Compose command: docker compose --env-file ${ENV_FILE} ${COMPOSE_ARGS_STR} up -d --remove-orphans"

  step_prerequisites
  step_sync_bundle
  step_init_env
  step_load_or_pull_images
  step_bootstrap_home_assistant
  step_start_stack
  step_provision_ollama_models
  step_provision_voice_models
  step_install_systemd
  step_configure_ufw
  step_verify_health
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
