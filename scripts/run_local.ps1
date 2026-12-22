<#
.SYNOPSIS
Start, bootstrap, health-check, or cleanly stop the full Aegis Home Node stack on Windows:
Ollama (Chat :11434 & Embedding :11435) -> Home Assistant (:8123) -> Home Assistant Device Bridge (:9120)
-> SearXNG (:8888) -> Assistant Core (:8001) -> Voice Station, plus optional Android Companion Device over USB adb reverse.

.EXAMPLES
  .\scripts\run_local.cmd                       # Start full stack directly from cmd.exe
  .\scripts\run_local.cmd setup                 # First-time PC setup (.venv, [voice], .env, Ollama env) + start
  .\scripts\run_local.cmd dry-run               # Validate config, ordering, and voice capabilities only
  .\scripts\run_local.cmd stop                  # Stop Voice Station, Assistant Core, HA Bridge & Ollama
  .\scripts\run_local.cmd stop-all              # Also stop Docker containers (aegis-home-assistant, aegis-searxng)
  .\scripts\run_local.ps1 -SkipVoiceStation     # Headless mode (skip Voice Station when no audio)
  .\scripts\run_local.ps1 -SkipOllama           # Skip launching local Ollama (e.g. external LLM)
  .\scripts\run_local.ps1 -SkipSearxng          # Skip Docker SearXNG local Web Source search engine
  .\scripts\run_local.ps1 -BuildApk             # Also rebuild & install Release AOT arm64 APK
  .\scripts\run_local.ps1 -SkipBridge           # Skip Docker Home Assistant & HA Bridge
#>
[CmdletBinding()]
param(
    [switch]$Stop,
    [switch]$StopDocker,
    [switch]$Setup,
    [switch]$OnlyHomeAssistant,
    [switch]$BuildApk,
    [switch]$SkipOllama,
    [switch]$SkipBridge,
    [switch]$SkipSearxng,
    [switch]$SkipVoiceStation,
    [switch]$SkipDevice,
    [switch]$DryRun,
    [string]$DeviceSerial = "",
    [string]$EnvFile = ".env",
    [string]$HaEnvFile = ".env.ha.local",
    [string]$HaContainerName = "aegis-home-assistant",
    [string]$HaVolumeName = "aegis_ha_test_config",
    [string]$SearxngContainerName = "aegis-searxng",
    [int]$SearxngPort = 8888,
    [string]$OllamaKeepAlive = "",
    [string]$PythonExe = "",
    [string]$BootstrapPython = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPython = if ($PythonExe) { $PythonExe } else { Join-Path $VenvDir "Scripts\python.exe" }
$DataDir = Join-Path $RepoRoot "data"
$LogDir = Join-Path $DataDir "logs"
$PidFile = Join-Path $DataDir "local_pids.json"
$CorePort = 8001
$BridgePort = 9120
$HaPort = 8123
$OllamaChatPort = 11434
$OllamaEmbedPort = 0

function Test-TcpPort {
    param([string]$HostName = "127.0.0.1", [int]$Port, [int]$TimeoutMs = 400)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect($HostName, $Port, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)) {
            return $false
        }
        $client.EndConnect($iar)
        return $true
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

function Wait-TcpPort {
    param([int]$Port, [int]$TimeoutSeconds = 30, [string]$Label = "service")
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-TcpPort -Port $Port) {
            return $true
        }
        Start-Sleep -Milliseconds 500
    }
    Write-Warning "$Label did not open 127.0.0.1:$Port within ${TimeoutSeconds}s."
    return $false
}

function Test-HttpEndpoint {
    param(
        [string]$Url,
        [hashtable]$Headers = @{},
        [int]$TimeoutSeconds = 4
    )
    try {
        $resp = Invoke-WebRequest -Uri $Url -Headers $Headers -UseBasicParsing -TimeoutSec $TimeoutSeconds -ErrorAction Stop
        return ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 400)
    } catch {
        return $false
    }
}

function Test-SearxngJsonEndpoint {
    param(
        [string]$Url,
        [int]$TimeoutSeconds = 5
    )
    try {
        $resp = Invoke-WebRequest -Uri $Url -Headers @{ "Accept" = "application/json" } -UseBasicParsing -MaximumRedirection 0 -TimeoutSec $TimeoutSeconds -ErrorAction Stop
        if ($resp.StatusCode -ne 200) {
            return $false
        }
        $payload = $resp.Content | ConvertFrom-Json -ErrorAction Stop
        if ($null -eq $payload -or $payload -is [System.Array] -or $payload -isnot [PSCustomObject]) {
            return $false
        }
        $resultsProp = $payload.PSObject.Properties["results"]
        if ($null -eq $resultsProp) {
            return $false
        }
        return ($resultsProp.Value -is [System.Array])
    } catch {
        return $false
    }
}

function Read-EnvMap {
    param([string]$Path)
    $map = @{}
    if (-not (Test-Path $Path)) {
        return $map
    }
    foreach ($line in (Get-Content $Path)) {
        if ($line -match '^\s*#') { continue }
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
            $val = $matches[2].Trim()
            if (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'"))) {
                $val = $val.Substring(1, $val.Length - 2)
            }
            $map[$matches[1]] = $val
        }
    }
    return $map
}

function Invoke-QuietNative {
    param([string]$Exe, [string[]]$Arguments)
    # Windows PowerShell 5.1 turns any native stderr (like adb daemon startup) into a terminating error under Stop.
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        return & $Exe @Arguments 2>&1
    } finally {
        $ErrorActionPreference = $prev
    }
}

function New-EphemeralSecret {
    param([int]$NumBytes = 16)
    $bytes = New-Object byte[] $NumBytes
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
    } finally {
        $rng.Dispose()
    }
    return ([System.BitConverter]::ToString($bytes) -replace '-', '').ToLowerInvariant()
}

function Start-ProcessWithEnv {
    param(
        [string]$FilePath,
        [string[]]$ArgumentList,
        [string]$WorkingDirectory,
        [string]$StdOutPath,
        [string]$StdErrPath,
        [hashtable]$ExtraEnv = @{}
    )
    $prevEnv = @{}
    foreach ($k in $ExtraEnv.Keys) {
        $prevEnv[$k] = [Environment]::GetEnvironmentVariable($k, "Process")
        [Environment]::SetEnvironmentVariable($k, [string]$ExtraEnv[$k], "Process")
    }
    try {
        return Start-Process -FilePath $FilePath `
            -ArgumentList $ArgumentList `
            -WorkingDirectory $WorkingDirectory `
            -WindowStyle Hidden `
            -RedirectStandardOutput $StdOutPath `
            -RedirectStandardError $StdErrPath `
            -PassThru
    } finally {
        foreach ($k in $prevEnv.Keys) {
            [Environment]::SetEnvironmentVariable($k, $prevEnv[$k], "Process")
        }
    }
}

