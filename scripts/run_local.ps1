<#
.SYNOPSIS
Start, health-check, or cleanly stop the Aegis Home Node local stack on Windows:
Home Assistant -> Home Assistant Device Bridge -> Assistant Core -> Voice Station,
plus optional Android Companion Device over USB adb reverse.

.EXAMPLES
  .\scripts\run_local.ps1                       # Start all 4 Home Node services + Android companion
  .\scripts\run_local.ps1 -SkipVoiceStation     # Headless mode (skip Voice Station when no audio)
  .\scripts\run_local.ps1 -DryRun -SkipDevice   # Validate config, ordering, and voice capabilities only
  .\scripts\run_local.ps1 -BuildApk             # Also rebuild & install Release AOT arm64 APK
  .\scripts\run_local.ps1 -SkipBridge           # Skip Docker Home Assistant & HA Bridge
  .\scripts\run_local.ps1 -Stop                 # Stop Voice Station, Assistant Core & HA Bridge
  .\scripts\run_local.ps1 -Stop -StopDocker     # Also stop Docker container aegis-home-assistant
#>
[CmdletBinding()]
param(
    [switch]$Stop,
    [switch]$StopDocker,
    [switch]$BuildApk,
    [switch]$SkipBridge,
    [switch]$SkipVoiceStation,
    [switch]$SkipDevice,
    [switch]$DryRun,
    [string]$DeviceSerial = "",
    [string]$HaEnvFile = ".env.ha.local",
    [string]$HaContainerName = "aegis-home-assistant",
    [string]$PythonExe = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvPython = if ($PythonExe) { $PythonExe } else { Join-Path $RepoRoot ".venv\Scripts\python.exe" }
$DataDir = Join-Path $RepoRoot "data"
$LogDir = Join-Path $DataDir "logs"
$PidFile = Join-Path $DataDir "local_pids.json"
$CorePort = 8001
$BridgePort = 9120
$HaPort = 8123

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
            $stopOrder = @("voice_station", "assistant_core", "ha_bridge")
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
            Invoke-QuietNative -Exe "docker" -Arguments @("stop", $HaContainerName) | Out-Null
            if ($LASTEXITCODE -eq 0) {
                Write-Host "[STOP] Stopped Docker container $HaContainerName"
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

if ($Stop) {
    Stop-TrackedProcesses
    exit 0
}

if (-not (Test-Path $VenvPython)) {
    throw "Python virtualenv not found at $VenvPython. Create it first (see docs/HOME_NODE_GUIDE.md)."
}

if (-not $DryRun) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}

$envMain = Read-EnvMap -Path (Join-Path $RepoRoot ".env")
if ($envMain.ContainsKey("BACKEND_PORT") -and $envMain["BACKEND_PORT"]) {
    $CorePort = [int]$envMain["BACKEND_PORT"]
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
    "Home Assistant"        = "pending"
    "Home Assistant Bridge" = "pending"
    "Assistant Core"        = "pending"
    "Voice Station"         = "pending"
}

if ($DryRun) {
    Write-Host "=== Aegis Home Node Launcher (DRY RUN - no daemons will be started or stopped) ==="
}

# 0. Pre-check Local LLM / Ollama
Write-Host "[0/5] Checking local LLM / Ollama..."
if (Test-TcpPort -Port 11434) {
    Write-Host "  OK: Ollama is listening on 127.0.0.1:11434"
} else {
    Write-Warning "  Ollama is NOT listening on 127.0.0.1:11434. Start Ollama before chatting."
}
if ($envMain.ContainsKey("LOCAL_EMBEDDING_BASE_URL") -and $envMain["LOCAL_EMBEDDING_BASE_URL"]) {
    try {
        $embUri = [Uri]$envMain["LOCAL_EMBEDDING_BASE_URL"]
        if (($embUri.Host -eq "127.0.0.1" -or $embUri.Host -eq "localhost") -and $embUri.Port -ne 11434) {
            if (-not (Test-TcpPort -Port $embUri.Port)) {
                Write-Warning "  Embedding server at $($embUri.Host):$($embUri.Port) is not running (RAG embedding may degrade)."
            }
        }
    } catch { }
}

# 1. Home Assistant (Service 1 of 4)
if (-not $SkipBridge) {
    Write-Host "[1/5] Home Assistant (Docker container '$HaContainerName', 127.0.0.1:$HaPort)..."
    if ($DryRun) {
        $hasDocker = [bool](Get-Command docker -ErrorAction SilentlyContinue)
        $haUp = Test-TcpPort -Port $HaPort
        Write-Host "  DRY-RUN: Would ensure Docker container '$HaContainerName' is running and health-check 127.0.0.1:$HaPort (docker_cli=$hasDocker, port_open=$haUp)"
        $serviceStatus["Home Assistant"] = if ($haUp) { "dry-run (already listening)" } else { "dry-run (planned)" }
    } elseif (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Warning "  docker CLI not found; skipping Home Assistant container check."
        $serviceStatus["Home Assistant"] = "skipped (docker missing)"
    } else {
        $running = (Invoke-QuietNative -Exe "docker" -Arguments @("ps", "--filter", "name=^/${HaContainerName}$", "--format", "{{.Names}}") | Select-Object -First 1)
        if ("$running".Trim() -ne $HaContainerName) {
            $exists = (Invoke-QuietNative -Exe "docker" -Arguments @("ps", "-a", "--filter", "name=^/${HaContainerName}$", "--format", "{{.Names}}") | Select-Object -First 1)
            if ("$exists".Trim() -eq $HaContainerName) {
                Write-Host "  Starting existing container $HaContainerName..."
                Invoke-QuietNative -Exe "docker" -Arguments @("start", $HaContainerName) | Out-Null
            } else {
                Write-Warning "  Container '$HaContainerName' does not exist yet. See docs/LOCAL_RUN_GUIDE.md Step 2 to create it."
            }
        }
        if (Wait-TcpPort -Port $HaPort -TimeoutSeconds 30 -Label "Home Assistant") {
            Write-Host "  OK: Home Assistant is reachable at http://127.0.0.1:$HaPort"
            $serviceStatus["Home Assistant"] = "healthy (http://127.0.0.1:$HaPort)"
        } else {
            $serviceStatus["Home Assistant"] = "unhealthy (port $HaPort closed)"
        }
    }
} else {
    Write-Host "[1/5] Skipping Home Assistant (-SkipBridge)"
    $serviceStatus["Home Assistant"] = "skipped (-SkipBridge)"
}

# 2. Home Assistant Bridge (Service 2 of 4)
if (-not $SkipBridge) {
    Write-Host "[2/5] Home Assistant Bridge (127.0.0.1:$BridgePort)..."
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
    Write-Host "[2/5] Skipping Home Assistant Bridge (-SkipBridge)"
    $serviceStatus["Home Assistant Bridge"] = "skipped (-SkipBridge)"
}

# 3. Assistant Core (Service 3 of 4)
Write-Host "[3/5] Assistant Core (127.0.0.1:$CorePort)..."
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

if ($DryRun) {
    Write-Host "  DRY-RUN: Would launch 'python -m app.main' on 127.0.0.1:$CorePort (port_open=$coreAlreadyUp, voice_token=$voiceTokenSource)"
    $serviceStatus["Assistant Core"] = if ($coreAlreadyUp) { "dry-run (already listening)" } else { "dry-run (planned)" }
} elseif ($coreAlreadyUp) {
    Write-Host "  OK: Assistant Core is already listening on 127.0.0.1:$CorePort"
    $serviceStatus["Assistant Core"] = "healthy (already running)"
} else {
    $coreOut = Join-Path $LogDir "assistant_core.out.log"
    $coreErr = Join-Path $LogDir "assistant_core.err.log"
    $coreExtraEnv = @{}
    if ($voiceToken) {
        $coreExtraEnv["VOICE_STATION_TOKEN"] = $voiceToken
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

# 4. Voice Station (Service 4 of 4)
if (-not $SkipVoiceStation) {
    Write-Host "[4/5] Voice Station (python -m voice_station -> http://127.0.0.1:$CorePort)..."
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
} else {
    Write-Host "[4/5] Skipping Voice Station (-SkipVoiceStation)"
    $serviceStatus["Voice Station"] = "skipped (-SkipVoiceStation)"
}

if (-not $DryRun) {
    $pids | ConvertTo-Json | Set-Content -Path $PidFile -Encoding UTF8
}

# 5. Connect Android Companion Device over USB adb reverse (+ optional APK build) & launch app
if (-not $SkipDevice -and -not $DryRun) {
    Write-Host "[5/5] Connecting Android Companion Device via USB..."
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
    Write-Host "[5/5] Skipping Android device step (-DryRun)"
} else {
    Write-Host "[5/5] Skipping Android device step (-SkipDevice)"
}

Write-Host ""
Write-Host "=== Aegis Home Node Status ==="
foreach ($svcName in $serviceStatus.Keys) {
    Write-Host ("  {0,-22} : {1}" -f $svcName, $serviceStatus[$svcName])
}
Write-Host "  Assistant Core URL     : http://127.0.0.1:$CorePort"
Write-Host "  Owner Console URL      : http://127.0.0.1:$CorePort/ui/"
if (-not $SkipBridge) {
    Write-Host "  HA Bridge URL          : http://127.0.0.1:$BridgePort"
    Write-Host "  Home Assistant URL     : http://127.0.0.1:$HaPort"
}
Write-Host "  Logs                   : $LogDir"
Write-Host "  Stop stack             : .\scripts\run_local.ps1 -Stop"
