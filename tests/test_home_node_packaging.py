from __future__ import annotations

import asyncio
import configparser
import json
import os
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

from bridges.sdk.bridge import AegisDeviceBridge

REPO_ROOT = Path(__file__).resolve().parent.parent
DEPLOY_DIR = REPO_ROOT / "deploy" / "home-node"
COMPOSE_PATH = DEPLOY_DIR / "docker-compose.yml"
COMPOSE_BUILD_PATH = DEPLOY_DIR / "docker-compose.build.yml"
COMPOSE_AUDIO_PATH = DEPLOY_DIR / "docker-compose.audio.yml"
SEARXNG_SETTINGS_PATH = DEPLOY_DIR / "searxng" / "settings.yml"
ENV_EXAMPLE_PATH = DEPLOY_DIR / ".env.home-node.example"
DOCKERFILE_PATH = DEPLOY_DIR / "Dockerfile"
SYSTEMD_UNIT_PATH = DEPLOY_DIR / "systemd" / "aegis-home-node.service"
DEPLOY_README_PATH = DEPLOY_DIR / "README.md"
DEPLOY_SCRIPT_PATH = DEPLOY_DIR / "deploy.sh"
LAUNCHER_PATH = REPO_ROOT / "scripts" / "run_local.ps1"
LAUNCHER_CMD_PATH = REPO_ROOT / "scripts" / "run_local.cmd"
WIN_DEPLOY_CMD_PATH = REPO_ROOT / "deploy.cmd"
WIN_DEPLOY_PS1_PATH = REPO_ROOT / "scripts" / "deploy_windows.ps1"
HOME_NODE_GUIDE_PATH = REPO_ROOT / "docs" / "HOME_NODE_GUIDE.md"
LOCAL_RUN_GUIDE_PATH = REPO_ROOT / "docs" / "LOCAL_RUN_GUIDE.md"
MODELFILE_PATH = REPO_ROOT / "Modelfile.ai-agent"
BUILD_RELEASE_SCRIPT = REPO_ROOT / "scripts" / "build_release.py"
RELEASE_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "release-home-node.yml"


def _parse_env_template(path: Path) -> dict[str, str]:
    env_keys: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env_keys[k.strip()] = v.strip().strip('"').strip("'")
    return env_keys


def _normalize_depends_on(raw: Any) -> dict[str, dict[str, Any]]:
    if isinstance(raw, dict):
        return {str(k): (v if isinstance(v, dict) else {}) for k, v in raw.items()}
    if isinstance(raw, list):
        return {str(item): {} for item in raw}
    return {}


def _load_build_release_module() -> Any:
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_release", BUILD_RELEASE_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _assert_compose_service_images(services: dict[str, Any], registry: str, tag: str) -> None:
    expected = {
        "ha-bridge": f"{registry}/aegis-home-node-runtime:{tag}",
        "assistant-core": f"{registry}/aegis-home-node-runtime:{tag}",
        "voice-station": f"{registry}/aegis-home-node-voice:{tag}",
    }
    for svc, expected_img in expected.items():
        actual = (services.get(svc) or {}).get("image")
        assert actual == expected_img, f"Service '{svc}' image must be '{expected_img}', got '{actual}'"


def _assert_sourceless_entries(rel_entries: set[str], label: str) -> None:
    for rel in rel_entries:
        parts = rel.split("/")
        name = parts[-1]
        assert not rel.endswith(".py"), f"[{label}] Source file leaked into bundle: {rel}"
        assert name.lower() != "pyproject.toml", f"[{label}] pyproject.toml leaked into bundle: {rel}"
        assert ".git" not in parts, f"[{label}] Git file leaked into bundle: {rel}"
        assert "data" not in parts, f"[{label}] Runtime data leaked into bundle: {rel}"
        assert name not in {"Dockerfile", "docker-compose.build.yml", ".env", ".env.home-node", ".env.ha.local"}, (
            f"[{label}] Forbidden file leaked into bundle: {rel}"
        )


def test_searxng_settings_config_enables_json_curated_engines_and_no_static_secret() -> None:
    assert SEARXNG_SETTINGS_PATH.is_file(), f"Missing SearXNG settings: {SEARXNG_SETTINGS_PATH}"

    raw_text = SEARXNG_SETTINGS_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(raw_text)
    assert isinstance(data, dict)

    defaults = data.get("use_default_settings")
    assert isinstance(defaults, dict), "settings.yml must use use_default_settings mapping"
    engines_cfg = defaults.get("engines")
    assert isinstance(engines_cfg, dict)
    keep_only = engines_cfg.get("keep_only")
    assert keep_only == ["google", "bing", "duckduckgo", "wikipedia", "github"]

    search_cfg = data.get("search")
    assert isinstance(search_cfg, dict)
    formats = search_cfg.get("formats")
    assert isinstance(formats, list)
    assert "html" in formats and "json" in formats

    server_cfg = data.get("server")
    assert isinstance(server_cfg, dict)
    assert server_cfg.get("limiter") is False
    assert server_cfg.get("image_proxy") is False
    assert "secret_key" not in server_cfg, "secret_key must come from SEARXNG_SECRET env, not hardcoded"