function Stop-TrackedProcesses {
    if (Test-Path $PidFile) {
        try {
            $saved = Get-Content $PidFile -Raw | ConvertFrom-Json
            $stopOrder = @("voice_station", "assistant_core", "ha_bridge", "ollama_embed", "ollama_chat")
            $handled = @{}
            foreach ($name in $stopOrder) {
                $prop = $saved.PSObject.Properties[$name]
                if ($null -ne $prop) {
                    $handled[$name] = $true
                    $procId = [int]$prop.Value
                    if ($procId -gt 0) {
                        $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
                        if ($proc) {
                            Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
                            Write-Host "[STOP] Stopped $name (PID $procId)"
                        }
                    }
                }
            }
            foreach ($prop in $saved.PSObject.Properties) {
                if ($handled.ContainsKey($prop.Name)) { continue }
                $procId = [int]$prop.Value
                if ($procId -gt 0) {
                    $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
                    if ($proc) {
                        Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
                        Write-Host "[STOP] Stopped $($prop.Name) (PID $procId)"
                    }
                }
            }
        } catch {
            Write-Warning "Could not parse ${PidFile}: $_"
        }
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    } else {
        Write-Host "[STOP] No tracked PID file found at $PidFile"
    }

    if ($StopDocker) {
        if (Get-Command docker -ErrorAction SilentlyContinue) {
            foreach ($containerName in @($HaContainerName, $SearxngContainerName)) {
                Invoke-QuietNative -Exe "docker" -Arguments @("stop", $containerName) | Out-Null
                if ($LASTEXITCODE -eq 0) {
                    Write-Host "[STOP] Stopped Docker container $containerName"
                }
            }
        }
    }
}

function Resolve-AdbSerial {
    param([string]$Preferred)
    if (-not (Get-Command adb -ErrorAction SilentlyContinue)) {
        return $null
    }
    if ($Preferred) {
        return $Preferred
    }
    $lines = Invoke-QuietNative -Exe "adb" -Arguments @("devices")
    foreach ($line in $lines) {
        $text = "$line"
        if ($text -match '^(\S+)\s+device\b') {
            return $matches[1]
        }
    }
    return $null
}

function Invoke-VoiceStationProbe {
    param(
        [string]$PythonPath,
        [hashtable]$VoiceEnv
    )
    $prevEnv = @{}
    foreach ($k in $VoiceEnv.Keys) {
        $prevEnv[$k] = [Environment]::GetEnvironmentVariable($k, "Process")
        [Environment]::SetEnvironmentVariable($k, [string]$VoiceEnv[$k], "Process")
    }
    try {
        $rawLines = Invoke-QuietNative -Exe $PythonPath -Arguments @("-m", "voice_station", "--check-config")
        $exitCode = $LASTEXITCODE
        $rawText = ($rawLines | ForEach-Object { "$_" }) -join "`n"
        if ($exitCode -ne 0) {
            return @{ ok = $false; error = "voice_station --check-config exited $exitCode"; raw = $rawText; data = $null }
        }
        $jsonStart = $rawText.IndexOf('{')
        if ($jsonStart -lt 0) {
            return @{ ok = $false; error = "No JSON output from voice_station --check-config"; raw = $rawText; data = $null }
        }
        $parsed = $rawText.Substring($jsonStart) | ConvertFrom-Json
        return @{ ok = $true; error = ""; raw = $rawText; data = $parsed }
    } catch {
        return @{ ok = $false; error = "$($_.Exception.Message)"; raw = ""; data = $null }
    } finally {
        foreach ($k in $prevEnv.Keys) {
            [Environment]::SetEnvironmentVariable($k, $prevEnv[$k], "Process")
        }
    }
}

function Resolve-OllamaExe {
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source) {
        return $cmd.Source
    }
    $defaultPath = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
    if (Test-Path $defaultPath) {
        return $defaultPath
    }
    return $null
}

function Get-OllamaModelNames {
    param([int]$Port)
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/tags" -TimeoutSec 4 -ErrorAction Stop
        $names = @()
        if ($resp -and $resp.models) {
            foreach ($m in $resp.models) {
                if ($m.name) { $names += [string]$m.name }
            }
        }
        return $names
    } catch {
        return @()
    }
}

function Test-OllamaModelPresent {
    param([string[]]$AvailableNames, [string]$ModelName)
    foreach ($n in $AvailableNames) {
        if ($n -eq $ModelName -or $n -eq "${ModelName}:latest") {
            return $true
        }
    }
    return $false
}

function Invoke-OllamaCli {
    param([string]$OllamaExe, [int]$Port, [string[]]$Arguments)
    $prevHost = [Environment]::GetEnvironmentVariable("OLLAMA_HOST", "Process")
    [Environment]::SetEnvironmentVariable("OLLAMA_HOST", "127.0.0.1:$Port", "Process")
    try {
        return Invoke-QuietNative -Exe $OllamaExe -Arguments $Arguments
    } finally {
        [Environment]::SetEnvironmentVariable("OLLAMA_HOST", $prevHost, "Process")
    }
}

function Resolve-LoopbackPort {
    param([string]$UrlText, [int]$FallbackPort = 0)
    if (-not $UrlText) {
        return $FallbackPort
    }
    try {
        $u = [Uri]$UrlText
        if ($u.Host -eq "127.0.0.1" -or $u.Host -eq "localhost") {
            return [int]$u.Port
        }
    } catch { }
    return $FallbackPort
}

function Resolve-BundledWheel {
    param([string]$RootDir)
    $distDir = Join-Path $RootDir "dist"
    if (-not (Test-Path $distDir)) {
        return $null
    }
    $wheels = @(Get-ChildItem -Path $distDir -Filter "ai_agent-*.whl" -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending)
    if ($wheels.Count -gt 0) {
        return $wheels[0]
    }
    return $null
}

function Invoke-QuietNativeFirstLine {
    param([string]$Exe, [string[]]$Arguments)
    # Never pipe native commands into Select-Object -First 1 in PS 5.1: early pipeline stop poisons $LASTEXITCODE to -1.
    $lines = @(Invoke-QuietNative -Exe $Exe -Arguments $Arguments)
    $rc = $LASTEXITCODE
    $first = if ($lines.Count -gt 0) { "$($lines[0])".Trim() } else { "" }
    return @{ Line = $first; ExitCode = $rc }
}

function Start-HomeAssistantService {
    Write-Host "[1/6] Home Assistant (Docker container '$HaContainerName', 127.0.0.1:$HaPort)..."
    if ($DryRun) {
        $hasDocker = [bool](Get-Command docker -ErrorAction SilentlyContinue)
        $haUp = Test-TcpPort -Port $HaPort
        Write-Host "  DRY-RUN: Would verify Docker daemon, auto-create volume '$HaVolumeName' + container '$HaContainerName' if missing (or start it), and health-check 127.0.0.1:$HaPort (docker_cli=$hasDocker, port_open=$haUp)"
        if ($haUp) { return "dry-run (already listening)" }
        return "dry-run (planned)"
    }
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Warning "  docker CLI not found; skipping Home Assistant container check."
        return "skipped (docker missing)"
    }
    Invoke-QuietNative -Exe "docker" -Arguments @("info", "--format", "{{.ServerVersion}}") | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "  Docker Desktop daemon is not running. Start Docker Desktop first to run Home Assistant."
        return "unhealthy (docker daemon offline)"
    }
    $running = (Invoke-QuietNativeFirstLine -Exe "docker" -Arguments @("ps", "--filter", "name=^/${HaContainerName}$", "--format", "{{.Names}}")).Line
    if ($running -ne $HaContainerName) {
        $exists = (Invoke-QuietNativeFirstLine -Exe "docker" -Arguments @("ps", "-a", "--filter", "name=^/${HaContainerName}$", "--format", "{{.Names}}")).Line
        if ($exists -eq $HaContainerName) {
            Write-Host "  Starting existing container $HaContainerName..."
            Invoke-QuietNative -Exe "docker" -Arguments @("start", $HaContainerName) | Out-Null
        } else {
            Write-Host "  Creating Docker volume '$HaVolumeName' and container '$HaContainerName'..."
            Invoke-QuietNative -Exe "docker" -Arguments @("volume", "create", $HaVolumeName) | Out-Null
            Invoke-QuietNative -Exe "docker" -Arguments @(
                "run", "-d",
                "--name", $HaContainerName,
                "--restart", "unless-stopped",
                "-p", "127.0.0.1:${HaPort}:8123",
                "-v", "${HaVolumeName}:/config",
                "-e", "TZ=Asia/Ho_Chi_Minh",
                "ghcr.io/home-assistant/home-assistant:stable"
            ) | Out-Null
            if ($LASTEXITCODE -ne 0) {
                Write-Warning "  Failed to create container '$HaContainerName' (exit $LASTEXITCODE)."
            }
        }
    }
    if (Wait-TcpPort -Port $HaPort -TimeoutSeconds 45 -Label "Home Assistant") {
        $httpDeadline = (Get-Date).AddSeconds(45)
        while ((Get-Date) -lt $httpDeadline) {
            if ((Test-HttpEndpoint -Url "http://127.0.0.1:$HaPort/manifest.json" -TimeoutSeconds 3) -or (Test-HttpEndpoint -Url "http://127.0.0.1:$HaPort" -TimeoutSeconds 3)) {
                break
            }
            Start-Sleep -Seconds 2
        }
        Write-Host "  OK: Home Assistant is reachable at http://127.0.0.1:$HaPort"
        return "healthy (http://127.0.0.1:$HaPort)"
    }
    return "unhealthy (port $HaPort closed)"
}

if ($Stop) {
    Stop-TrackedProcesses
    exit 0
}

if ($OnlyHomeAssistant) {
    $null = Start-HomeAssistantService
    exit 0
}

$envPath = if ([System.IO.Path]::IsPathRooted($EnvFile)) { $EnvFile } else { Join-Path $RepoRoot $EnvFile }
$envExamplePath = Join-Path $RepoRoot ".env.example"
$envMain = Read-EnvMap -Path $envPath

$effectiveKeepAlive = if ($OllamaKeepAlive) {
    $OllamaKeepAlive
} elseif ($envMain.ContainsKey("OLLAMA_KEEP_ALIVE") -and $envMain["OLLAMA_KEEP_ALIVE"]) {
    $envMain["OLLAMA_KEEP_ALIVE"]
} elseif ($envMain.ContainsKey("LOCAL_LLM_KEEP_ALIVE") -and $envMain["LOCAL_LLM_KEEP_ALIVE"]) {
    $envMain["LOCAL_LLM_KEEP_ALIVE"]
} else {
    "30m"
}
$effectiveFlashAttn = if ($envMain.ContainsKey("OLLAMA_FLASH_ATTENTION") -and $envMain["OLLAMA_FLASH_ATTENTION"]) {
    $envMain["OLLAMA_FLASH_ATTENTION"]
} else {
    "1"
}
$effectiveNumParallel = if ($envMain.ContainsKey("OLLAMA_NUM_PARALLEL") -and $envMain["OLLAMA_NUM_PARALLEL"]) {
    $envMain["OLLAMA_NUM_PARALLEL"]
} else {
    "2"
}

if ($Setup) {
    Write-Host "[SETUP] First-time Windows Home Node setup..."
    $hasSourceProject = Test-Path (Join-Path $RepoRoot "pyproject.toml")
    $bundledWheel = if ($hasSourceProject) { $null } else { Resolve-BundledWheel -RootDir $RepoRoot }
    if ($hasSourceProject) {
        $installMode = "editable"
        $installSpec = ".[voice]"
        $installLabel = "-e '.[voice]'"
    } elseif ($bundledWheel) {
        $installMode = "wheel"
        $installSpec = "$($bundledWheel.FullName)[voice]"
        $installLabel = "bundled wheel '$installSpec'"
    } else {
        $installMode = "missing"
        $installSpec = ""
        $installLabel = "missing package source (no pyproject.toml or dist\ai_agent-*.whl)"
    }
    $agentDesktopBin = Join-Path $DataDir "bin\agent-desktop.exe"
    if ($DryRun) {
        $hasAgentDesktop = Test-Path $agentDesktopBin
        Write-Host "  DRY-RUN: Would ensure .venv exists, install $installLabel, ensure data\bin\agent-desktop.exe via 'python -m desktop_node.installer' if missing (present=$hasAgentDesktop), create .env from .env.example if missing, and set Windows User env (OLLAMA_KEEP_ALIVE=$effectiveKeepAlive, OLLAMA_FLASH_ATTENTION=$effectiveFlashAttn, OLLAMA_NUM_PARALLEL=$effectiveNumParallel)."
    } else {
        if ($installMode -eq "missing") {
            throw "Neither pyproject.toml nor a bundled dist\ai_agent-*.whl was found in $RepoRoot."
        }
        if (-not (Test-Path $VenvPython)) {
            $bootstrapExe = $null
            if ($BootstrapPython -and (Test-Path $BootstrapPython)) {
                $bootstrapExe = $BootstrapPython
            } else {
                $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
                if ($pyLauncher -and $pyLauncher.Source) {
                    $pyProbe = Invoke-QuietNativeFirstLine -Exe $pyLauncher.Source -Arguments @("-3.13", "-c", "import sys; print(sys.executable)")
                    if ($pyProbe.ExitCode -eq 0 -and $pyProbe.Line -and (Test-Path $pyProbe.Line)) {
                        $bootstrapExe = $pyProbe.Line
                    }
                }
                if (-not $bootstrapExe) {
                    foreach ($known313 in @(
                        "C:\Python313\python.exe",
                        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe")
                    )) {
                        if ($known313 -and (Test-Path $known313)) {
                            $bootstrapExe = $known313
                            break
                        }
                    }
                }
                if (-not $bootstrapExe) {
                    $sysPy = Get-Command python -ErrorAction SilentlyContinue
                    if ($sysPy -and $sysPy.Source) {
                        $bootstrapExe = $sysPy.Source
                    }
                }
            }
            if (-not $bootstrapExe) {
                throw "Python 3.13 not found on PATH (or via py -3.13). Install Python 3.13 first."
            }
            Write-Host "  Creating virtual environment at $VenvDir using $bootstrapExe..."
            & $bootstrapExe -m venv $VenvDir
            if ($LASTEXITCODE -ne 0) { throw "Failed to create venv at $VenvDir" }
        }
        $pipExe = Join-Path (Split-Path $VenvPython -Parent) "pip.exe"
        if (Test-Path $pipExe) {
            if ($installMode -eq "wheel") {
                Write-Host "  Installing bundled wheel with [voice] dependencies ($($bundledWheel.Name))..."
                & $pipExe install $installSpec
                if ($LASTEXITCODE -ne 0) { throw "pip install '$installSpec' failed (exit $LASTEXITCODE)" }
            } else {
                Write-Host "  Installing project with [voice] dependencies..."
                Push-Location $RepoRoot
                try {
                    & $pipExe install -e ".[voice]"
                    if ($LASTEXITCODE -ne 0) { throw "pip install -e '.[voice]' failed (exit $LASTEXITCODE)" }
                } finally {
                    Pop-Location
                }
            }
        }
        if (-not (Test-Path $envPath) -and (Test-Path $envExamplePath)) {
            Copy-Item $envExamplePath $envPath
            Write-Host "  Created .env from .env.example (review tokens/models as needed)."
            $envMain = Read-EnvMap -Path $envPath
        }
        if (-not (Test-Path $agentDesktopBin)) {
            Write-Host "  Ensuring verified agent-desktop binary ($agentDesktopBin)..."
            $prevRt = [Environment]::GetEnvironmentVariable("AEGIS_RUNTIME_DIR", "Process")
            [Environment]::SetEnvironmentVariable("AEGIS_RUNTIME_DIR", $RepoRoot, "Process")
            try {
                Invoke-QuietNative -Exe $VenvPython -Arguments @("-m", "desktop_node.installer") | Out-Null
                if ($LASTEXITCODE -eq 0) {
                    Write-Host "  OK: Installed verified agent-desktop to $agentDesktopBin"
                } else {
                    Write-Warning "  Optional agent-desktop install skipped/offline (exit $LASTEXITCODE). Run 'python -m desktop_node.installer' later if using Desktop Node."
                }
            } finally {
                [Environment]::SetEnvironmentVariable("AEGIS_RUNTIME_DIR", $prevRt, "Process")
            }
        } else {
            Write-Host "  OK: agent-desktop binary already present at $agentDesktopBin"
        }
        [Environment]::SetEnvironmentVariable("OLLAMA_KEEP_ALIVE", $effectiveKeepAlive, "User")
        [Environment]::SetEnvironmentVariable("OLLAMA_FLASH_ATTENTION", $effectiveFlashAttn, "User")
        [Environment]::SetEnvironmentVariable("OLLAMA_NUM_PARALLEL", $effectiveNumParallel, "User")
        Write-Host "  Saved Windows User Ollama env: OLLAMA_KEEP_ALIVE=$effectiveKeepAlive, OLLAMA_FLASH_ATTENTION=$effectiveFlashAttn, OLLAMA_NUM_PARALLEL=$effectiveNumParallel"
    }
}