def test_linux_compose_structure_dependency_order_and_hardware_passthrough() -> None:
    assert COMPOSE_PATH.is_file(), f"Missing Linux Compose blueprint: {COMPOSE_PATH}"
    assert DOCKERFILE_PATH.is_file(), f"Missing Home Node Dockerfile: {DOCKERFILE_PATH}"
    assert DEPLOY_README_PATH.is_file(), f"Missing deploy README: {DEPLOY_README_PATH}"

    data = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    services = data.get("services")
    assert isinstance(services, dict)

    required_services = ("homeassistant", "searxng", "ha-bridge", "assistant-core", "voice-station")
    for svc in required_services:
        assert svc in services, f"Missing service '{svc}' in docker-compose.yml"
        cfg = services[svc]
        assert cfg.get("restart") == "unless-stopped", f"Service '{svc}' must set restart: unless-stopped"
        assert "healthcheck" in cfg and isinstance(cfg["healthcheck"], dict), (
            f"Service '{svc}' must define a healthcheck"
        )
        assert cfg["healthcheck"].get("test"), f"Service '{svc}' healthcheck must define test"

    # Dependency ordering: Home Assistant -> HA Bridge -> Assistant Core -> Voice Station
    bridge_deps = _normalize_depends_on(services["ha-bridge"].get("depends_on"))
    assert "homeassistant" in bridge_deps
    assert bridge_deps["homeassistant"].get("condition") == "service_healthy"

    core_deps = _normalize_depends_on(services["assistant-core"].get("depends_on"))
    assert "ha-bridge" in core_deps
    assert core_deps["ha-bridge"].get("condition") == "service_healthy"
    assert "searxng" in core_deps
    assert core_deps["searxng"].get("condition") == "service_healthy"

    # SearXNG is internal-only (never published to LAN), mounts settings.yml read-only, and loads SEARXNG_SECRET via env_file
    searxng_cfg = services["searxng"]
    assert not searxng_cfg.get("ports"), "searxng must remain internal-only without host ports"
    searxng_volumes = [str(v) for v in (searxng_cfg.get("volumes") or [])]
    assert "./searxng/settings.yml:/etc/searxng/settings.yml:ro" in searxng_volumes
    searxng_env_files = searxng_cfg.get("env_file") or []
    assert isinstance(searxng_env_files, list) and any(
        isinstance(entry, dict)
        and entry.get("path") == "${HOME_NODE_ENV_FILE:-.env.home-node}"
        and entry.get("required") is False
        for entry in searxng_env_files
    ), "searxng must declare optional HOME_NODE_ENV_FILE env_file matching other Home Node services"
    searxng_env = searxng_cfg.get("environment") or {}
    if isinstance(searxng_env, dict):
        assert "SEARXNG_SECRET" not in searxng_env, (
            "searxng environment must not overwrite env_file SEARXNG_SECRET with an empty default"
        )

    vs_deps = _normalize_depends_on(services["voice-station"].get("depends_on"))
    assert "assistant-core" in vs_deps
    assert vs_deps["assistant-core"].get("condition") == "service_healthy"

    # Home Assistant requires host networking for mDNS / Bluetooth LE discovery
    assert services["homeassistant"].get("network_mode") == "host"

    # HA Bridge publishes loopback-only 127.0.0.1:9120 so host-networked Home Assistant can POST /ha/events
    bridge_ports = [str(p) for p in (services["ha-bridge"].get("ports") or [])]
    assert any("127.0.0.1:" in p and "9120" in p for p in bridge_ports), (
        "ha-bridge must publish loopback-only 127.0.0.1:9120 for Home Assistant webhook events"
    )

    # Base docker-compose.yml must be headless-safe (no hard /dev/snd device requirement)
    base_vs_devices = [str(d) for d in (services["voice-station"].get("devices") or [])]
    assert not any("/dev/snd" in d for d in base_vs_devices), (
        "base docker-compose.yml must omit /dev/snd so headless Linux hosts start cleanly"
    )
    vs_volumes = [str(v) for v in (services["voice-station"].get("volumes") or [])]
    assert any("voice_models" in v for v in vs_volumes), (
        "voice-station must persist voice models volume"
    )

    # Ollama local-llm profile keeps models warm in RAM (30m default) and enables CPU-friendly tuning
    ollama_env = services["ollama"].get("environment") or {}
    assert ollama_env.get("OLLAMA_KEEP_ALIVE") == "${OLLAMA_KEEP_ALIVE:-30m}"
    assert ollama_env.get("OLLAMA_FLASH_ATTENTION") == "${OLLAMA_FLASH_ATTENTION:-1}"
    assert ollama_env.get("OLLAMA_NUM_PARALLEL") == "${OLLAMA_NUM_PARALLEL:-2}"

    core_env = services["assistant-core"].get("environment") or {}
    assert core_env.get("LOCAL_LLM_KEEP_ALIVE") == "${LOCAL_LLM_KEEP_ALIVE:-30m}"
    assert core_env.get("SEARXNG_BASE_URL") == "${SEARXNG_BASE_URL:-http://searxng:8080}"
    assert core_env.get("WEB_SEARCH_HTML_URL") == "${WEB_SEARCH_HTML_URL:-}"

    # Dedicated Linux audio overlay passes through /dev/snd and read-write PulseAudio/PipeWire socket
    assert COMPOSE_AUDIO_PATH.is_file(), f"Missing Linux audio Compose overlay: {COMPOSE_AUDIO_PATH}"
    audio_data = yaml.safe_load(COMPOSE_AUDIO_PATH.read_text(encoding="utf-8"))
    assert isinstance(audio_data, dict)
    audio_vs = (audio_data.get("services") or {}).get("voice-station") or {}
    audio_devices = [str(d) for d in (audio_vs.get("devices") or [])]
    assert any("/dev/snd" in d for d in audio_devices), (
        "docker-compose.audio.yml must pass through /dev/snd for voice-station"
    )
    audio_volumes = [str(v) for v in (audio_vs.get("volumes") or [])]
    pulse_mounts = [v for v in audio_volumes if "pulse" in v]
    assert pulse_mounts, "docker-compose.audio.yml must mount PulseAudio/PipeWire runtime socket"
    assert all(not v.endswith(":ro") for v in pulse_mounts), (
        "PulseAudio/PipeWire socket mount must be read-write (not :ro)"
    )

    deploy_readme = DEPLOY_README_PATH.read_text(encoding="utf-8")
    assert "docker-compose.audio.yml" in deploy_readme
    assert "docker-compose.build.yml" in deploy_readme
    assert "pull" in deploy_readme
    assert "docker load -i" in deploy_readme
    assert "127.0.0.1:9120/ha/events" in deploy_readme
    assert "http://searxng:8080" in deploy_readme
    assert "searxng/settings.yml" in deploy_readme
    for deploy_snippet in ("sudo bash deploy.sh", "--dry-run", "--upgrade", "--host-ollama", "--configure-ufw"):
        assert deploy_snippet in deploy_readme, f"deploy/home-node/README.md must document '{deploy_snippet}'"

    # Named volumes must be declared
    volumes = data.get("volumes")
    assert isinstance(volumes, dict) and len(volumes) >= 2

    # Base docker-compose.yml must be sourceless: prebuilt configurable images, no build: blocks, no ../.. or Dockerfile
    compose_raw = COMPOSE_PATH.read_text(encoding="utf-8")
    assert "../.." not in compose_raw, "base docker-compose.yml must not reference parent repository paths (../..)"
    assert "Dockerfile" not in compose_raw, "base docker-compose.yml must not reference Dockerfile"

    expected_image_templates = {
        "ha-bridge": "${AEGIS_IMAGE_REGISTRY:-ghcr.io/thiiien}/aegis-home-node-runtime:${AEGIS_IMAGE_TAG:-latest}",
        "assistant-core": "${AEGIS_IMAGE_REGISTRY:-ghcr.io/thiiien}/aegis-home-node-runtime:${AEGIS_IMAGE_TAG:-latest}",
        "voice-station": "${AEGIS_IMAGE_REGISTRY:-ghcr.io/thiiien}/aegis-home-node-voice:${AEGIS_IMAGE_TAG:-latest}",
    }
    for svc, expected_img in expected_image_templates.items():
        assert "build" not in services[svc], f"base docker-compose.yml service '{svc}' must not define build:"
        assert services[svc].get("image") == expected_img, (
            f"Service '{svc}' image must be '{expected_img}', got '{services[svc].get('image')}'"
        )

    # Developer/CI build overlay defines build targets matching deploy/home-node/Dockerfile
    assert COMPOSE_BUILD_PATH.is_file(), f"Missing dev/CI Compose build overlay: {COMPOSE_BUILD_PATH}"
    build_data = yaml.safe_load(COMPOSE_BUILD_PATH.read_text(encoding="utf-8"))
    assert isinstance(build_data, dict)
    build_services = build_data.get("services")
    assert isinstance(build_services, dict)
    dockerfile_text = DOCKERFILE_PATH.read_text(encoding="utf-8")
    expected_build_targets = {
        "ha-bridge": "runtime",
        "assistant-core": "runtime",
        "voice-station": "voice-station",
    }
    for svc, expected_target in expected_build_targets.items():
        assert svc in build_services, f"docker-compose.build.yml missing service '{svc}'"
        build_cfg = build_services[svc].get("build")
        assert isinstance(build_cfg, dict), f"docker-compose.build.yml service '{svc}' must define build mapping"
        assert build_cfg.get("context") == "../.."
        assert build_cfg.get("dockerfile") == "deploy/home-node/Dockerfile"
        assert build_cfg.get("target") == expected_target
        assert f"AS {expected_target}" in dockerfile_text or f"as {expected_target}" in dockerfile_text, (
            f"Dockerfile missing build target '{expected_target}' referenced by service '{svc}'"
        )

    docker_cli = shutil.which("docker")
    if docker_cli:
        for base_args in (
            ["--env-file", str(ENV_EXAMPLE_PATH), "-f", str(COMPOSE_PATH)],
            ["-f", str(COMPOSE_PATH)],
            ["--env-file", str(ENV_EXAMPLE_PATH), "-f", str(COMPOSE_PATH), "-f", str(COMPOSE_BUILD_PATH)],
        ):
            for extra_args in ([], ["--profile", "local-llm"]):
                proc = subprocess.run(
                    [docker_cli, "compose", *base_args, *extra_args, "config", "-q"],
                    cwd=str(REPO_ROOT),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=20,
                    check=False,
                )
                assert proc.returncode == 0, (
                    f"docker compose {base_args} {extra_args} config failed (rc={proc.returncode}):\n{proc.stderr}\n{proc.stdout}"
                )

        # Verify default image rendering & env_file SEARXNG_SECRET even when invoked without --env-file
        compose_env = dict(os.environ)
        compose_env.pop("SEARXNG_SECRET", None)
        compose_env.pop("AEGIS_IMAGE_REGISTRY", None)
        compose_env.pop("AEGIS_IMAGE_TAG", None)
        compose_env["HOME_NODE_ENV_FILE"] = ENV_EXAMPLE_PATH.name
        proc_render = subprocess.run(
            [docker_cli, "compose", "-f", str(COMPOSE_PATH), "config"],
            cwd=str(REPO_ROOT),
            env=compose_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        assert proc_render.returncode == 0, (
            f"docker compose config render failed:\n{proc_render.stderr}\n{proc_render.stdout}"
        )
        rendered = yaml.safe_load(proc_render.stdout)
        rendered_services = rendered.get("services") or {}
        rendered_searx_env = (rendered_services.get("searxng") or {}).get("environment") or {}
        assert rendered_searx_env.get("SEARXNG_SECRET") == "<CHANGE_ME_SEARXNG_SECRET>"
        _assert_compose_service_images(rendered_services, "ghcr.io/thiiien", "latest")

        # Verify overridden AEGIS_IMAGE_REGISTRY / AEGIS_IMAGE_TAG render cleanly
        override_env = dict(compose_env)
        override_env["AEGIS_IMAGE_REGISTRY"] = "registry.local/aegis"
        override_env["AEGIS_IMAGE_TAG"] = "v1.2.3"
        proc_override = subprocess.run(
            [docker_cli, "compose", "-f", str(COMPOSE_PATH), "config"],
            cwd=str(REPO_ROOT),
            env=override_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        assert proc_override.returncode == 0, (
            f"docker compose config override render failed:\n{proc_override.stderr}\n{proc_override.stdout}"
        )
        rendered_override = (yaml.safe_load(proc_override.stdout) or {}).get("services") or {}
        _assert_compose_service_images(rendered_override, "registry.local/aegis", "v1.2.3")


def test_linux_env_example_template_complete_and_secret_free() -> None:
    assert ENV_EXAMPLE_PATH.is_file(), f"Missing env template: {ENV_EXAMPLE_PATH}"
    env_keys = _parse_env_template(ENV_EXAMPLE_PATH)

    required_keys = (
        "AEGIS_IMAGE_REGISTRY",
        "AEGIS_IMAGE_TAG",
        "BACKEND_HOST",
        "BACKEND_PORT",
        "LOCAL_LLM_KEEP_ALIVE",
        "OLLAMA_KEEP_ALIVE",
        "OLLAMA_FLASH_ATTENTION",
        "OLLAMA_NUM_PARALLEL",
        "VOICE_STATION_TOKEN",
        "VOICE_STATION_ID",
        "VOICE_STATION_ROOM_AREA",
        "VOICE_STATION_CPU_THREADS",
        "HA_BASE_URL",
        "HA_ACCESS_TOKEN",
        "AEGIS_BRIDGE_TOKEN",
        "AEGIS_BRIDGE_WEBHOOK_SECRET",
        "AEGIS_OWNER_TOKEN",
        "SEARXNG_BASE_URL",
        "SEARXNG_SECRET",
        "WEB_SEARCH_HTML_URL",
    )
    for key in required_keys:
        assert key in env_keys, f"Missing required template key '{key}' in .env.home-node.example"
    assert env_keys["AEGIS_IMAGE_REGISTRY"] == "ghcr.io/thiiien"
    assert env_keys["AEGIS_IMAGE_TAG"] == "latest"
    assert env_keys["SEARXNG_BASE_URL"] == "http://searxng:8080"
    assert env_keys["WEB_SEARCH_HTML_URL"] == ""

    expected_ollama_defaults = {
        "LOCAL_LLM_KEEP_ALIVE": "30m",
        "OLLAMA_KEEP_ALIVE": "30m",
        "OLLAMA_FLASH_ATTENTION": "1",
        "OLLAMA_NUM_PARALLEL": "2",
    }
    for template_path in (ENV_EXAMPLE_PATH, REPO_ROOT / ".env.example"):
        parsed = _parse_env_template(template_path)
        for key, expected_val in expected_ollama_defaults.items():
            assert parsed.get(key) == expected_val, (
                f"Expected {key}={expected_val!r} in {template_path.name}, got {parsed.get(key)!r}"
            )

    # Secret fields must only hold safe placeholders, never real tokens
    for secret_key in (
        "VOICE_STATION_TOKEN",
        "HA_ACCESS_TOKEN",
        "AEGIS_BRIDGE_TOKEN",
        "AEGIS_BRIDGE_WEBHOOK_SECRET",
        "AEGIS_OWNER_TOKEN",
        "SEARXNG_SECRET",
    ):
        val = env_keys[secret_key]
        assert val == "" or "CHANGE_ME" in val.upper() or val.startswith("<"), (
            f"Secret template key '{secret_key}' must use a placeholder value, got '{val}'"
        )


def test_linux_systemd_unit_directives() -> None:
    assert SYSTEMD_UNIT_PATH.is_file(), f"Missing systemd unit: {SYSTEMD_UNIT_PATH}"

    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # preserve systemd directive casing
    parser.read_string(SYSTEMD_UNIT_PATH.read_text(encoding="utf-8"))

    for section in ("Unit", "Service", "Install"):
        assert parser.has_section(section), f"Missing [{section}] in systemd unit"

    after_val = parser.get("Unit", "After", fallback="")
    assert "docker.service" in after_val.split(), "Unit After= must include docker.service"

    restart_val = parser.get("Service", "Restart", fallback="").strip()
    assert restart_val in {"always", "on-failure"}, (
        f"Service Restart= must be 'always' or 'on-failure', got '{restart_val}'"
    )
    service_type = parser.get("Service", "Type", fallback="simple").strip()
    assert service_type != "oneshot", "Type=oneshot is incompatible with Restart= recovery"

    exec_start = parser.get("Service", "ExecStart", fallback="")
    assert "docker compose" in exec_start, "Service ExecStart= must run docker compose"

    wanted_by = parser.get("Install", "WantedBy", fallback="")
    assert "multi-user.target" in wanted_by.split(), "Install WantedBy= must include multi-user.target"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell 5.1 syntax & dry-run check")
def test_windows_launcher_powershell51_syntax_valid() -> None:
    pwsh = shutil.which("powershell.exe") or shutil.which("powershell")
    assert pwsh, "powershell.exe not found on Windows"

    parse_cmd = (
        "$tokens = $null; $errors = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{LAUNCHER_PATH}', [ref]$tokens, [ref]$errors); "
        "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Error $_.Message }; exit 1 }; "
        "Write-Output 'SYNTAX_OK'"
    )
    proc = subprocess.run(
        [pwsh, "-NoProfile", "-Command", parse_cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"PowerShell 5.1 syntax errors:\n{proc.stderr}\n{proc.stdout}"
    assert "SYNTAX_OK" in proc.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell 5.1 dry-run contract check")
def test_windows_launcher_dry_run_dependency_order_and_headless_flag(tmp_path: Path) -> None:
    pwsh = shutil.which("powershell.exe") or shutil.which("powershell")
    assert pwsh, "powershell.exe not found on Windows"

    pid_file = REPO_ROOT / "data" / "local_pids.json"
    pid_before = pid_file.read_bytes() if pid_file.exists() else None

    def _assert_startup_order(out: str, label: str) -> None:
        idx_ollama = out.find("Ollama LLM")
        idx_ha = out.find("Home Assistant")
        idx_bridge = out.find("Home Assistant Bridge")
        idx_searxng = out.find("SearXNG")
        idx_core = out.find("Assistant Core")
        idx_vs = out.find("Voice Station")

        assert idx_ollama != -1, f"[{label}] Missing Ollama LLM step in DryRun output:\n{out}"
        assert idx_ha != -1, f"[{label}] Missing Home Assistant step in DryRun output:\n{out}"
        assert idx_bridge != -1, f"[{label}] Missing Home Assistant Bridge step in DryRun output:\n{out}"
        assert idx_searxng != -1, f"[{label}] Missing SearXNG step in DryRun output:\n{out}"
        assert idx_core != -1, f"[{label}] Missing Assistant Core step in DryRun output:\n{out}"
        assert idx_vs != -1, f"[{label}] Missing Voice Station step in DryRun output:\n{out}"
        assert idx_ollama < idx_ha < idx_bridge < idx_searxng < idx_core < idx_vs, (
            f"[{label}] Expected startup order Ollama -> Home Assistant -> Home Assistant Bridge -> "
            f"SearXNG -> Assistant Core -> Voice Station; "
            f"got positions {(idx_ollama, idx_ha, idx_bridge, idx_searxng, idx_core, idx_vs)} in:\n{out}"
        )

    # 1. Full Home Node DryRun against tracked .env.example
    proc = subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(LAUNCHER_PATH),
            "-DryRun",
            "-SkipDevice",
            "-EnvFile",
            str(REPO_ROOT / ".env.example"),
            "-PythonExe",
            sys.executable,
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"DryRun failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"

    _assert_startup_order(proc.stdout, "run_local.ps1")
    assert "127.0.0.1:8888" in proc.stdout, (
        f"Expected SearXNG loopback binding 127.0.0.1:8888 in DryRun output:\n{proc.stdout}"
    )

    # DryRun must not mutate PID file
    pid_after = pid_file.read_bytes() if pid_file.exists() else None
    assert pid_after == pid_before

    # 1b. cmd.exe wrapper dry-run & setup dry-run must work directly from Command Prompt in exact dependency order
    assert LAUNCHER_CMD_PATH.is_file(), f"Missing cmd.exe wrapper: {LAUNCHER_CMD_PATH}"
    proc_cmd = subprocess.run(
        ["cmd.exe", "/c", str(LAUNCHER_CMD_PATH), "dry-run", "-Setup", "-PythonExe", sys.executable],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_cmd.returncode == 0, (
        f"run_local.cmd dry-run -Setup failed (rc={proc_cmd.returncode}):\nSTDOUT:\n{proc_cmd.stdout}\nSTDERR:\n{proc_cmd.stderr}"
    )
    assert "[SETUP]" in proc_cmd.stdout
    _assert_startup_order(proc_cmd.stdout, "run_local.cmd")
    assert (pid_file.read_bytes() if pid_file.exists() else None) == pid_before

    # 1c. Legacy HTML override (.env with SEARXNG_BASE_URL="" and non-empty WEB_SEARCH_HTML_URL) skips SearXNG cleanly
    legacy_env = tmp_path / "legacy.env"
    legacy_env.write_text(
        'SEARXNG_BASE_URL=""\nWEB_SEARCH_HTML_URL="https://html.duckduckgo.com/html/"\n',
        encoding="utf-8",
    )
    proc_legacy = subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(LAUNCHER_PATH),
            "-DryRun",
            "-SkipDevice",
            "-SkipVoiceStation",
            "-EnvFile",
            str(legacy_env),
            "-PythonExe",
            sys.executable,
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_legacy.returncode == 0, (
        f"Legacy HTML override DryRun failed:\nSTDOUT:\n{proc_legacy.stdout}\nSTDERR:\n{proc_legacy.stderr}"
    )
    assert "legacy WEB_SEARCH_HTML_URL override" in proc_legacy.stdout
    assert "searxng=legacy-html-override" in proc_legacy.stdout
    assert "SearXNG Search URL" not in proc_legacy.stdout

    # 2. Headless DryRun with -SkipVoiceStation and -SkipSearxng
    proc_headless = subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(LAUNCHER_PATH),
            "-DryRun",
            "-SkipDevice",
            "-SkipVoiceStation",
            "-SkipSearxng",
            "-PythonExe",
            sys.executable,
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_headless.returncode == 0, (
        f"Headless DryRun failed:\nSTDOUT:\n{proc_headless.stdout}\nSTDERR:\n{proc_headless.stderr}"
    )
    assert "SkipVoiceStation" in proc_headless.stdout
    assert "SkipSearxng" in proc_headless.stdout
    assert "Assistant Core" in proc_headless.stdout
    assert (pid_file.read_bytes() if pid_file.exists() else None) == pid_before


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell 5.1 SearXNG JSON probe check")
def test_windows_launcher_searxng_json_probe_rejects_html_redirects_and_bad_json() -> None:
    import http.server
    import threading

    pwsh = shutil.which("powershell.exe") or shutil.which("powershell")
    assert pwsh, "powershell.exe not found on Windows"

    class _ProbeHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/ok":
                body = b'{"results": []}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/html":
                body = b"<html><body>not json</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/ok")
                self.end_headers()
            elif self.path == "/empty":
                body = b"{}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                body = b'{"results": null}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ProbeHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        ps_cmd = (
            "$tokens = $null; $errors = $null; "
            f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{LAUNCHER_PATH}', [ref]$tokens, [ref]$errors); "
            "$fn = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Test-SearxngJsonEndpoint' }, $true); "
            "Invoke-Expression $fn.Extent.Text; "
            "$res = [ordered]@{ "
            f"ok = (Test-SearxngJsonEndpoint -Url 'http://127.0.0.1:{port}/ok'); "
            f"html = (Test-SearxngJsonEndpoint -Url 'http://127.0.0.1:{port}/html'); "
            f"redirect = (Test-SearxngJsonEndpoint -Url 'http://127.0.0.1:{port}/redirect'); "
            f"empty = (Test-SearxngJsonEndpoint -Url 'http://127.0.0.1:{port}/empty'); "
            f"null_results = (Test-SearxngJsonEndpoint -Url 'http://127.0.0.1:{port}/null') "
            "}; "
            "$res | ConvertTo-Json -Compress"
        )
        proc = subprocess.run(
            [pwsh, "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        assert proc.returncode == 0, f"Probe test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        results = json.loads(proc.stdout.strip())
        assert results == {
            "ok": True,
            "html": False,
            "redirect": False,
            "empty": False,
            "null_results": False,
        }
    finally:
        server.shutdown()
        server.server_close()


def test_voice_station_check_config_graceful_degradation_without_audio(tmp_path: Path) -> None:
    env = dict(os.environ)
    env["VOICE_STATION_CORE_URL"] = "http://127.0.0.1:8001"
    env["VOICE_STATION_TOKEN"] = "test-home-node-token-1234"
    env["VOICE_STATION_PIPER_MODELS_DIR"] = str(tmp_path / "piper")
    env["VOICE_STATION_WHISPER_CACHE_DIR"] = str(tmp_path / "whisper")
    env["VOICE_STATION_CPU_THREADS"] = "2"

    proc = subprocess.run(
        [sys.executable, "-m", "voice_station", "--check-config"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"--check-config failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    payload = json.loads(proc.stdout)
    assert payload["status"] == "ok"
    assert payload["token_configured"] is True
    caps = payload["capabilities"]
    assert caps["cpu_threads"] == 2
    assert isinstance(caps["dependencies"], dict)
    assert isinstance(caps["input_devices"], list)
    assert isinstance(caps["output_devices"], list)
    assert isinstance(caps["audio_error"], str)
    assert "sherpa_onnx" in caps["dependencies"]
    assert "sherpa_models_dir" in caps
    assert isinstance(caps["sherpa_vi_model_ready"], bool)
    assert isinstance(caps["onnx_vad_ready"], bool)

    # Default CPU thread count is 4 when VOICE_STATION_CPU_THREADS is unset
    env_default = dict(os.environ)
    env_default.pop("VOICE_STATION_CPU_THREADS", None)
    env_default["VOICE_STATION_SHERPA_MODELS_DIR"] = str(tmp_path / "sherpa_default")
    proc_default = subprocess.run(
        [sys.executable, "-m", "voice_station", "--check-config"],
        cwd=str(REPO_ROOT),
        env=env_default,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc_default.returncode == 0
    default_caps = json.loads(proc_default.stdout)["capabilities"]
    assert default_caps["cpu_threads"] == 4
    assert default_caps["sherpa_models_dir"].endswith("sherpa_default")

    # pyproject.toml [voice] extra includes sherpa-onnx
    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "sherpa-onnx" in pyproject_text


def test_home_node_setup_guides_document_required_topics() -> None:
    assert HOME_NODE_GUIDE_PATH.is_file(), f"Missing setup guide: {HOME_NODE_GUIDE_PATH}"
    guide = HOME_NODE_GUIDE_PATH.read_text(encoding="utf-8")
    local_guide = LOCAL_RUN_GUIDE_PATH.read_text(encoding="utf-8")

    # Cross-linked from LOCAL_RUN_GUIDE.md
    assert "HOME_NODE_GUIDE.md" in local_guide
    for expected_local_snippet in (
        "SearXNG",
        "127.0.0.1:8888",
        "SkipSearxng",
        "aegis-home-node-windows-",
        "build_release.py",
        "deploy.cmd",
        "deploy.cmd dry-run",
        "deploy.cmd upgrade",
        "deploy.cmd stop",
        "deploy.cmd stop-all",
    ):
        assert expected_local_snippet in local_guide, (
            f"LOCAL_RUN_GUIDE.md must document '{expected_local_snippet}'"
        )

    # Required operational guidance in HOME_NODE_GUIDE.md
    for expected_snippet in (
        ".[voice]",
        "data/voice_models/piper",
        "data/voice_models/sherpa",
        "sherpa-onnx",
        "sherpa-onnx-zipformer-vi-30M-int8-2026-02-09",
        "silero_vad.onnx",
        ".onnx",
        "VOICE_STATION_CPU_THREADS",
        "VOICE_STATION_TOKEN",
        "LOCAL_LLM_KEEP_ALIVE=30m",
        '"OLLAMA_KEEP_ALIVE", "30m"',
        "đặt `-1`",
        "OLLAMA_FLASH_ATTENTION",
        "OLLAMA_NUM_PARALLEL",
        "ai-agent-llm",
        "Modelfile.ai-agent",
        "num_thread 4",
        "num_ctx 3072",
        "Owner Console",
        "AEC",
        "SkipVoiceStation",
        "SkipSearxng",
        "SearXNG",
        "127.0.0.1:8888",
        "http://searxng:8080",
        "deploy/home-node",
        "docker-compose.audio.yml",
        "build_release.py",
        "aegis-home-node-windows-",
        "aegis-home-node-linux-",
        "sudo bash deploy.sh",
        "--dry-run",
        "--upgrade",
        "--host-ollama",
        "--configure-ufw",
        "deploy.cmd",
        "deploy.cmd dry-run",
        "deploy.cmd upgrade",
        "deploy.cmd stop",
        "deploy.cmd stop-all",
        "ghcr.io/",
        "GitHub Releases",
    ):
        assert expected_snippet in guide, f"HOME_NODE_GUIDE.md must document '{expected_snippet}'"
    assert "Modelfile.ai-agent-llm" not in guide
    assert "LOCAL_LLM_KEEP_ALIVE=-1" not in guide
    assert '"OLLAMA_KEEP_ALIVE", "-1"' not in guide

    assert MODELFILE_PATH.is_file(), f"Missing Modelfile: {MODELFILE_PATH}"
    modelfile_lines = {line.strip() for line in MODELFILE_PATH.read_text(encoding="utf-8").splitlines()}
    for required_line in (
        "FROM qwen2.5:3b",
        "PARAMETER num_thread 4",
        "PARAMETER num_ctx 3072",
        "PARAMETER num_predict 512",
        "PARAMETER temperature 0.2",
    ):
        assert required_line in modelfile_lines, f"Modelfile.ai-agent missing '{required_line}'"


async def test_bridge_heartbeat_loop_registers_when_core_starts_after_bridge() -> None:
    """Starting HA Bridge before Assistant Core must not lose registration once Core comes up."""
    bridge = AegisDeviceBridge(
        bridge_id="home_assistant",
        bridge_token="bridge-secret-token",
        core_url="http://127.0.0.1:8001",
        owner_token="owner-secret-token",
        heartbeat_interval_seconds=0.05,
    )

    events: list[str] = []
    attempts = {"reg": 0}

    async def _fake_register(**_kwargs: Any) -> dict[str, Any]:
        attempts["reg"] += 1
        if attempts["reg"] == 1:
            raise RuntimeError("Assistant Core not listening yet")
        bridge._registered_with_core = True
        events.append("registered")
        return {"status": "ok"}

    async def _fake_heartbeat(**_kwargs: Any) -> dict[str, Any]:
        events.append("heartbeat")
        return {"status": "ok"}

    bridge.register_with_core = _fake_register  # type: ignore[method-assign]
    bridge.heartbeat_once = _fake_heartbeat  # type: ignore[method-assign]

    task = asyncio.create_task(bridge._run_heartbeat_loop())
    try:
        for _ in range(20):
            if "heartbeat" in events:
                break
            await asyncio.sleep(0.02)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert events[:2] == ["registered", "heartbeat"]


def test_runtime_assets_resolve_via_env_override_and_cwd_outside_source_checkout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    import app.core.config as config_mod
    from app.agents.assistant import load_prompt_file
    from app.core.config import Settings, resolve_runtime_dir
    from app.main import create_app

    # 1. Default developer source checkout resolves repo ui/ and prompts/
    monkeypatch.delenv("AEGIS_RUNTIME_DIR", raising=False)
    assert resolve_runtime_dir("ui") == (REPO_ROOT / "ui").resolve()
    assert resolve_runtime_dir("prompts") == (REPO_ROOT / "prompts").resolve()

    # 2. Explicit AEGIS_RUNTIME_DIR overrides source checkout for Owner Console and Assistant prompts
    env_bundle = tmp_path / "env_bundle"
    (env_bundle / "ui").mkdir(parents=True)
    (env_bundle / "prompts").mkdir(parents=True)
    (env_bundle / "ui" / "index.html").write_text(
        "<html><body><!-- env-bundle-owner-console --></body></html>",
        encoding="utf-8",
    )
    (env_bundle / "prompts" / "SOUL.md").write_text(
        "Bundle ENV Soul {{MODEL_KNOWLEDGE_CUTOFF}} steps={{MAX_PLAN_STEPS}}",
        encoding="utf-8",
    )
    monkeypatch.setenv("AEGIS_RUNTIME_DIR", str(env_bundle))

    assert resolve_runtime_dir("ui") == (env_bundle / "ui").resolve()
    assert resolve_runtime_dir("prompts") == (env_bundle / "prompts").resolve()
    assert (
        load_prompt_file("SOUL.md", knowledge_cutoff="05/2026", max_plan_steps=6)
        == "Bundle ENV Soul 05/2026 steps=6"
    )

    env_settings = Settings(_env_file=None, data_dir=tmp_path / "data_env", sandbox_dir=tmp_path / "sb_env")
    env_client = TestClient(create_app(settings=env_settings, chat_client=object()))
    r_env_root = env_client.get("/", follow_redirects=False)
    assert r_env_root.status_code in (302, 307)
    assert r_env_root.headers["location"] == "/ui/"
    r_env_ui = env_client.get("/ui/")
    assert r_env_ui.status_code == 200
    assert "env-bundle-owner-console" in r_env_ui.text

    # 3. Simulated wheel install (no package-adjacent ui/ or prompts/) falls back cleanly to CWD
    fake_site_packages = tmp_path / "venv_site_packages"
    fake_site_packages.mkdir()
    monkeypatch.setattr(config_mod, "_PACKAGE_ROOT", fake_site_packages)
    monkeypatch.delenv("AEGIS_RUNTIME_DIR", raising=False)

    cwd_bundle = tmp_path / "unpacked_release"
    (cwd_bundle / "ui").mkdir(parents=True)
    (cwd_bundle / "prompts").mkdir(parents=True)
    (cwd_bundle / "ui" / "index.html").write_text(
        "<html><body><!-- cwd-wheel-owner-console --></body></html>",
        encoding="utf-8",
    )
    (cwd_bundle / "prompts" / "SOUL.md").write_text(
        "Wheel CWD Soul {{MODEL_KNOWLEDGE_CUTOFF}}",
        encoding="utf-8",
    )
    monkeypatch.chdir(cwd_bundle)

    assert resolve_runtime_dir("ui") == (cwd_bundle / "ui").resolve()
    assert resolve_runtime_dir("prompts") == (cwd_bundle / "prompts").resolve()
    assert load_prompt_file("SOUL.md", knowledge_cutoff="09/2026") == "Wheel CWD Soul 09/2026"

    cwd_settings = Settings(_env_file=None, data_dir=tmp_path / "data_cwd", sandbox_dir=tmp_path / "sb_cwd")
    cwd_client = TestClient(create_app(settings=cwd_settings, chat_client=object()))
    r_cwd_root = cwd_client.get("/", follow_redirects=False)
    assert r_cwd_root.status_code in (302, 307)
    assert r_cwd_root.headers["location"] == "/ui/"
    r_cwd_ui = cwd_client.get("/ui/")
    assert r_cwd_ui.status_code == 200
    assert "cwd-wheel-owner-console" in r_cwd_ui.text

    # 4. AEGIS_RUNTIME_DIR configured inside .env file (with OS env unset) resolves both ui/ and prompts/
    dotenv_bundle = tmp_path / "dotenv_bundle"
    (dotenv_bundle / "ui").mkdir(parents=True)
    (dotenv_bundle / "prompts").mkdir(parents=True)
    (dotenv_bundle / "ui" / "index.html").write_text(
        "<html><body><!-- dotenv-bundle-owner-console --></body></html>",
        encoding="utf-8",
    )
    (dotenv_bundle / "prompts" / "SOUL.md").write_text(
        "Dotenv Soul {{MODEL_KNOWLEDGE_CUTOFF}}",
        encoding="utf-8",
    )
    dotenv_cwd = tmp_path / "dotenv_cwd"
    dotenv_cwd.mkdir()
    (dotenv_cwd / ".env").write_text(f"AEGIS_RUNTIME_DIR={dotenv_bundle}\n", encoding="utf-8")
    monkeypatch.delenv("AEGIS_RUNTIME_DIR", raising=False)
    monkeypatch.chdir(dotenv_cwd)

    dotenv_settings = Settings(data_dir=tmp_path / "data_dotenv", sandbox_dir=tmp_path / "sb_dotenv")
    assert dotenv_settings.aegis_runtime_dir == str(dotenv_bundle)
    assert resolve_runtime_dir("ui", configured_root=dotenv_settings.aegis_runtime_dir) == (dotenv_bundle / "ui").resolve()
    assert resolve_runtime_dir("prompts") == (dotenv_bundle / "prompts").resolve()
    assert load_prompt_file("SOUL.md", knowledge_cutoff="11/2026") == "Dotenv Soul 11/2026"
    assert (
        load_prompt_file("SOUL.md", knowledge_cutoff="12/2026", configured_root=dotenv_settings.aegis_runtime_dir)
        == "Dotenv Soul 12/2026"
    )
    dotenv_client = TestClient(create_app(settings=dotenv_settings, chat_client=object()))
    r_dotenv_ui = dotenv_client.get("/ui/")
    assert r_dotenv_ui.status_code == 200
    assert "dotenv-bundle-owner-console" in r_dotenv_ui.text

    # 5. Missing ui/ everywhere degrades gracefully without crashing create_app
    empty_cwd = tmp_path / "empty_cwd"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)
    empty_settings = Settings(_env_file=None, data_dir=tmp_path / "data_empty", sandbox_dir=tmp_path / "sb_empty")
    empty_client = TestClient(create_app(settings=empty_settings, chat_client=object()))
    assert empty_client.get("/ui/").status_code == 404


def _dockerignore_pattern_to_regex(pattern: str) -> Any:
    import re

    pat = pattern.strip().lstrip("/")
    if pat.startswith("./"):
        pat = pat[2:]
    pat = pat.rstrip("/")
    out: list[str] = ["^"]
    i = 0
    n = len(pat)
    while i < n:
        if pat[i : i + 3] == "**/":
            out.append("(?:.*/)?")
            i += 3
        elif pat[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif pat[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        elif pat[i] == "[":
            end = pat.find("]", i + 1)
            if end != -1:
                out.append(pat[i : end + 1])
                i = end + 1
            else:
                out.append(re.escape(pat[i]))
                i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def _is_dockerignored(rel_path: str, rules: list[tuple[bool, Any]]) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.rstrip("/")
    parts = norm.split("/")
    prefixes = ["/".join(parts[:idx]) for idx in range(1, len(parts) + 1)]
    ignored = False
    for negated, regex in rules:
        if negated:
            if regex.match(norm):
                ignored = False
        elif any(regex.match(prefix) for prefix in prefixes):
            ignored = True
    return ignored


def test_dockerignore_excludes_sensitive_and_bloat_paths_while_keeping_dockerfile_inputs() -> None:
    dockerignore_path = REPO_ROOT / ".dockerignore"
    assert dockerignore_path.is_file(), f"Missing repository .dockerignore: {dockerignore_path}"

    rules: list[tuple[bool, Any]] = []
    for raw_line in dockerignore_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        pat = line[1:].strip() if negated else line
        if pat:
            rules.append((negated, _dockerignore_pattern_to_regex(pat)))

    must_exclude = (
        ".venv",
        ".venv/Scripts/python.exe",
        "data",
        "data/ai_agent.db",
        "data/voice_models/piper/vi.onnx",
        ".env",
        ".env.ha.local",
        "deploy/home-node/.env.home-node",
        ".git",
        ".git/config",
        ".scratch",
        ".scratch/aegis-sourceless-deployment/issues/01-wheel-safe-assets-and-dockerignore.md",
        ".pytest_cache",
        "__pycache__",
        "app/__pycache__/main.cpython-313.pyc",
        "app/main.pyc",
        "tests",
        "tests/test_home_node_packaging.py",
        "aegis_companion",
        "aegis_companion/build/app.apk",
        "dist",
        "build",
        "ai_agent.egg-info",
        ".agents",
        ".claude",
        ".cursor",
    )
    for path in must_exclude:
        assert _is_dockerignored(path, rules), f".dockerignore must exclude '{path}'"

    # Safe example templates remain unignored
    for safe_template in (".env.example", "deploy/home-node/.env.home-node.example"):
        assert not _is_dockerignored(safe_template, rules), (
            f".dockerignore should keep safe example template '{safe_template}'"
        )

    # Every COPY source in deploy/home-node/Dockerfile (and real source/asset files inside it) must NOT be excluded
    copied_sources: list[str] = []
    for raw_line in DOCKERFILE_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line.upper().startswith("COPY "):
            continue
        tokens = [tok for tok in line.split()[1:] if not tok.startswith("--")]
        copied_sources.extend(tokens[:-1])

    assert copied_sources, "Expected COPY instructions in deploy/home-node/Dockerfile"
    for src in copied_sources:
        assert not _is_dockerignored(src, rules), f".dockerignore must not exclude Dockerfile COPY input '{src}'"
        full_src = REPO_ROOT / src
        assert full_src.exists(), f"Dockerfile COPY source missing in repo: {src}"
        if full_src.is_dir():
            for child in full_src.rglob("*"):
                if not child.is_file():
                    continue
                if "__pycache__" in child.parts or child.suffix in {".pyc", ".pyo", ".pyd"}:
                    continue
                rel_child = child.relative_to(REPO_ROOT).as_posix()
                assert not _is_dockerignored(rel_child, rules), (
                    f".dockerignore must not exclude runtime file '{rel_child}' copied by Dockerfile"
                )


def test_build_release_linux_bundle_is_sourceless_and_validates_standalone(tmp_path: Path) -> None:
    assert BUILD_RELEASE_SCRIPT.is_file(), f"Missing release packager script: {BUILD_RELEASE_SCRIPT}"

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    default_version = str(pyproject["project"]["version"])

    # 1. Default invocation uses pyproject.toml version and writes a sourceless Linux zip
    out_dir = tmp_path / "releases"
    proc = subprocess.run(
        [sys.executable, str(BUILD_RELEASE_SCRIPT), "--target", "linux", "--output-dir", str(out_dir)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, (
        f"build_release.py --target linux failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )

    bundle_name = f"aegis-home-node-linux-{default_version}"
    zip_path = out_dir / f"{bundle_name}.zip"
    assert zip_path.is_file(), f"Expected release archive at {zip_path}"

    expected_rel_files = {
        "docker-compose.yml",
        "docker-compose.audio.yml",
        ".env.home-node.example",
        "searxng/settings.yml",
        "Modelfile.ai-agent",
        "systemd/aegis-home-node.service",
        "README.md",
        "deploy.sh",
    }
    with zipfile.ZipFile(zip_path, "r") as zf:
        entries = [name for name in zf.namelist() if not name.endswith("/")]
        deploy_info = zf.getinfo(f"{bundle_name}/deploy.sh") if f"{bundle_name}/deploy.sh" in zf.namelist() else None
        deploy_bytes = zf.read(deploy_info) if deploy_info is not None else b""

    assert entries, "Release zip archive must not be empty"
    prefix = f"{bundle_name}/"
    assert all(entry.startswith(prefix) for entry in entries), (
        f"All zip entries must live under '{prefix}', got: {entries}"
    )
    rel_entries = {entry[len(prefix):] for entry in entries}
    assert rel_entries == expected_rel_files, (
        f"Unexpected Linux bundle contents.\nMissing: {expected_rel_files - rel_entries}\nExtra: {rel_entries - expected_rel_files}"
    )
    assert deploy_info is not None
    assert deploy_info.create_system == 3, "deploy.sh zip entry must declare Unix create_system (3)"
    assert ((deploy_info.external_attr >> 16) & 0o777) == 0o755, (
        f"deploy.sh zip entry must have POSIX 0o755 mode, got {oct((deploy_info.external_attr >> 16) & 0o777)}"
    )
    assert b"\r" not in deploy_bytes, "deploy.sh in Linux release archive must use LF-only line endings"
    assert deploy_bytes.startswith(b"#!/usr/bin/env bash\n"), "deploy.sh must start with LF bash shebang"

    # Explicitly assert zero source, build, git, runtime data, or secret entries leaked
    _assert_sourceless_entries(rel_entries, "linux")

    # 2. Unpack into a completely isolated directory with no parent repo and validate with docker compose
    unpacked_root = tmp_path / "unpacked"
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(unpacked_root)
    unpacked_bundle = unpacked_root / bundle_name
    assert unpacked_bundle.is_dir()
    default_env = _parse_env_template(unpacked_bundle / ".env.home-node.example")
    assert default_env["AEGIS_IMAGE_REGISTRY"] == "ghcr.io/thiiien"
    assert default_env["AEGIS_IMAGE_TAG"] == "latest"

    docker_cli = shutil.which("docker")
    if docker_cli:
        for compose_files in (
            ["-f", "docker-compose.yml"],
            ["-f", "docker-compose.yml", "-f", "docker-compose.audio.yml"],
        ):
            proc_cfg = subprocess.run(
                [docker_cli, "compose", "--env-file", ".env.home-node.example", *compose_files, "config", "-q"],
                cwd=str(unpacked_bundle),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
            assert proc_cfg.returncode == 0, (
                f"Standalone unpacked docker compose {compose_files} config failed (rc={proc_cfg.returncode}):\n"
                f"STDERR:\n{proc_cfg.stderr}\nSTDOUT:\n{proc_cfg.stdout}"
            )

    # 3. Custom --version, --registry, and --tag stamp the bundled .env.home-node.example cleanly
    proc_custom = subprocess.run(
        [
            sys.executable,
            str(BUILD_RELEASE_SCRIPT),
            "--target",
            "linux",
            "--version",
            "2.3.4",
            "--registry",
            "registry.example/aegis",
            "--tag",
            "v2.3.4",
            "--output-dir",
            str(out_dir),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_custom.returncode == 0, (
        f"Custom build_release.py failed:\nSTDOUT:\n{proc_custom.stdout}\nSTDERR:\n{proc_custom.stderr}"
    )
    custom_bundle_name = "aegis-home-node-linux-2.3.4"
    custom_zip = out_dir / f"{custom_bundle_name}.zip"
    assert custom_zip.is_file()

    custom_unpacked = tmp_path / "unpacked_custom"
    with zipfile.ZipFile(custom_zip, "r") as zf:
        zf.extractall(custom_unpacked)
    custom_dir = custom_unpacked / custom_bundle_name
    custom_env = _parse_env_template(custom_dir / ".env.home-node.example")
    assert custom_env["AEGIS_IMAGE_REGISTRY"] == "registry.example/aegis"
    assert custom_env["AEGIS_IMAGE_TAG"] == "v2.3.4"

    if docker_cli:
        clean_env = dict(os.environ)
        clean_env.pop("AEGIS_IMAGE_REGISTRY", None)
        clean_env.pop("AEGIS_IMAGE_TAG", None)
        proc_custom_cfg = subprocess.run(
            [docker_cli, "compose", "--env-file", ".env.home-node.example", "-f", "docker-compose.yml", "config"],
            cwd=str(custom_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        assert proc_custom_cfg.returncode == 0, proc_custom_cfg.stderr
        rendered_svcs = (yaml.safe_load(proc_custom_cfg.stdout) or {}).get("services") or {}
        _assert_compose_service_images(rendered_svcs, "registry.example/aegis", "v2.3.4")

    # 4. Passing --version without --tag propagates the validated version as AEGIS_IMAGE_TAG
    proc_ver_tag = subprocess.run(
        [
            sys.executable,
            str(BUILD_RELEASE_SCRIPT),
            "--target",
            "linux",
            "--version",
            "v2.5.0",
            "--output-dir",
            str(out_dir),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_ver_tag.returncode == 0, proc_ver_tag.stderr
    ver_zip = out_dir / "aegis-home-node-linux-v2.5.0.zip"
    assert ver_zip.is_file()
    ver_unpacked = tmp_path / "unpacked_ver_tag"
    with zipfile.ZipFile(ver_zip, "r") as zf:
        zf.extractall(ver_unpacked)
    ver_env = _parse_env_template(ver_unpacked / "aegis-home-node-linux-v2.5.0" / ".env.home-node.example")
    assert ver_env["AEGIS_IMAGE_TAG"] == "v2.5.0"


def test_build_release_safety_guard_and_validators(tmp_path: Path) -> None:
    mod = _load_build_release_module()

    for allowed in (
        "docker-compose.yml",
        "docker-compose.audio.yml",
        ".env.home-node.example",
        ".env.example",
        "searxng/settings.yml",
        "deploy/home-node/searxng/settings.yml",
        "Modelfile.ai-agent",
        "systemd/aegis-home-node.service",
        "README.md",
        "deploy.sh",
        "deploy.cmd",
        "dist/ai_agent-0.1.0-py3-none-any.whl",
        "ui/index.html",
        "prompts/SOUL.md",
        "scripts/deploy_windows.ps1",
        "scripts/run_local.cmd",
        "scripts/run_local.ps1",
    ):
        mod.validate_archive_entry(allowed)

    for forbidden in (
        "app/main.py",
        "helper.pyc",
        "pyproject.toml",
        "PYPROJECT.TOML",
        ".git/config",
        "Dockerfile",
        "deploy/home-node/Dockerfile",
        "docker-compose.build.yml",
        ".env",
        ".env.home-node",
        ".env.ha.local",
        "data/ai_agent.db",
        "certs/private.key",
    ):
        with pytest.raises(ValueError):
            mod.validate_archive_entry(forbidden)

    for valid_ver in ("0.1.0", "v1.2.3", "v1.2.3-rc.1", "2026.05_1"):
        assert mod.validate_version(f" {valid_ver} ") == valid_ver

    for bad_ver in ("", "   ", "../evil", "1..2", "v1/2", "-v1", ".v1", "v1 2", "v1;rm"):
        with pytest.raises(ValueError, match="Invalid release version"):
            mod.validate_version(bad_ver)

    parser = mod.build_parser()
    for bad_registry in ("", "   ", "bad registry", "/"):
        args = parser.parse_args(["--target", "linux", "--registry", bad_registry, "--output-dir", str(tmp_path)])
        with pytest.raises(ValueError, match="Invalid container image registry"):
            mod.build_linux_release(args)

    for bad_tag in ("", "   ", "v1 2"):
        args = parser.parse_args(["--target", "linux", "--tag", bad_tag, "--output-dir", str(tmp_path)])
        with pytest.raises(ValueError, match="Invalid container image tag"):
            mod.build_linux_release(args)


def test_build_release_export_linux_images_mocked_and_missing_docker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_build_release_module()

    calls: list[tuple[list[str], dict[str, str]]] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((list(cmd), dict(kwargs.get("env") or {})))
        assert kwargs.get("check") is True
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(mod.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)
    monkeypatch.setattr(mod.subprocess, "run", _fake_run)

    parser = mod.build_parser()
    args = parser.parse_args(
        [
            "--target",
            "linux",
            "--version",
            "v3.4.5",
            "--registry",
            "registry.local/aegis/",
            "--output-dir",
            str(tmp_path),
            "--export-images",
        ]
    )
    artifacts = mod.build_linux_release(args)
    expected_zip = (tmp_path / "aegis-home-node-linux-v3.4.5.zip").resolve()
    expected_tar = (tmp_path / "aegis-home-node-linux-v3.4.5-images.tar").resolve()
    assert artifacts == [expected_zip, expected_tar]
    assert len(calls) == 2

    build_cmd, build_env = calls[0]
    assert build_cmd == [
        "/usr/bin/docker",
        "compose",
        "-f",
        str(DEPLOY_DIR / "docker-compose.yml"),
        "-f",
        str(DEPLOY_DIR / "docker-compose.build.yml"),
        "build",
    ]
    assert build_env["AEGIS_IMAGE_REGISTRY"] == "registry.local/aegis"
    assert build_env["AEGIS_IMAGE_TAG"] == "v3.4.5"

    save_cmd, save_env = calls[1]
    assert save_cmd == [
        "/usr/bin/docker",
        "save",
        "-o",
        str(expected_tar),
        "registry.local/aegis/aegis-home-node-runtime:v3.4.5",
        "registry.local/aegis/aegis-home-node-voice:v3.4.5",
    ]
    assert save_env["AEGIS_IMAGE_TAG"] == "v3.4.5"

    # Missing docker CLI fails clearly
    monkeypatch.setattr(mod.shutil, "which", lambda _name: None)
    with pytest.raises(RuntimeError, match="Docker CLI not found"):
        mod._export_linux_images(
            output_dir=tmp_path,
            bundle_name="aegis-home-node-linux-v3.4.5",
            registry="registry.local/aegis",
            tag="v3.4.5",
        )


def test_build_release_windows_and_all_targets_are_sourceless(tmp_path: Path) -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    default_version = str(pyproject["project"]["version"])

    out_dir = tmp_path / "releases"
    proc = subprocess.run(
        [sys.executable, str(BUILD_RELEASE_SCRIPT), "--target", "windows", "--output-dir", str(out_dir)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, (
        f"build_release.py --target windows failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )

    bundle_name = f"aegis-home-node-windows-{default_version}"
    zip_path = out_dir / f"{bundle_name}.zip"
    assert zip_path.is_file(), f"Expected Windows release archive at {zip_path}"

    with zipfile.ZipFile(zip_path, "r") as zf:
        entries = [name for name in zf.namelist() if not name.endswith("/")]

    assert entries, "Windows release zip archive must not be empty"
    prefix = f"{bundle_name}/"
    assert all(entry.startswith(prefix) for entry in entries), (
        f"All zip entries must live under '{prefix}', got: {entries}"
    )
    rel_entries = {entry[len(prefix):] for entry in entries}

    wheel_entries = [rel for rel in rel_entries if rel.startswith("dist/ai_agent-") and rel.endswith(".whl")]
    assert len(wheel_entries) == 1, f"Expected exactly 1 dist/ai_agent-*.whl entry, got: {wheel_entries}"

    expected_ui = {
        p.relative_to(REPO_ROOT).as_posix()
        for p in (REPO_ROOT / "ui").rglob("*")
        if p.is_file()
    }
    expected_prompts = {
        p.relative_to(REPO_ROOT).as_posix()
        for p in (REPO_ROOT / "prompts").rglob("*")
        if p.is_file()
    }
    required_fixed = {
        "deploy.cmd",
        "ui/index.html",
        "scripts/deploy_windows.ps1",
        "scripts/run_local.cmd",
        "scripts/run_local.ps1",
        ".env.example",
        "Modelfile.ai-agent",
        "deploy/home-node/searxng/settings.yml",
    }
    expected_all = required_fixed | expected_ui | expected_prompts | set(wheel_entries)
    assert rel_entries == expected_all, (
        f"Unexpected Windows bundle contents.\nMissing: {expected_all - rel_entries}\nExtra: {rel_entries - expected_all}"
    )

    _assert_sourceless_entries(rel_entries, "windows")

    # --target all builds both Linux and Windows bundles for the requested version
    all_out_dir = tmp_path / "releases_all"
    proc_all = subprocess.run(
        [
            sys.executable,
            str(BUILD_RELEASE_SCRIPT),
            "--target",
            "all",
            "--version",
            "v1.4.0",
            "--registry",
            "ghcr.io/example",
            "--tag",
            "v1.4.0",
            "--output-dir",
            str(all_out_dir),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert proc_all.returncode == 0, (
        f"build_release.py --target all failed (rc={proc_all.returncode}):\nSTDOUT:\n{proc_all.stdout}\nSTDERR:\n{proc_all.stderr}"
    )
    assert (all_out_dir / "aegis-home-node-linux-v1.4.0.zip").is_file()
    assert (all_out_dir / "aegis-home-node-windows-v1.4.0.zip").is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows unpacked sourceless bundle launcher verification")
def test_windows_launcher_unpacked_sourceless_bundle_setup_and_dry_run(tmp_path: Path) -> None:
    out_dir = tmp_path / "releases"
    proc_build = subprocess.run(
        [sys.executable, str(BUILD_RELEASE_SCRIPT), "--target", "windows", "--output-dir", str(out_dir)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert proc_build.returncode == 0, f"build_release.py failed:\n{proc_build.stdout}\n{proc_build.stderr}"

    zips = list(out_dir.glob("aegis-home-node-windows-*.zip"))
    assert len(zips) == 1
    unpacked_root = tmp_path / "unpacked"
    with zipfile.ZipFile(zips[0], "r") as zf:
        zf.extractall(unpacked_root)

    bundle_dirs = [p for p in unpacked_root.iterdir() if p.is_dir()]
    assert len(bundle_dirs) == 1
    bundle_dir = bundle_dirs[0]
    assert not (bundle_dir / "pyproject.toml").exists()
    bundled_wheels = list((bundle_dir / "dist").glob("ai_agent-*.whl"))
    assert len(bundled_wheels) == 1
    wheel_name = bundled_wheels[0].name

    def _assert_order(out: str, label: str) -> None:
        positions = [
            out.find("Ollama LLM"),
            out.find("Home Assistant"),
            out.find("Home Assistant Bridge"),
            out.find("SearXNG"),
            out.find("Assistant Core"),
            out.find("Voice Station"),
        ]
        assert all(pos != -1 for pos in positions), f"[{label}] Missing startup stage in output:\n{out}"
        assert positions == sorted(positions) and len(set(positions)) == len(positions), (
            f"[{label}] Unexpected service startup order {positions} in:\n{out}"
        )

    # 1. Freshly unpacked bundle dry-run WITHOUT -PythonExe (no .venv created yet)
    assert not (bundle_dir / ".venv").exists()
    proc_dry = subprocess.run(
        ["cmd.exe", "/c", r"scripts\run_local.cmd", "dry-run"],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_dry.returncode == 0, (
        f"Unpacked bundle dry-run failed (rc={proc_dry.returncode}):\nSTDOUT:\n{proc_dry.stdout}\nSTDERR:\n{proc_dry.stderr}"
    )
    _assert_order(proc_dry.stdout, "unpacked dry-run")
    assert "settings_exists=True" in proc_dry.stdout
    assert f"runtime_dir={bundle_dir}" in proc_dry.stdout
    assert "dry-run (venv not created yet)" in proc_dry.stdout

    # 2. Freshly unpacked bundle setup -DryRun -SkipDevice WITHOUT -PythonExe detects bundled wheel
    proc_setup = subprocess.run(
        [
            "cmd.exe",
            "/c",
            r"scripts\run_local.cmd",
            "setup",
            "-DryRun",
            "-SkipDevice",
        ],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_setup.returncode == 0, (
        f"Unpacked bundle setup -DryRun failed (rc={proc_setup.returncode}):\nSTDOUT:\n{proc_setup.stdout}\nSTDERR:\n{proc_setup.stderr}"
    )
    assert "[SETUP]" in proc_setup.stdout
    assert f"{wheel_name}[voice]" in proc_setup.stdout, (
        f"Expected bundled wheel install spec '{wheel_name}[voice]' in setup DryRun output:\n{proc_setup.stdout}"
    )
    assert '-e ".[voice]"' not in proc_setup.stdout and "-e '.[voice]'" not in proc_setup.stdout
    assert "dry-run (venv not created yet)" in proc_setup.stdout
    _assert_order(proc_setup.stdout, "unpacked setup -DryRun")
    assert not (bundle_dir / ".env").exists(), "DryRun setup must not write .env"
    assert not (bundle_dir / "data").exists(), "DryRun setup must not create data/"
    assert not (bundle_dir / ".venv").exists(), "DryRun setup must not create .venv/"

    # 3. Missing install-source directory (no pyproject.toml and no dist\ai_agent-*.whl)
    missing_dir = tmp_path / "missing_source_bundle"
    (missing_dir / "scripts").mkdir(parents=True)
    shutil.copy2(LAUNCHER_CMD_PATH, missing_dir / "scripts" / "run_local.cmd")
    shutil.copy2(LAUNCHER_PATH, missing_dir / "scripts" / "run_local.ps1")
    proc_missing_dry = subprocess.run(
        ["cmd.exe", "/c", r"scripts\run_local.cmd", "setup", "-DryRun", "-SkipDevice"],
        cwd=str(missing_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_missing_dry.returncode == 0, (
        f"Missing-source setup -DryRun failed:\nSTDOUT:\n{proc_missing_dry.stdout}\nSTDERR:\n{proc_missing_dry.stderr}"
    )
    assert "missing package source (no pyproject.toml or dist\\ai_agent-*.whl)" in proc_missing_dry.stdout

    proc_missing_real = subprocess.run(
        ["cmd.exe", "/c", r"scripts\run_local.cmd", "setup", "-SkipDevice"],
        cwd=str(missing_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_missing_real.returncode != 0
    combined_missing = proc_missing_real.stdout + proc_missing_real.stderr
    assert "Neither pyproject.toml nor a bundled dist\\ai_agent-*.whl was found" in combined_missing
    assert not (missing_dir / ".venv").exists()

    # 4. Developer source checkout keeps editable -e ".[voice]" behavior
    proc_dev_setup = subprocess.run(
        [
            "cmd.exe",
            "/c",
            r"scripts\run_local.cmd",
            "setup",
            "-DryRun",
            "-SkipDevice",
            "-PythonExe",
            sys.executable,
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_dev_setup.returncode == 0, proc_dev_setup.stderr
    assert '-e ".[voice]"' in proc_dev_setup.stdout or "-e '.[voice]'" in proc_dev_setup.stdout

    # 5. Assistant Core launch explicitly passes AEGIS_RUNTIME_DIR = $RepoRoot
    ps_text = LAUNCHER_PATH.read_text(encoding="utf-8")
    assert '"AEGIS_RUNTIME_DIR"' in ps_text and "$RepoRoot" in ps_text


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell 5.1 deployer syntax & unpacked dry-run check")
def test_windows_deployer_syntax_and_dry_run_in_unpacked_release_bundle(tmp_path: Path) -> None:
    pwsh = shutil.which("powershell.exe") or shutil.which("powershell")
    assert pwsh, "powershell.exe not found on Windows"
    assert WIN_DEPLOY_CMD_PATH.is_file(), f"Missing root Windows deployer wrapper: {WIN_DEPLOY_CMD_PATH}"
    assert WIN_DEPLOY_PS1_PATH.is_file(), f"Missing Windows deployer script: {WIN_DEPLOY_PS1_PATH}"

    # 1. PowerShell 5.1 syntax validity on scripts/deploy_windows.ps1
    parse_cmd = (
        "$tokens = $null; $errors = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{WIN_DEPLOY_PS1_PATH}', [ref]$tokens, [ref]$errors); "
        "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Error $_.Message }; exit 1 }; "
        "Write-Output 'SYNTAX_OK'"
    )
    proc_syntax = subprocess.run(
        [pwsh, "-NoProfile", "-Command", parse_cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc_syntax.returncode == 0, f"PowerShell 5.1 syntax errors:\n{proc_syntax.stderr}\n{proc_syntax.stdout}"
    assert "SYNTAX_OK" in proc_syntax.stdout

    # 2. Build & unpack Windows release archive into isolated tmp_path outside repo
    out_dir = tmp_path / "releases"
    proc_build = subprocess.run(
        [sys.executable, str(BUILD_RELEASE_SCRIPT), "--target", "windows", "--output-dir", str(out_dir)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert proc_build.returncode == 0, f"build_release.py failed:\n{proc_build.stdout}\n{proc_build.stderr}"
    zips = list(out_dir.glob("aegis-home-node-windows-*.zip"))
    assert len(zips) == 1

    unpacked_root = tmp_path / "unpacked"
    with zipfile.ZipFile(zips[0], "r") as zf:
        zf.extractall(unpacked_root)
    bundle_dirs = [p for p in unpacked_root.iterdir() if p.is_dir()]
    assert len(bundle_dirs) == 1
    bundle_dir = bundle_dirs[0]

    assert (bundle_dir / "deploy.cmd").is_file(), "deploy.cmd must be at exact root of unpacked Windows bundle"
    assert (bundle_dir / "scripts" / "deploy_windows.ps1").is_file()
    assert not (bundle_dir / "pyproject.toml").exists()
    bundled_wheels = list((bundle_dir / "dist").glob("ai_agent-*.whl"))
    assert len(bundled_wheels) == 1
    wheel_name = bundled_wheels[0].name
    files_before = sorted(p.relative_to(bundle_dir).as_posix() for p in bundle_dir.rglob("*"))

    # 3. cmd.exe /c deploy.cmd dry-run directly inside unpacked bundle WITHOUT -PythonExe
    proc_dry = subprocess.run(
        ["cmd.exe", "/c", "deploy.cmd", "dry-run"],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_dry.returncode == 0, (
        f"deploy.cmd dry-run failed (rc={proc_dry.returncode}):\nSTDOUT:\n{proc_dry.stdout}\nSTDERR:\n{proc_dry.stderr}"
    )
    out = proc_dry.stdout
    step_markers = [f"[{i}/6]" for i in range(1, 7)]
    positions = [out.find(marker) for marker in step_markers]
    assert all(pos != -1 for pos in positions), f"Missing step markers in deploy.cmd dry-run output:\n{out}"
    assert positions == sorted(positions), f"Steps out of order: {positions}\n{out}"
    assert "mode=fresh-install" in out
    assert "sherpa-onnx-zipformer-vi-30M-int8-2026-02-09.tar.bz2" in out
    assert "silero_vad.onnx" in out and "vi_VN-vais1000-medium" in out
    assert f"{wheel_name}[voice]" in out
    assert "Owner Console URL" in out and ":8001/ui/" in out
    assert not (bundle_dir / ".env").exists(), "deploy.cmd dry-run must not create .env"
    assert not (bundle_dir / ".env.ha.local").exists(), "deploy.cmd dry-run must not create .env.ha.local"
    assert not (bundle_dir / "data").exists(), "deploy.cmd dry-run must not create data/"
    assert not (bundle_dir / ".venv").exists(), "deploy.cmd dry-run must not create .venv/"
    assert sorted(p.relative_to(bundle_dir).as_posix() for p in bundle_dir.rglob("*")) == files_before

    # 4. cmd.exe /c deploy.cmd upgrade -DryRun -SkipDevice directly inside unpacked bundle WITHOUT -PythonExe
    proc_upgrade = subprocess.run(
        ["cmd.exe", "/c", "deploy.cmd", "upgrade", "-DryRun", "-SkipDevice"],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_upgrade.returncode == 0, (
        f"deploy.cmd upgrade -DryRun -SkipDevice failed (rc={proc_upgrade.returncode}):\n"
        f"STDOUT:\n{proc_upgrade.stdout}\nSTDERR:\n{proc_upgrade.stderr}"
    )
    up_out = proc_upgrade.stdout
    assert "mode=upgrade" in up_out
    assert "-Stop" in up_out
    assert f"{wheel_name}[voice]" in up_out
    assert not (bundle_dir / ".env").exists()
    assert not (bundle_dir / ".env.ha.local").exists()
    assert not (bundle_dir / "data").exists()
    assert not (bundle_dir / ".venv").exists()

    # 5. Extra flags forwarding (-SkipVoiceModels, -NonInteractive, -SkipBridge, -SkipSearxng)
    proc_flags = subprocess.run(
        [
            "cmd.exe",
            "/c",
            "deploy.cmd",
            "dry-run",
            "-SkipVoiceModels",
            "-NonInteractive",
            "-SkipBridge",
            "-SkipSearxng",
        ],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_flags.returncode == 0, (
        f"deploy.cmd dry-run with extra flags failed:\nSTDOUT:\n{proc_flags.stdout}\nSTDERR:\n{proc_flags.stderr}"
    )
    assert "SkipVoiceModels" in proc_flags.stdout
    assert "SkipBridge" in proc_flags.stdout
    assert "SkipSearxng" in proc_flags.stdout
    assert sorted(p.relative_to(bundle_dir).as_posix() for p in bundle_dir.rglob("*")) == files_before

    # 6. Sibling offline voice_models directory is detected in dry-run without copying
    offline_voice = unpacked_root / "voice_models" / "sherpa"
    offline_voice.mkdir(parents=True)
    proc_offline = subprocess.run(
        ["cmd.exe", "/c", "deploy.cmd", "dry-run"],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_offline.returncode == 0, proc_offline.stderr
    assert "offline voice_models" in proc_offline.stdout.lower()
    assert not (bundle_dir / "data").exists()

    # 7. deploy.cmd help exits 0 and documents subcommands & flags
    proc_help = subprocess.run(
        ["cmd.exe", "/c", "deploy.cmd", "help"],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    assert proc_help.returncode == 0, proc_help.stderr
    for token in ("upgrade", "dry-run", "stop", "stop-all", "-SkipVoiceModels", "-NonInteractive"):
        assert token in proc_help.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="Windows deployer secret generation & idempotency check")
def test_windows_deployer_secret_generation_and_upgrade_idempotency(tmp_path: Path) -> None:
    import re

    pwsh = shutil.which("powershell.exe") or shutil.which("powershell")
    assert pwsh, "powershell.exe not found on Windows"

    ps_text = WIN_DEPLOY_PS1_PATH.read_text(encoding="utf-8")
    assert "-InitConfigOnly" not in ps_text and "$InitConfigOnly" not in ps_text, (
        "deploy_windows.ps1 must not expose undocumented -InitConfigOnly CLI switch"
    )
    assert "$VenvPython" not in ps_text, "Dead $VenvPython variable must be removed from deploy_windows.ps1"
    assert "filter='data'" in ps_text or 'filter="data"' in ps_text, (
        "deploy_windows.ps1 Python tarfile fallback must use filter='data' to prevent tar-slip"
    )
    assert "[System.IO.File]::Replace" in ps_text and "[System.IO.File]::Move" in ps_text, (
        "deploy_windows.ps1 must write .env files atomically via temp file + File.Replace/File.Move"
    )
    assert "-OnlyHomeAssistant" in ps_text, (
        "deploy_windows.ps1 must delegate Home Assistant startup to run_local.ps1 -OnlyHomeAssistant"
    )
    assert "BootstrapPython" in ps_text, (
        "deploy_windows.ps1 must pass resolved Python 3.13 via -BootstrapPython to run_local.ps1 -Setup"
    )
    run_local_text = LAUNCHER_PATH.read_text(encoding="utf-8")
    assert "[switch]$OnlyHomeAssistant" in run_local_text
    assert "[string]$BootstrapPython" in run_local_text

    bundle_dir = tmp_path / "win_bundle"
    (bundle_dir / "scripts").mkdir(parents=True)
    shutil.copy2(WIN_DEPLOY_CMD_PATH, bundle_dir / "deploy.cmd")
    shutil.copy2(WIN_DEPLOY_PS1_PATH, bundle_dir / "scripts" / "deploy_windows.ps1")
    shutil.copy2(LAUNCHER_PATH, bundle_dir / "scripts" / "run_local.ps1")
    shutil.copy2(REPO_ROOT / ".env.example", bundle_dir / ".env.example")

    deploy_ps1_copy = bundle_dir / "scripts" / "deploy_windows.ps1"

    def _run_init_config(extra_args: str = "") -> subprocess.CompletedProcess[str]:
        ps_cmd = (
            f". '{deploy_ps1_copy}' {extra_args}; "
            "$res = Initialize-EnvConfig; "
            "$res | ConvertTo-Json -Compress"
        )
        return subprocess.run(
            [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            cwd=str(bundle_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )

    # 1. Fresh config initialization via dot-sourced Initialize-EnvConfig creates .env & .env.ha.local (UTF-8 no BOM)
    proc_init = _run_init_config()
    assert proc_init.returncode == 0, (
        f"Dot-sourced Initialize-EnvConfig failed:\nSTDOUT:\n{proc_init.stdout}\nSTDERR:\n{proc_init.stderr}"
    )
    init_json = json.loads(proc_init.stdout.strip().splitlines()[-1])
    assert init_json["OwnerTokenGenerated"] is True

    env_path = bundle_dir / ".env"
    ha_env_path = bundle_dir / ".env.ha.local"
    assert env_path.is_file() and ha_env_path.is_file()
    assert not env_path.read_bytes().startswith(b"\xef\xbb\xbf"), ".env must be UTF-8 without BOM"
    assert not ha_env_path.read_bytes().startswith(b"\xef\xbb\xbf"), ".env.ha.local must be UTF-8 without BOM"

    env_first = _parse_env_template(env_path)
    ha_first = _parse_env_template(ha_env_path)

    assert env_first["API_TOKENS"].startswith("owner:")
    owner_token = env_first["API_TOKENS"].split("owner:", 1)[1]
    assert re.fullmatch(r"[0-9a-f]{48}", owner_token), f"Expected 48-char hex owner token, got {owner_token!r}"
    assert ha_first["AEGIS_OWNER_TOKEN"] == owner_token
    assert re.fullmatch(r"[0-9a-f]{48}", env_first["VOICE_STATION_TOKEN"])
    assert re.fullmatch(r"[0-9a-f]{64}", env_first["SEARXNG_SECRET"])
    assert re.fullmatch(r"[0-9a-f]{48}", ha_first["AEGIS_BRIDGE_TOKEN"])
    assert re.fullmatch(r"[0-9a-f]{48}", ha_first["AEGIS_BRIDGE_WEBHOOK_SECRET"])
    assert re.fullmatch(r"[0-9a-f]{48}", ha_first["HA_EVENT_SECRET"])
    assert ha_first["HA_ACCESS_TOKEN"] == ""
    assert ha_first["AEGIS_CORE_URL"] == "http://127.0.0.1:8001"
    assert ha_first["HA_BASE_URL"] == "http://127.0.0.1:8123"

    distinct_secrets = {
        owner_token,
        env_first["VOICE_STATION_TOKEN"],
        env_first["SEARXNG_SECRET"],
        ha_first["AEGIS_BRIDGE_TOKEN"],
        ha_first["AEGIS_BRIDGE_WEBHOOK_SECRET"],
        ha_first["HA_EVENT_SECRET"],
    }
    assert len(distinct_secrets) == 6, "All generated secrets must be distinct random values"

    # 2. Populate HA_ACCESS_TOKEN, then re-run and run with -Upgrade: all existing secrets & HA_ACCESS_TOKEN stay verbatim
    real_ha_token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.operator-ha-token-123"
    ha_text = ha_env_path.read_text(encoding="utf-8").replace(
        "HA_ACCESS_TOKEN=",
        f"HA_ACCESS_TOKEN={real_ha_token}",
        1,
    )
    ha_env_path.write_text(ha_text, encoding="utf-8")

    for extra_args in ("", "-Upgrade"):
        proc_rerun = _run_init_config(extra_args)
        assert proc_rerun.returncode == 0, f"Initialize-EnvConfig ({extra_args}) failed:\n{proc_rerun.stdout}\n{proc_rerun.stderr}"
        rerun_json = json.loads(proc_rerun.stdout.strip().splitlines()[-1])
        assert rerun_json["OwnerTokenGenerated"] is False
        env_after = _parse_env_template(env_path)
        ha_after = _parse_env_template(ha_env_path)
        assert env_after["API_TOKENS"] == env_first["API_TOKENS"]
        assert env_after["VOICE_STATION_TOKEN"] == env_first["VOICE_STATION_TOKEN"]
        assert env_after["SEARXNG_SECRET"] == env_first["SEARXNG_SECRET"]
        assert ha_after["AEGIS_OWNER_TOKEN"] == owner_token
        assert ha_after["AEGIS_BRIDGE_TOKEN"] == ha_first["AEGIS_BRIDGE_TOKEN"]
        assert ha_after["AEGIS_BRIDGE_WEBHOOK_SECRET"] == ha_first["AEGIS_BRIDGE_WEBHOOK_SECRET"]
        assert ha_after["HA_EVENT_SECRET"] == ha_first["HA_EVENT_SECRET"]
        assert ha_after["HA_ACCESS_TOKEN"] == real_ha_token

    # 3. Pre-existing multi-user API_TOKENS in .env propagates owner token into newly created .env.ha.local
    ha_env_path.unlink()
    env_path.write_text(
        'BACKEND_PORT=8011\nAPI_TOKENS="owner:custom-owner-99,guest:guest-tok"\nVOICE_STATION_TOKEN="custom-vs"\nSEARXNG_SECRET="custom-sx"\n',
        encoding="utf-8",
    )
    proc_existing = _run_init_config()
    assert proc_existing.returncode == 0, proc_existing.stderr
    existing_json = json.loads(proc_existing.stdout.strip().splitlines()[-1])
    assert existing_json["OwnerTokenGenerated"] is False
    env_custom = _parse_env_template(env_path)
    ha_custom = _parse_env_template(ha_env_path)
    assert env_custom["API_TOKENS"] == "owner:custom-owner-99,guest:guest-tok"
    assert env_custom["VOICE_STATION_TOKEN"] == "custom-vs"
    assert env_custom["SEARXNG_SECRET"] == "custom-sx"
    assert ha_custom["AEGIS_OWNER_TOKEN"] == "custom-owner-99"
    assert ha_custom["AEGIS_CORE_URL"] == "http://127.0.0.1:8011"

    # 4. run_local.ps1 -OnlyHomeAssistant -DryRun exits 0 even without .venv
    proc_only_ha = subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(bundle_dir / "scripts" / "run_local.ps1"),
            "-OnlyHomeAssistant",
            "-DryRun",
        ],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc_only_ha.returncode == 0, f"run_local.ps1 -OnlyHomeAssistant -DryRun failed:\n{proc_only_ha.stdout}\n{proc_only_ha.stderr}"
    assert "Home Assistant" in proc_only_ha.stdout
    assert "Assistant Core" not in proc_only_ha.stdout

    # 5. deploy.cmd stop delegates cleanly to scripts\run_local.ps1 -Stop
    proc_stop = subprocess.run(
        ["cmd.exe", "/c", "deploy.cmd", "stop"],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc_stop.returncode == 0, f"deploy.cmd stop failed:\n{proc_stop.stdout}\n{proc_stop.stderr}"
    assert "[STOP]" in proc_stop.stdout


def _find_working_bash() -> str | None:
    candidates: list[str] = []
    if sys.platform == "win32":
        git_cli = shutil.which("git")
        if git_cli:
            git_root = Path(git_cli).resolve().parent.parent
            candidates.extend(
                [
                    str(git_root / "bin" / "bash.exe"),
                    str(git_root / "usr" / "bin" / "bash.exe"),
                ]
            )
        candidates.extend(
            [
                r"C:\Program Files\Git\bin\bash.exe",
                r"C:\Program Files\Git\usr\bin\bash.exe",
                r"C:\Program Files (x86)\Git\bin\bash.exe",
            ]
        )
    which_bash = shutil.which("bash")
    if which_bash:
        candidates.append(which_bash)

    seen: set[str] = set()
    for candidate in candidates:
        norm = os.path.normcase(os.path.abspath(candidate))
        if norm in seen or not os.path.isfile(candidate):
            continue
        seen.add(norm)
        try:
            probe = subprocess.run(
                [candidate, "-c", "true"],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except OSError:
            continue
        if probe.returncode == 0:
            return candidate
    return None


def test_linux_deployer_syntax_and_dry_run_in_unpacked_release_bundle(tmp_path: Path) -> None:
    assert DEPLOY_SCRIPT_PATH.is_file(), f"Missing Linux deployer script: {DEPLOY_SCRIPT_PATH}"
    raw_bytes = DEPLOY_SCRIPT_PATH.read_bytes()
    assert b"\r" not in raw_bytes, "deploy/home-node/deploy.sh must use strictly LF line endings"
    assert raw_bytes.startswith(b"#!/usr/bin/env bash\n")
    assert b"set -euo pipefail\n" in raw_bytes

    # Verify build_release.py rejects CRLF in executable scripts
    mod = _load_build_release_module()
    with pytest.raises(ValueError, match="LF-only"):
        mod._write_validated_zip(
            tmp_path / "bad.zip",
            "bundle",
            [("deploy.sh", b"#!/usr/bin/env bash\r\necho hi\r\n")],
            executable_paths=frozenset({"deploy.sh"}),
        )

    bash_exe = _find_working_bash()
    if not bash_exe:
        pytest.skip("No working bash interpreter found on PATH")

    # 1. Shell syntax check (bash -n)
    proc_syntax = subprocess.run(
        [bash_exe, "-n", str(DEPLOY_SCRIPT_PATH)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc_syntax.returncode == 0, f"bash -n deploy.sh failed:\n{proc_syntax.stderr}\n{proc_syntax.stdout}"

    # 2. Build & unpack Linux release archive into isolated tmp_path
    out_dir = tmp_path / "releases"
    proc_build = subprocess.run(
        [sys.executable, str(BUILD_RELEASE_SCRIPT), "--target", "linux", "--output-dir", str(out_dir)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_build.returncode == 0, proc_build.stderr
    zips = list(out_dir.glob("aegis-home-node-linux-*.zip"))
    assert len(zips) == 1

    unpacked_root = tmp_path / "unpacked"
    with zipfile.ZipFile(zips[0], "r") as zf:
        zf.extractall(unpacked_root)
    bundle_dirs = [p for p in unpacked_root.iterdir() if p.is_dir()]
    assert len(bundle_dirs) == 1
    bundle_dir = bundle_dirs[0]
    files_before = sorted(p.relative_to(bundle_dir).as_posix() for p in bundle_dir.rglob("*"))

    # 3. Default --dry-run (fresh install, Docker Ollama default)
    proc_default = subprocess.run(
        [bash_exe, "deploy.sh", "--dry-run"],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_default.returncode == 0, (
        f"deploy.sh --dry-run failed (rc={proc_default.returncode}):\nSTDOUT:\n{proc_default.stdout}\nSTDERR:\n{proc_default.stderr}"
    )
    out = proc_default.stdout
    step_markers = [f"[{i}/11]" for i in range(1, 12)]
    positions = [out.find(marker) for marker in step_markers]
    assert all(pos != -1 for pos in positions), f"Missing step markers in dry-run output:\n{out}"
    assert positions == sorted(positions), f"Steps out of order: {positions}\n{out}"
    assert "mode=fresh-install" in out
    assert "--profile local-llm" in out
    assert "http://ollama:11434/v1" in out
    assert "qwen2.5:3b" in out and "bge-m3" in out and "ai-agent-llm" in out
    assert "sherpa-onnx-zipformer-vi-30M-int8-2026-02-09.tar.bz2" in out
    assert "silero_vad.onnx" in out and "vi_VN-vais1000-medium" in out
    assert "/etc/systemd/system/aegis-home-node.service" in out
    assert "Owner Console URL:" in out and ":8001/ui/" in out
    assert not (bundle_dir / ".env.home-node").exists(), "--dry-run must not create .env.home-node"
    assert sorted(p.relative_to(bundle_dir).as_posix() for p in bundle_dir.rglob("*")) == files_before

    # 4. Combined flags: --dry-run --upgrade --host-ollama --headless --configure-ufw --skip-voice-models --non-interactive
    custom_install_dir = tmp_path / "never_created_install_dir"
    proc_combo = subprocess.run(
        [
            bash_exe,
            "deploy.sh",
            "--dry-run",
            "--upgrade",
            "--host-ollama",
            "--headless",
            "--configure-ufw",
            "--skip-voice-models",
            "--non-interactive",
            "--install-dir",
            str(custom_install_dir),
        ],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_combo.returncode == 0, (
        f"deploy.sh combined --dry-run failed (rc={proc_combo.returncode}):\nSTDOUT:\n{proc_combo.stdout}\nSTDERR:\n{proc_combo.stderr}"
    )
    combo_out = proc_combo.stdout
    assert "mode=upgrade" in combo_out
    assert "ollama=host-ollama" in combo_out
    assert "http://host.docker.internal:11434/v1" in combo_out
    assert "--profile local-llm" not in combo_out
    assert "docker-compose.audio.yml" not in combo_out
    assert "Skipping voice model provisioning (--skip-voice-models)" in combo_out
    assert "--non-interactive active" in combo_out
    idx_ssh_allow = combo_out.find("ufw allow")
    idx_ufw_enable = combo_out.find("ufw --force enable")
    assert idx_ssh_allow != -1 and idx_ufw_enable != -1 and idx_ssh_allow < idx_ufw_enable, (
        f"UFW must allow SSH before enabling:\n{combo_out}"
    )
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"):
        assert cidr in combo_out
    assert "8001/tcp" in combo_out and "8123/tcp" in combo_out
    assert "DOCKER-USER" in combo_out and "/etc/ufw/after.rules" in combo_out
    assert "ufw reload" in combo_out
    assert "9120, 11434, 11435, 8888" in combo_out
    assert not custom_install_dir.exists(), "--dry-run must not create --install-dir"
    assert not (bundle_dir / ".env.home-node").exists(), "--dry-run must not create .env.home-node"

    # 5. Forced --audio includes docker-compose.audio.yml, and sibling offline .tar is detected
    dummy_tar = unpacked_root / f"{bundle_dir.name}-images.tar"
    dummy_tar.write_bytes(b"placeholder")
    proc_audio = subprocess.run(
        [bash_exe, "deploy.sh", "--dry-run", "--audio"],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_audio.returncode == 0, proc_audio.stderr
    assert "-f docker-compose.audio.yml" in proc_audio.stdout
    assert "docker load -i" in proc_audio.stdout
    assert not (bundle_dir / ".env.home-node").exists()

    # 6. --help succeeds; conflicting/unknown flags fail cleanly
    proc_help = subprocess.run(
        [bash_exe, "deploy.sh", "--help"],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    assert proc_help.returncode == 0
    for flag in ("--upgrade", "--dry-run", "--audio", "--headless", "--host-ollama", "--skip-voice-models", "--configure-ufw", "--install-dir", "--non-interactive"):
        assert flag in proc_help.stdout

    proc_conflict = subprocess.run(
        [bash_exe, "deploy.sh", "--dry-run", "--audio", "--headless"],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    assert proc_conflict.returncode == 2

    proc_unknown = subprocess.run(
        [bash_exe, "deploy.sh", "--unknown-flag"],
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    assert proc_unknown.returncode == 2


def test_linux_deployer_env_secret_parser_upgrade_idempotency_and_hardening(tmp_path: Path) -> None:
    import re

    deploy_text = DEPLOY_SCRIPT_PATH.read_text(encoding="utf-8")
    assert "umask 077" in deploy_text, "deploy.sh must create secret temp files under umask 077"
    assert "DOCKER-USER" in deploy_text
    assert "# BEGIN AEGIS-DOCKER-LAN" in deploy_text and "# END AEGIS-DOCKER-LAN" in deploy_text
    assert "resolve_env_read_source" in deploy_text
    assert 'if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then' in deploy_text
    assert "systemctl is-active --quiet" in deploy_text and "systemctl restart" in deploy_text
    assert "docker inspect -f" in deploy_text and "running:healthy" in deploy_text
    assert 'die "Required containers failed health check' in deploy_text
    assert 'die "voice-station --check-config failed"' in deploy_text
    assert "--check-config || warn" not in deploy_text, (
        "voice-station --check-config failures must fail deployment non-zero, not be swallowed by warn"
    )

    bash_exe = _find_working_bash()
    if not bash_exe:
        pytest.skip("No working bash interpreter found on PATH")

    install_dir = tmp_path / "install"
    install_dir.mkdir(parents=True)
    shutil.copy2(ENV_EXAMPLE_PATH, install_dir / ".env.home-node.example")
    env_file = install_dir / ".env.home-node"
    after_rules = tmp_path / "after.rules"
    after_rules.write_text("# existing ufw after.rules\n*filter\nCOMMIT\n", encoding="utf-8")

    deploy_sh_posix = DEPLOY_SCRIPT_PATH.as_posix()
    install_dir_posix = install_dir.as_posix()
    env_file_posix = env_file.as_posix()
    after_rules_posix = after_rules.as_posix()

    # 1. Source deploy.sh and execute step_init_env on fresh install directory
    fresh_cmd = (
        f'source "{deploy_sh_posix}"\n'
        f'INSTALL_DIR="{install_dir_posix}"\n'
        f'ENV_FILE="{env_file_posix}"\n'
        'TARGET_LLM_URL="http://ollama:11434/v1"\n'
        "step_init_env\n"
    )
    proc_fresh = subprocess.run(
        [bash_exe, "-c", fresh_cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_fresh.returncode == 0, f"step_init_env fresh failed:\n{proc_fresh.stdout}\n{proc_fresh.stderr}"
    assert env_file.is_file()

    env_first = _parse_env_template(env_file)
    assert env_first["API_TOKENS"].startswith("owner:")
    owner_token = env_first["API_TOKENS"].split("owner:", 1)[1]
    assert re.fullmatch(r"[0-9a-f]{48}", owner_token), f"Expected 48-char hex owner token, got {owner_token!r}"
    assert env_first["AEGIS_OWNER_TOKEN"] == owner_token
    assert env_first["LOCAL_LLM_BASE_URL"] == "http://ollama:11434/v1"

    secret_keys = (
        "AEGIS_BRIDGE_TOKEN",
        "AEGIS_BRIDGE_WEBHOOK_SECRET",
        "HA_EVENT_SECRET",
        "VOICE_STATION_TOKEN",
        "SEARXNG_SECRET",
    )
    for sk in secret_keys:
        assert re.fullmatch(r"[0-9a-f]{48}", env_first[sk]), f"Expected 48-char hex for {sk}, got {env_first[sk]!r}"

    distinct = {owner_token, *(env_first[sk] for sk in secret_keys)}
    assert len(distinct) == 6, "All 6 generated Linux secrets must be distinct random values"

    # 2. Set custom HA_ACCESS_TOKEN via upsert_env_value, verify read_env_value, re-run step_init_env with UPGRADE=1
    custom_ha_token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.aegis-linux-token+abc/123=="
    upgrade_cmd = (
        f'source "{deploy_sh_posix}"\n'
        f'INSTALL_DIR="{install_dir_posix}"\n'
        f'ENV_FILE="{env_file_posix}"\n'
        'TARGET_LLM_URL="http://ollama:11434/v1"\n'
        f'upsert_env_value "{env_file_posix}" "HA_ACCESS_TOKEN" "{custom_ha_token}"\n'
        f'READBACK="$(read_env_value "{env_file_posix}" "HA_ACCESS_TOKEN")"\n'
        'printf "READBACK=%s\\n" "$READBACK"\n'
        "UPGRADE=1\n"
        "step_init_env\n"
        f'install_ufw_docker_lan_rules 8001 "{after_rules_posix}"\n'
        f'install_ufw_docker_lan_rules 8001 "{after_rules_posix}"\n'
    )
    proc_upgrade = subprocess.run(
        [bash_exe, "-c", upgrade_cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_upgrade.returncode == 0, f"step_init_env upgrade failed:\n{proc_upgrade.stdout}\n{proc_upgrade.stderr}"
    assert f"READBACK={custom_ha_token}" in proc_upgrade.stdout

    env_after = _parse_env_template(env_file)
    assert env_after["API_TOKENS"] == env_first["API_TOKENS"]
    assert env_after["AEGIS_OWNER_TOKEN"] == owner_token
    for sk in secret_keys:
        assert env_after[sk] == env_first[sk], f"Upgrade must preserve {sk}"
    assert env_after["HA_ACCESS_TOKEN"] == custom_ha_token
    assert env_after["LOCAL_LLM_BASE_URL"] == "http://ollama:11434/v1"

    # 3. Verify DOCKER-USER LAN filter block was written idempotently (exactly once)
    rules_text = after_rules.read_text(encoding="utf-8")
    assert rules_text.count("# BEGIN AEGIS-DOCKER-LAN") == 1
    assert rules_text.count("# END AEGIS-DOCKER-LAN") == 1
    for expected_rule in (
        ":DOCKER-USER - [0:0]",
        "-F DOCKER-USER",
        "--ctstate ESTABLISHED,RELATED -j RETURN",
        "--dport 8001 -s 127.0.0.0/8 -j RETURN",
        "--dport 8001 -s 10.0.0.0/8 -j RETURN",
        "--dport 8001 -s 172.16.0.0/12 -j RETURN",
        "--dport 8001 -s 192.168.0.0/16 -j RETURN",
        "--dport 8001 -j DROP",
    ):
        assert expected_rule in rules_text, f"Missing expected DOCKER-USER rule: {expected_rule}"


def test_release_workflow_structure_permissions_ghcr_and_bundle_publishing() -> None:
    assert RELEASE_WORKFLOW_PATH.is_file(), f"Missing release workflow: {RELEASE_WORKFLOW_PATH}"

    data = yaml.safe_load(RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)

    # PyYAML 1.1 parses bare `on:` as boolean True
    triggers = data.get("on") if "on" in data else data.get(True)
    assert isinstance(triggers, dict), "Workflow must define triggers mapping"

    push_cfg = triggers.get("push")
    assert isinstance(push_cfg, dict) and "v*" in (push_cfg.get("tags") or []), (
        "Workflow must trigger on push tags matching 'v*'"
    )

    dispatch_cfg = triggers.get("workflow_dispatch")
    assert isinstance(dispatch_cfg, dict), "Workflow must support workflow_dispatch"
    dispatch_inputs = dispatch_cfg.get("inputs") or {}
    assert "version" in dispatch_inputs, "workflow_dispatch must accept optional 'version' input"
    assert dispatch_inputs["version"].get("required") is False
    assert dispatch_inputs["version"].get("type") == "string"

    # Least-privilege permissions
    top_perms = data.get("permissions")
    assert top_perms == {}, "Top-level permissions should default-deny ({})"

    jobs = data.get("jobs")
    assert isinstance(jobs, dict) and jobs, "Workflow must define jobs"

    all_steps: list[dict[str, Any]] = []
    saw_packages_write = False
    saw_contents_write = False
    for job_name, job_cfg in jobs.items():
        assert isinstance(job_cfg, dict)
        perms = job_cfg.get("permissions")
        assert isinstance(perms, dict), f"Job '{job_name}' must declare explicit least-privilege permissions"
        assert set(perms.keys()) <= {"contents", "packages"}, (
            f"Job '{job_name}' requests unexpected permissions: {perms}"
        )
        if perms.get("packages") == "write":
            saw_packages_write = True
        if perms.get("contents") == "write":
            saw_contents_write = True
        steps = job_cfg.get("steps") or []
        assert isinstance(steps, list)
        all_steps.extend(step for step in steps if isinstance(step, dict))

    assert saw_packages_write, "Workflow must grant packages: write to push GHCR images"
    assert saw_contents_write, "Workflow must grant contents: write to publish GitHub Releases"

    # GHCR login step
    login_steps = [s for s in all_steps if str(s.get("uses", "")).startswith("docker/login-action@")]
    assert login_steps, "Workflow must log in to GHCR via docker/login-action"
    assert any((s.get("with") or {}).get("registry") == "ghcr.io" for s in login_steps)

    # Both runtime and voice-station image targets built from deploy/home-node/Dockerfile and pushed to GHCR
    build_push_steps = [s for s in all_steps if str(s.get("uses", "")).startswith("docker/build-push-action@")]
    targets_seen: dict[str, dict[str, Any]] = {}
    for step in build_push_steps:
        step_with = step.get("with") or {}
        target = str(step_with.get("target", ""))
        if target:
            targets_seen[target] = step_with

    assert "runtime" in targets_seen, "Workflow must build & push 'runtime' target"
    assert "voice-station" in targets_seen, "Workflow must build & push 'voice-station' target"
    for target, expected_img in (
        ("runtime", "aegis-home-node-runtime"),
        ("voice-station", "aegis-home-node-voice"),
    ):
        cfg = targets_seen[target]
        assert cfg.get("file") == "deploy/home-node/Dockerfile"
        assert cfg.get("push") is True
        tags_str = str(cfg.get("tags", ""))
        assert "ghcr.io/" in tags_str and expected_img in tags_str, (
            f"Target '{target}' must push '{expected_img}' to ghcr.io, got tags: {tags_str!r}"
        )

    # Metadata resolution reuses scripts.build_release version helpers (no inline tomllib/regex duplication)
    run_blocks = [str(s.get("run", "")) for s in all_steps if "run" in s]
    assert any(
        "scripts.build_release" in block
        and "read_project_version" in block
        and "validate_version" in block
        for block in run_blocks
    ), "Workflow metadata step must reuse read_project_version and validate_version from scripts/build_release.py"
    assert not any("tomllib" in block for block in run_blocks), (
        "Workflow must not duplicate inline tomllib version parsing"
    )

    # Build sourceless Linux & Windows bundles via build_release.py --target all
    assert any(
        "scripts/build_release.py" in block and "--target all" in block
        for block in run_blocks
    ), "Workflow must run scripts/build_release.py --target all"

    # Upload workflow artifacts
    artifact_steps = [s for s in all_steps if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert artifact_steps, "Workflow must upload generated release zip bundles as workflow artifacts"
    assert any("dist/releases" in str((s.get("with") or {}).get("path", "")) for s in artifact_steps)

    # Publish GitHub Release on BOTH v* tag pushes and manual workflow_dispatch with explicit tag_name
    release_steps = [
        s for s in all_steps
        if str(s.get("uses", "")).startswith("softprops/action-gh-release@")
        or "gh release" in str(s.get("run", ""))
    ]
    assert release_steps, "Workflow must publish release bundles to a GitHub Release"
    assert any(
        "refs/tags/v" in str(s.get("if", ""))
        and "workflow_dispatch" in str(s.get("if", ""))
        and (s.get("with") or {}).get("tag_name") == "${{ needs.publish-images.outputs.version }}"
        and "dist/releases" in str((s.get("with") or {}).get("files", ""))
        for s in release_steps
    ), "GitHub Release upload step must run for v* tag pushes and workflow_dispatch with explicit tag_name and dist/releases/*.zip"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell 5.1 native exit-code probe check")
def test_windows_scripts_preserve_native_exit_codes_and_prefer_python313() -> None:
    """Guard against PS 5.1 Select-Object -First 1 poisoning $LASTEXITCODE to -1 on py/docker probes."""
    pwsh = shutil.which("powershell.exe") or shutil.which("powershell")
    assert pwsh, "powershell.exe not found on Windows"

    for ps_path in (LAUNCHER_PATH, WIN_DEPLOY_PS1_PATH):
        ps_text = ps_path.read_text(encoding="utf-8")
        assert "Invoke-QuietNativeFirstLine" in ps_text, f"{ps_path.name} must use Invoke-QuietNativeFirstLine"
        for line in ps_text.splitlines():
            if "Invoke-QuietNative " in line and "Select-Object -First" in line:
                pytest.fail(
                    f"{ps_path.name} pipes Invoke-QuietNative into Select-Object -First (poisons $LASTEXITCODE in PS 5.1): {line}"
                )

    probe_cmd = (
        f". '{WIN_DEPLOY_PS1_PATH}'; "
        f"$r = Invoke-QuietNativeFirstLine -Exe '{sys.executable}' -Arguments @('--version'); "
        "if ($r.ExitCode -ne 0 -or -not $r.Line) { Write-Error ('Probe failed: rc=' + $r.ExitCode); exit 1 }; "
        "Write-Output ('PROBE_OK=' + $r.Line)"
    )
    proc_probe = subprocess.run(
        [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", probe_cmd],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc_probe.returncode == 0, (
        f"Invoke-QuietNativeFirstLine probe failed:\nSTDOUT:\n{proc_probe.stdout}\nSTDERR:\n{proc_probe.stderr}"
    )
    assert "PROBE_OK=Python 3.13" in proc_probe.stdout