$venvReady = Test-Path $VenvPython
if (-not $venvReady -and -not $DryRun) {
    throw "Python virtualenv not found at $VenvPython. Run '.\scripts\run_local.cmd setup' or create .venv first (see docs/HOME_NODE_GUIDE.md)."
}

if (-not $DryRun) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}

if ($envMain.ContainsKey("BACKEND_PORT") -and $envMain["BACKEND_PORT"]) {
    $CorePort = [int]$envMain["BACKEND_PORT"]
}
if (-not $PSBoundParameters.ContainsKey("SearxngPort") -and $envMain.ContainsKey("SEARXNG_BASE_URL") -and $envMain["SEARXNG_BASE_URL"]) {
    $SearxngPort = Resolve-LoopbackPort -UrlText $envMain["SEARXNG_BASE_URL"] -FallbackPort $SearxngPort
}
$legacyHtmlOverride = (
    -not $PSBoundParameters.ContainsKey("SearxngPort") `
    -and $envMain.ContainsKey("SEARXNG_BASE_URL") `
    -and (-not $envMain["SEARXNG_BASE_URL"]) `
    -and $envMain.ContainsKey("WEB_SEARCH_HTML_URL") `
    -and [bool]$envMain["WEB_SEARCH_HTML_URL"]
)
$searxngSettingsPath = Join-Path $RepoRoot "deploy\home-node\searxng\settings.yml"
$searxngSecret = ""
$searxngSecretSource = "auto-generated"
if ($envMain.ContainsKey("SEARXNG_SECRET") -and $envMain["SEARXNG_SECRET"] -and ($envMain["SEARXNG_SECRET"] -notmatch 'CHANGE_ME|^<')) {
    $searxngSecret = $envMain["SEARXNG_SECRET"]
    $searxngSecretSource = ".env"
} elseif ($env:SEARXNG_SECRET) {
    $searxngSecret = $env:SEARXNG_SECRET
    $searxngSecretSource = "process-env"
}
$OllamaChatPort = Resolve-LoopbackPort -UrlText $(if ($envMain.ContainsKey("LOCAL_LLM_BASE_URL")) { $envMain["LOCAL_LLM_BASE_URL"] } else { "" }) -FallbackPort 11434
$OllamaEmbedPort = Resolve-LoopbackPort -UrlText $(if ($envMain.ContainsKey("LOCAL_EMBEDDING_BASE_URL")) { $envMain["LOCAL_EMBEDDING_BASE_URL"] } else { "" }) -FallbackPort 0
if ($OllamaEmbedPort -eq $OllamaChatPort) {
    $OllamaEmbedPort = 0
}
$embedModelName = if ($envMain.ContainsKey("LOCAL_EMBEDDING_MODEL_ID") -and $envMain["LOCAL_EMBEDDING_MODEL_ID"]) {
    $envMain["LOCAL_EMBEDDING_MODEL_ID"]
} else {
    "bge-m3"
}

$haEnvPath = if ([System.IO.Path]::IsPathRooted($HaEnvFile)) { $HaEnvFile } else { Join-Path $RepoRoot $HaEnvFile }
$haEnv = Read-EnvMap -Path $haEnvPath
if ($haEnv.ContainsKey("AEGIS_BRIDGE_PORT") -and $haEnv["AEGIS_BRIDGE_PORT"]) {
    $BridgePort = [int]$haEnv["AEGIS_BRIDGE_PORT"]
}

# Resolve VOICE_STATION_TOKEN cleanly from .env or process environment.
$voiceToken = ""
$voiceTokenSource = "unset"
if ($envMain.ContainsKey("VOICE_STATION_TOKEN") -and $envMain["VOICE_STATION_TOKEN"]) {
    $voiceToken = $envMain["VOICE_STATION_TOKEN"]
    $voiceTokenSource = ".env"
} elseif ($env:VOICE_STATION_TOKEN) {
    $voiceToken = $env:VOICE_STATION_TOKEN
    $voiceTokenSource = "process-env"
}

$pids = @{}
if (Test-Path $PidFile) {
    try {
        $existing = Get-Content $PidFile -Raw | ConvertFrom-Json
        foreach ($prop in $existing.PSObject.Properties) {
            $pids[$prop.Name] = [int]$prop.Value
        }
    } catch { }
}

$serviceStatus = [ordered]@{
    "Ollama Chat"           = "pending"
    "Ollama Embedding"      = if ($OllamaEmbedPort -gt 0) { "pending" } else { "shared (:$OllamaChatPort)" }
    "Home Assistant"        = "pending"
    "Home Assistant Bridge" = "pending"
    "SearXNG Web Search"    = "pending"
    "Assistant Core"        = "pending"
    "Voice Station"         = "pending"
}

if ($DryRun) {
    Write-Host "=== Aegis Home Node Launcher (DRY RUN - no daemons will be started or stopped) ==="
}

# 0. Local LLM / Ollama (Chat :11434 + optional dedicated Embedding :11435)
if (-not $SkipOllama) {
    $embedLabel = if ($OllamaEmbedPort -gt 0) { " & Embedding 127.0.0.1:$OllamaEmbedPort" } else { "" }
    Write-Host "[0/6] Ollama LLM (Chat 127.0.0.1:$OllamaChatPort$embedLabel, keep_alive=$effectiveKeepAlive)..."
    $ollamaExe = Resolve-OllamaExe
    if ($DryRun) {
        $chatUp = Test-TcpPort -Port $OllamaChatPort
        $embedUp = if ($OllamaEmbedPort -gt 0) { Test-TcpPort -Port $OllamaEmbedPort } else { $false }
        $embedDryLabel = if ($OllamaEmbedPort -gt 0) { " and Embedding (:$OllamaEmbedPort, port_open=$embedUp)" } else { "" }
        Write-Host "  DRY-RUN: Would ensure Ollama Chat (:$OllamaChatPort, port_open=$chatUp)$embedDryLabel are running with OLLAMA_KEEP_ALIVE=$effectiveKeepAlive, OLLAMA_FLASH_ATTENTION=$effectiveFlashAttn, OLLAMA_NUM_PARALLEL=$effectiveNumParallel, and verify ai-agent-llm + $embedModelName (ollama_exe=$([bool]$ollamaExe))"
        $serviceStatus["Ollama Chat"] = if ($chatUp) { "dry-run (already listening)" } else { "dry-run (planned)" }
        if ($OllamaEmbedPort -gt 0) {
            $serviceStatus["Ollama Embedding"] = if ($embedUp) { "dry-run (already listening)" } else { "dry-run (planned)" }
        }
    } elseif (-not $ollamaExe) {
        Write-Warning "  ollama.exe not found on PATH or %LOCALAPPDATA%\Programs\Ollama. Install Ollama or pass -SkipOllama."
        $serviceStatus["Ollama Chat"] = "skipped (ollama missing)"
        if ($OllamaEmbedPort -gt 0) { $serviceStatus["Ollama Embedding"] = "skipped (ollama missing)" }
    } else {
        # 0a. Chat Ollama server (default :11434)
        if (Test-TcpPort -Port $OllamaChatPort) {
            Write-Host "  OK: Ollama Chat is already listening on 127.0.0.1:$OllamaChatPort"
            $serviceStatus["Ollama Chat"] = "healthy (already running :$OllamaChatPort)"
        } else {
            $ollamaChatOut = Join-Path $LogDir "ollama_chat.out.log"
            $ollamaChatErr = Join-Path $LogDir "ollama_chat.err.log"
            $chatProc = Start-ProcessWithEnv `
                -FilePath $ollamaExe `
                -ArgumentList @("serve") `
                -WorkingDirectory $RepoRoot `
                -StdOutPath $ollamaChatOut `
                -StdErrPath $ollamaChatErr `
                -ExtraEnv @{
                    "OLLAMA_HOST"            = "127.0.0.1:$OllamaChatPort"
                    "OLLAMA_KEEP_ALIVE"      = $effectiveKeepAlive
                    "OLLAMA_FLASH_ATTENTION" = $effectiveFlashAttn
                    "OLLAMA_NUM_PARALLEL"    = $effectiveNumParallel
                }
            $pids["ollama_chat"] = $chatProc.Id
            if (Wait-TcpPort -Port $OllamaChatPort -TimeoutSeconds 25 -Label "Ollama Chat") {
                Write-Host "  OK: Ollama Chat started on 127.0.0.1:$OllamaChatPort (PID $($chatProc.Id))"
                $serviceStatus["Ollama Chat"] = "healthy (PID $($chatProc.Id), :$OllamaChatPort)"
            } else {
                Write-Warning "  Ollama Chat did not open port $OllamaChatPort. Check $ollamaChatErr"
                $serviceStatus["Ollama Chat"] = "unhealthy (check $ollamaChatErr)"
            }
        }

        # 0b. Dedicated Embedding Ollama server (e.g. :11435)
        if ($OllamaEmbedPort -gt 0) {
            if (Test-TcpPort -Port $OllamaEmbedPort) {
                Write-Host "  OK: Ollama Embedding is already listening on 127.0.0.1:$OllamaEmbedPort"
                $serviceStatus["Ollama Embedding"] = "healthy (already running :$OllamaEmbedPort)"
            } else {
                $ollamaEmbedOut = Join-Path $LogDir "ollama_embed.out.log"
                $ollamaEmbedErr = Join-Path $LogDir "ollama_embed.err.log"
                $embedProc = Start-ProcessWithEnv `
                    -FilePath $ollamaExe `
                    -ArgumentList @("serve") `
                    -WorkingDirectory $RepoRoot `
                    -StdOutPath $ollamaEmbedOut `
                    -StdErrPath $ollamaEmbedErr `
                    -ExtraEnv @{
                        "OLLAMA_HOST"            = "127.0.0.1:$OllamaEmbedPort"
                        "OLLAMA_KEEP_ALIVE"      = $effectiveKeepAlive
                        "OLLAMA_FLASH_ATTENTION" = $effectiveFlashAttn
                        "OLLAMA_NUM_PARALLEL"    = $effectiveNumParallel
                    }
                $pids["ollama_embed"] = $embedProc.Id
                if (Wait-TcpPort -Port $OllamaEmbedPort -TimeoutSeconds 25 -Label "Ollama Embedding") {
                    Write-Host "  OK: Ollama Embedding started on 127.0.0.1:$OllamaEmbedPort (PID $($embedProc.Id))"
                    $serviceStatus["Ollama Embedding"] = "healthy (PID $($embedProc.Id), :$OllamaEmbedPort)"
                } else {
                    Write-Warning "  Ollama Embedding did not open port $OllamaEmbedPort. Check $ollamaEmbedErr"
                    $serviceStatus["Ollama Embedding"] = "unhealthy (check $ollamaEmbedErr)"
                }
            }
        }

        # 0c. Ensure ai-agent-llm (from Modelfile.ai-agent) and embedding model exist
        if (Test-TcpPort -Port $OllamaChatPort) {
            $models = Get-OllamaModelNames -Port $OllamaChatPort
            $modelfilePath = Join-Path $RepoRoot "Modelfile.ai-agent"
            if (-not (Test-OllamaModelPresent -AvailableNames $models -ModelName "ai-agent-llm") -and (Test-Path $modelfilePath)) {
                if (-not (Test-OllamaModelPresent -AvailableNames $models -ModelName "qwen2.5:3b")) {
                    Write-Host "  Pulling base model qwen2.5:3b (first-time)..."
                    Invoke-OllamaCli -OllamaExe $ollamaExe -Port $OllamaChatPort -Arguments @("pull", "qwen2.5:3b") | Out-Null
                }
                Write-Host "  Creating ai-agent-llm from Modelfile.ai-agent..."
                Invoke-OllamaCli -OllamaExe $ollamaExe -Port $OllamaChatPort -Arguments @("create", "ai-agent-llm", "-f", $modelfilePath) | Out-Null
                if ($LASTEXITCODE -eq 0) {
                    Write-Host "  OK: Created ai-agent-llm"
                } else {
                    Write-Warning "  Failed to create ai-agent-llm from $modelfilePath (exit $LASTEXITCODE)"
                }
            }
            if (-not (Test-OllamaModelPresent -AvailableNames $models -ModelName $embedModelName)) {
                Write-Host "  Pulling embedding model $embedModelName (first-time)..."
                Invoke-OllamaCli -OllamaExe $ollamaExe -Port $OllamaChatPort -Arguments @("pull", $embedModelName) | Out-Null
            }
        }
    }
} else {
    Write-Host "[0/6] Skipping Ollama (-SkipOllama)"
    $serviceStatus["Ollama Chat"] = "skipped (-SkipOllama)"
    if ($OllamaEmbedPort -gt 0) { $serviceStatus["Ollama Embedding"] = "skipped (-SkipOllama)" }
}

# 1. Home Assistant (Docker container auto-created if missing)
if (-not $SkipBridge) {
    $serviceStatus["Home Assistant"] = Start-HomeAssistantService
} else {
    Write-Host "[1/6] Skipping Home Assistant (-SkipBridge)"
    $serviceStatus["Home Assistant"] = "skipped (-SkipBridge)"
}

# 2. Home Assistant Bridge
if (-not $SkipBridge) {
    Write-Host "[2/6] Home Assistant Bridge (127.0.0.1:$BridgePort)..."
    if ($DryRun) {
        $envExists = Test-Path $haEnvPath
        $bridgeUp = Test-TcpPort -Port $BridgePort
        Write-Host "  DRY-RUN: Would launch 'python -m bridges.home_assistant' on 127.0.0.1:$BridgePort (env_file_exists=$envExists, port_open=$bridgeUp)"
        $serviceStatus["Home Assistant Bridge"] = if ($bridgeUp) { "dry-run (already listening)" } elseif ($envExists) { "dry-run (planned)" } else { "dry-run (missing $HaEnvFile)" }
    } elseif (Test-TcpPort -Port $BridgePort) {
        Write-Host "  OK: Home Assistant Bridge is already listening on 127.0.0.1:$BridgePort"
        $serviceStatus["Home Assistant Bridge"] = "healthy (already running)"
    } elseif (-not (Test-Path $haEnvPath)) {
        Write-Warning "  $haEnvPath not found — skipping Home Assistant Bridge. Create it per docs/LOCAL_RUN_GUIDE.md."
        $serviceStatus["Home Assistant Bridge"] = "skipped (missing $HaEnvFile)"
    } elseif ((-not $haEnv.ContainsKey("HA_ACCESS_TOKEN")) -or [string]::IsNullOrWhiteSpace($haEnv["HA_ACCESS_TOKEN"]) -or ($haEnv["HA_ACCESS_TOKEN"] -match '<CHANGE_ME_|^<.*>$')) {
        Write-Warning "  HA_ACCESS_TOKEN is not set in $haEnvPath yet — skipping Home Assistant Bridge until you paste it."
        $serviceStatus["Home Assistant Bridge"] = "pending (set HA_ACCESS_TOKEN in $HaEnvFile)"
    } else {
        $bridgeOut = Join-Path $LogDir "ha_bridge.out.log"
        $bridgeErr = Join-Path $LogDir "ha_bridge.err.log"
        $bridgeProc = Start-ProcessWithEnv `
            -FilePath $VenvPython `
            -ArgumentList @("-m", "bridges.home_assistant") `
            -WorkingDirectory $RepoRoot `
            -StdOutPath $bridgeOut `
            -StdErrPath $bridgeErr `
            -ExtraEnv $haEnv
        $pids["ha_bridge"] = $bridgeProc.Id
        if (-not (Wait-TcpPort -Port $BridgePort -TimeoutSeconds 20 -Label "Home Assistant Bridge")) {
            Write-Warning "  Home Assistant Bridge did not open port $BridgePort. Check $bridgeErr"
            $serviceStatus["Home Assistant Bridge"] = "unhealthy (check $bridgeErr)"
        } else {
            $bridgeHealthOk = $true
            if ($haEnv.ContainsKey("AEGIS_BRIDGE_TOKEN") -and $haEnv["AEGIS_BRIDGE_TOKEN"]) {
                $bridgeHealthOk = Test-HttpEndpoint `
                    -Url "http://127.0.0.1:$BridgePort/health" `
                    -Headers @{ "Authorization" = "Bearer $($haEnv['AEGIS_BRIDGE_TOKEN'])" }
            }
            if ($bridgeHealthOk) {
                Write-Host "  OK: Home Assistant Bridge started (PID $($bridgeProc.Id))"
                $serviceStatus["Home Assistant Bridge"] = "healthy (PID $($bridgeProc.Id))"
            } else {
                Write-Warning "  Home Assistant Bridge listening on $BridgePort but /health reported degraded. Check $bridgeErr"
                $serviceStatus["Home Assistant Bridge"] = "degraded (PID $($bridgeProc.Id))"
            }
        }
    }
} else {
    Write-Host "[2/6] Skipping Home Assistant Bridge (-SkipBridge)"
    $serviceStatus["Home Assistant Bridge"] = "skipped (-SkipBridge)"
}

# 3. SearXNG Web Search (Docker container bound strictly to 127.0.0.1:$SearxngPort)
if (-not $SkipSearxng -and -not $legacyHtmlOverride) {
    Write-Host "[3/6] SearXNG Web Search (Docker container '$SearxngContainerName', 127.0.0.1:$SearxngPort)..."
    if ($DryRun) {
        $hasDocker = [bool](Get-Command docker -ErrorAction SilentlyContinue)
        $searxngUp = Test-TcpPort -Port $SearxngPort
        $settingsExists = Test-Path $searxngSettingsPath
        Write-Host "  DRY-RUN: Would verify Docker daemon, start or create container '$SearxngContainerName' on 127.0.0.1:${SearxngPort}:8080 mounting deploy/home-node/searxng/settings.yml:ro, and verify /search?q=ping&format=json (docker_cli=$hasDocker, settings_exists=$settingsExists, secret=$searxngSecretSource, port_open=$searxngUp)"
        $serviceStatus["SearXNG Web Search"] = if ($searxngUp) { "dry-run (already listening)" } else { "dry-run (planned)" }
    } elseif (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Warning "  docker CLI not found; skipping SearXNG container check."
        $serviceStatus["SearXNG Web Search"] = "skipped (docker missing)"
    } else {
        Invoke-QuietNative -Exe "docker" -Arguments @("info", "--format", "{{.ServerVersion}}") | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "  Docker Desktop daemon is not running. Start Docker Desktop first to run SearXNG."
            $serviceStatus["SearXNG Web Search"] = "unhealthy (docker daemon offline)"
        } else {
            $searxRunning = (Invoke-QuietNativeFirstLine -Exe "docker" -Arguments @("ps", "--filter", "name=^/${SearxngContainerName}$", "--format", "{{.Names}}")).Line
            $searxLaunchOk = $true
            if ($searxRunning -ne $SearxngContainerName) {
                $searxExists = (Invoke-QuietNativeFirstLine -Exe "docker" -Arguments @("ps", "-a", "--filter", "name=^/${SearxngContainerName}$", "--format", "{{.Names}}")).Line
                if ($searxExists -eq $SearxngContainerName) {
                    Write-Host "  Starting existing container $SearxngContainerName..."
                    Invoke-QuietNative -Exe "docker" -Arguments @("start", $SearxngContainerName) | Out-Null
                    if ($LASTEXITCODE -ne 0) {
                        Write-Warning "  Failed to start container '$SearxngContainerName' (exit $LASTEXITCODE)."
                        $searxLaunchOk = $false
                    }
                } elseif (-not (Test-Path $searxngSettingsPath)) {
                    Write-Warning "  Missing SearXNG settings file at $searxngSettingsPath."
                    $serviceStatus["SearXNG Web Search"] = "unhealthy (missing settings.yml)"
                    $searxLaunchOk = $false
                } else {
                    if (-not $searxngSecret) {
                        $searxngSecret = New-EphemeralSecret -NumBytes 32
                    }
                    Write-Host "  Creating Docker container '$SearxngContainerName' on 127.0.0.1:${SearxngPort}:8080..."
                    Invoke-QuietNative -Exe "docker" -Arguments @(
                        "run", "-d",
                        "--name", $SearxngContainerName,
                        "--restart", "unless-stopped",
                        "-p", "127.0.0.1:${SearxngPort}:8080",
                        "-e", "SEARXNG_SECRET=$searxngSecret",
                        "-v", "${searxngSettingsPath}:/etc/searxng/settings.yml:ro",
                        "docker.io/searxng/searxng:latest"
                    ) | Out-Null
                    if ($LASTEXITCODE -ne 0) {
                        Write-Warning "  Failed to create container '$SearxngContainerName' (exit $LASTEXITCODE)."
                        $searxLaunchOk = $false
                    }
                }
            }
            if ($searxLaunchOk) {
                if (Wait-TcpPort -Port $SearxngPort -TimeoutSeconds 45 -Label "SearXNG") {
                    $jsonReady = $false
                    $jsonDeadline = (Get-Date).AddSeconds(15)
                    while ((Get-Date) -lt $jsonDeadline) {
                        if (Test-SearxngJsonEndpoint -Url "http://127.0.0.1:$SearxngPort/search?q=ping&format=json" -TimeoutSeconds 5) {
                            $jsonReady = $true
                            break
                        }
                        Start-Sleep -Seconds 1
                    }
                    if ($jsonReady) {
                        Write-Host "  OK: SearXNG JSON search is ready at http://127.0.0.1:$SearxngPort"
                        $serviceStatus["SearXNG Web Search"] = "healthy (http://127.0.0.1:$SearxngPort)"
                    } else {
                        Write-Warning "  SearXNG is listening on $SearxngPort but JSON search readiness check failed (/search?q=ping&format=json)."
                        $serviceStatus["SearXNG Web Search"] = "degraded (http://127.0.0.1:$SearxngPort)"
                    }
                } else {
                    $serviceStatus["SearXNG Web Search"] = "unhealthy (port $SearxngPort closed)"
                }
            } elseif ($serviceStatus["SearXNG Web Search"] -eq "pending") {
                $serviceStatus["SearXNG Web Search"] = "unhealthy (docker start failed)"
            }
        }
    }
} elseif ($SkipSearxng) {
    Write-Host "[3/6] Skipping SearXNG Web Search (-SkipSearxng)"
    $serviceStatus["SearXNG Web Search"] = "skipped (-SkipSearxng)"
} else {
    Write-Host "[3/6] Skipping SearXNG Web Search (legacy WEB_SEARCH_HTML_URL override with empty SEARXNG_BASE_URL in .env)"
    $serviceStatus["SearXNG Web Search"] = "skipped (legacy WEB_SEARCH_HTML_URL override)"
}

# 4. Assistant Core
Write-Host "[4/6] Assistant Core (127.0.0.1:$CorePort)..."
$coreAlreadyUp = Test-TcpPort -Port $CorePort
if (-not $voiceToken) {
    if (-not $DryRun -and -not $coreAlreadyUp -and -not $SkipVoiceStation) {
        $voiceToken = New-EphemeralSecret
        $voiceTokenSource = "ephemeral-session"
        Write-Warning "  VOICE_STATION_TOKEN is not set in .env; generated an ephemeral token for this run. Set VOICE_STATION_TOKEN in .env for persistent auth."
    } else {
        Write-Warning "  VOICE_STATION_TOKEN is not set in .env. Set VOICE_STATION_TOKEN in .env for dedicated Voice Station authentication."
    }
}

$setCoreSearxngEnv = (
    -not $SkipSearxng `
    -and -not $legacyHtmlOverride `
    -and ($PSBoundParameters.ContainsKey("SearxngPort") -or -not ($envMain.ContainsKey("SEARXNG_BASE_URL") -and $envMain["SEARXNG_BASE_URL"]))
)

if ($DryRun) {
    $searxDryInfo = if ($legacyHtmlOverride) { "legacy-html-override" } elseif ($setCoreSearxngEnv) { "http://127.0.0.1:$SearxngPort" } elseif ($envMain.ContainsKey("SEARXNG_BASE_URL") -and $envMain["SEARXNG_BASE_URL"]) { $envMain["SEARXNG_BASE_URL"] } else { "unset" }
    Write-Host "  DRY-RUN: Would launch 'python -m app.main' on 127.0.0.1:$CorePort (port_open=$coreAlreadyUp, voice_token=$voiceTokenSource, searxng=$searxDryInfo, runtime_dir=$RepoRoot)"
    $serviceStatus["Assistant Core"] = if ($coreAlreadyUp) { "dry-run (already listening)" } else { "dry-run (planned)" }
} elseif ($coreAlreadyUp) {
    Write-Host "  OK: Assistant Core is already listening on 127.0.0.1:$CorePort"
    $serviceStatus["Assistant Core"] = "healthy (already running)"
} else {
    $coreOut = Join-Path $LogDir "assistant_core.out.log"
    $coreErr = Join-Path $LogDir "assistant_core.err.log"
    $coreExtraEnv = @{
        "AEGIS_RUNTIME_DIR" = $RepoRoot
    }
    if ($voiceToken) {
        $coreExtraEnv["VOICE_STATION_TOKEN"] = $voiceToken
    }
    if ($setCoreSearxngEnv) {
        $coreExtraEnv["SEARXNG_BASE_URL"] = "http://127.0.0.1:$SearxngPort"
    }
    $coreProc = Start-ProcessWithEnv `
        -FilePath $VenvPython `
        -ArgumentList @("-m", "app.main") `
        -WorkingDirectory $RepoRoot `
        -StdOutPath $coreOut `
        -StdErrPath $coreErr `
        -ExtraEnv $coreExtraEnv
    $pids["assistant_core"] = $coreProc.Id
    if (-not (Wait-TcpPort -Port $CorePort -TimeoutSeconds 25 -Label "Assistant Core")) {
        throw "Assistant Core failed to start. Check $coreErr"
    }
    $coreHealthOk = Test-HttpEndpoint -Url "http://127.0.0.1:$CorePort/health"
    if ($coreHealthOk) {
        Write-Host "  OK: Assistant Core started (PID $($coreProc.Id))"
        $serviceStatus["Assistant Core"] = "healthy (PID $($coreProc.Id))"
    } else {
        Write-Warning "  Assistant Core listening on $CorePort but /health probe failed. Check $coreErr"
        $serviceStatus["Assistant Core"] = "degraded (PID $($coreProc.Id))"
    }
}

# 5. Voice Station
if (-not $SkipVoiceStation) {
    Write-Host "[5/6] Voice Station (python -m voice_station -> http://127.0.0.1:$CorePort)..."
    $voiceEnv = @{
        "VOICE_STATION_CORE_URL" = "http://127.0.0.1:$CorePort"
    }
    if ($voiceToken) {
        $voiceEnv["VOICE_STATION_TOKEN"] = $voiceToken
    }
    foreach ($k in $envMain.Keys) {
        if ($k.StartsWith("VOICE_STATION_") -and $envMain[$k] -and -not $voiceEnv.ContainsKey($k)) {
            $voiceEnv[$k] = $envMain[$k]
        }
    }

    if ($DryRun -and -not $venvReady) {
        $dryState = "dry-run (venv not created yet)"
        Write-Host "  DRY-RUN: Would launch 'python -m voice_station' targeting http://127.0.0.1:$CorePort (token=$voiceTokenSource, state=$dryState)"
        $serviceStatus["Voice Station"] = $dryState
    } else {
        $probe = Invoke-VoiceStationProbe -PythonPath $VenvPython -VoiceEnv $voiceEnv
        $voiceDegraded = $false
        $degradedReason = ""
        if (-not $probe.ok) {
            $voiceDegraded = $true
            $degradedReason = $probe.error
        } else {
            $caps = $probe.data.capabilities
            $hasSd = [bool]$caps.dependencies.sounddevice
            $inCount = if ($null -ne $caps.input_devices) { @($caps.input_devices).Count } else { 0 }
            $outCount = if ($null -ne $caps.output_devices) { @($caps.output_devices).Count } else { 0 }
            $audioErr = "$($caps.audio_error)".Trim()
            if ((-not $hasSd) -or $audioErr -or ($inCount -eq 0) -or ($outCount -eq 0)) {
                $voiceDegraded = $true
                if ($audioErr) {
                    $degradedReason = $audioErr
                } elseif (-not $hasSd) {
                    $degradedReason = "optional [voice] dependencies not installed (pip install -e `".[voice]`")"
                } else {
                    $degradedReason = "no microphone or speaker detected (inputs=$inCount, outputs=$outCount)"
                }
            }
        }

        if ($voiceDegraded) {
            Write-Warning "  Voice Station degraded-no-audio: $degradedReason"
            Write-Host "  HINT: Assistant Core & Home Assistant remain healthy. Install optional voice deps or attach mic/speaker (see docs/HOME_NODE_GUIDE.md)."
        }

        if ($DryRun) {
            $dryState = if ($voiceDegraded) { "dry-run (degraded-no-audio)" } else { "dry-run (audio-ready)" }
            Write-Host "  DRY-RUN: Would launch 'python -m voice_station' targeting http://127.0.0.1:$CorePort (token=$voiceTokenSource, state=$dryState)"
            $serviceStatus["Voice Station"] = $dryState
        } else {
            $existingVsPid = if ($pids.ContainsKey("voice_station")) { [int]$pids["voice_station"] } else { 0 }
            $existingVsProc = if ($existingVsPid -gt 0) { Get-Process -Id $existingVsPid -ErrorAction SilentlyContinue } else { $null }
            if ($existingVsProc) {
                Write-Host "  OK: Voice Station is already running (PID $existingVsPid)"
                $serviceStatus["Voice Station"] = if ($voiceDegraded) { "degraded-no-audio (PID $existingVsPid)" } else { "ready (PID $existingVsPid)" }
            } else {
                $vsOut = Join-Path $LogDir "voice_station.out.log"
                $vsErr = Join-Path $LogDir "voice_station.err.log"
                $vsProc = Start-ProcessWithEnv `
                    -FilePath $VenvPython `
                    -ArgumentList @("-m", "voice_station") `
                    -WorkingDirectory $RepoRoot `
                    -StdOutPath $vsOut `
                    -StdErrPath $vsErr `
                    -ExtraEnv $voiceEnv
                $pids["voice_station"] = $vsProc.Id
                Start-Sleep -Milliseconds 800
                if ($vsProc.HasExited) {
                    Write-Warning "  Voice Station exited early (code $($vsProc.ExitCode)). Check $vsErr"
                    $serviceStatus["Voice Station"] = "exited (code $($vsProc.ExitCode); check $vsErr)"
                } elseif ($voiceDegraded) {
                    Write-Host "  OK: Voice Station started in degraded-no-audio mode (PID $($vsProc.Id))"
                    $serviceStatus["Voice Station"] = "degraded-no-audio (PID $($vsProc.Id))"
                } else {
                    Write-Host "  OK: Voice Station started (PID $($vsProc.Id))"
                    $serviceStatus["Voice Station"] = "ready (PID $($vsProc.Id))"
                }
            }
        }
    }
} else {
    Write-Host "[5/6] Skipping Voice Station (-SkipVoiceStation)"
    $serviceStatus["Voice Station"] = "skipped (-SkipVoiceStation)"
}

if (-not $DryRun) {
    $pids | ConvertTo-Json | Set-Content -Path $PidFile -Encoding UTF8
}

# 6. Connect Android Companion Device over USB adb reverse (+ optional APK build) & launch app
if (-not $SkipDevice -and -not $DryRun) {
    Write-Host "[6/6] Connecting Android Companion Device via USB..."
    $serial = Resolve-AdbSerial -Preferred $DeviceSerial
    if (-not $serial) {
        Write-Warning "  No Android device detected via 'adb devices'. Plug in USB (with USB Debugging enabled) and re-run."
    } else {
        Write-Host "  Detected device: $serial"
        Invoke-QuietNative -Exe "adb" -Arguments @("-s", $serial, "reverse", "tcp:$CorePort", "tcp:$CorePort") | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "adb reverse failed (exit $LASTEXITCODE)"
        }
        Write-Host "  OK: adb reverse tcp:$CorePort -> tcp:$CorePort"

        if ($BuildApk) {
            $flutterDir = Join-Path $RepoRoot "aegis_companion"
            $apkPath = Join-Path $flutterDir "build\app\outputs\flutter-apk\app-release.apk"
            Write-Host "  Building Release AOT APK (android-arm64)..."
            Push-Location $flutterDir
            $prevPref = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                & flutter build apk --release --target-platform android-arm64
                if ($LASTEXITCODE -ne 0) {
                    throw "flutter build apk failed (exit $LASTEXITCODE)"
                }
            } finally {
                $ErrorActionPreference = $prevPref
                Pop-Location
            }
            Write-Host "  Installing $apkPath..."
            Invoke-QuietNative -Exe "adb" -Arguments @("-s", $serial, "install", "-r", $apkPath) | ForEach-Object { Write-Host "    $_" }
            if ($LASTEXITCODE -ne 0) {
                throw "adb install failed (exit $LASTEXITCODE)"
            }
        }

        Invoke-QuietNative -Exe "adb" -Arguments @("-s", $serial, "shell", "am", "start", "-W", "-n", "vn.aegis.aegis_companion/.MainActivity") | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to launch Aegis Companion on $serial (exit $LASTEXITCODE)"
        }
        Write-Host "  OK: Launched Aegis Companion on $serial"
    }
} elseif ($DryRun) {
    Write-Host "[6/6] Skipping Android device step (-DryRun)"
} else {
    Write-Host "[6/6] Skipping Android device step (-SkipDevice)"
}

Write-Host ""
Write-Host "=== Aegis Home Node Status ==="
foreach ($svcName in $serviceStatus.Keys) {
    Write-Host ("  {0,-22} : {1}" -f $svcName, $serviceStatus[$svcName])
}
Write-Host "  Assistant Core URL     : http://127.0.0.1:$CorePort"
Write-Host "  Owner Console URL      : http://127.0.0.1:$CorePort/ui/"
if (-not $SkipSearxng -and -not $legacyHtmlOverride) {
    Write-Host "  SearXNG Search URL     : http://127.0.0.1:$SearxngPort"
}
if (-not $SkipBridge) {
    Write-Host "  HA Bridge URL          : http://127.0.0.1:$BridgePort"
    Write-Host "  Home Assistant URL     : http://127.0.0.1:$HaPort"
}
Write-Host "  Logs                   : $LogDir"
Write-Host "  Stop stack             : .\scripts\run_local.cmd stop"
Write-Host "  Stop stack + Docker    : .\scripts\run_local.cmd stop-all"
exit 0
