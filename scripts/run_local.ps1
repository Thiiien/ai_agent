<#
.SYNOPSIS
Start or stop the Aegis local development stack (Assistant Core, Docker Home Assistant,
Home Assistant Device Bridge, and Android Companion Device over USB adb reverse).

.EXAMPLES
  .\scripts\run_local.ps1                  # Start local stack + adb reverse + launch Android app
  .\scripts\run_local.ps1 -BuildApk        # Also rebuild & install Release AOT arm64 APK
  .\scripts\run_local.ps1 -SkipBridge      # Start Assistant Core + Android only (no HA/Docker)
  .\scripts\run_local.ps1 -Stop            # Stop Assistant Core & HA Bridge started by this script
  .\scripts\run_local.ps1 -Stop -StopDocker # Also stop Docker container aegis-home-assistant
#>
[CmdletBinding()]
param(
    [switch]$Stop,
    [switch]$StopDocker,
    [switch]$BuildApk,
    [switch]$SkipBridge,
    [switch]$SkipDevice,
    [string]$DeviceSerial = "",
    [string]$HaEnvFile = ".env.ha.local",
    [string]$HaContainerName = "aegis-home-assistant"
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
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

function Stop-TrackedProcesses {
    if (Test-Path $PidFile) {
        try {
            $saved = Get-Content $PidFile -Raw | ConvertFrom-Json
            foreach ($prop in $saved.PSObject.Properties) {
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

if ($Stop) {
    Stop-TrackedProcesses
    exit 0
}

if (-not (Test-Path $VenvPython)) {
    throw "Python virtualenv not found at $VenvPython. Create it first (see docs/LOCAL_RUN_GUIDE.md)."
}

New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
$envMain = Read-EnvMap -Path (Join-Path $RepoRoot ".env")
if ($envMain.ContainsKey("BACKEND_PORT") -and $envMain["BACKEND_PORT"]) {
    $CorePort = [int]$envMain["BACKEND_PORT"]
}

# 1. Check Ollama & optional separate embedding endpoint
Write-Host "[1/5] Checking local LLM / Ollama..."
if (Test-TcpPort -Port 11434) {
    Write-Host "  OK: Ollama is listening on 127.0.0.1:11434"
} else {
    Write-Warning "  Ollama is NOT listening on 127.0.0.1:11434. Start Ollama before chatting."
}
if ($envMain.ContainsKey("LOCAL_EMBEDDING_BASE_URL")) {
    try {
        $embUri = [Uri]$envMain["LOCAL_EMBEDDING_BASE_URL"]
        if (($embUri.Host -eq "127.0.0.1" -or $embUri.Host -eq "localhost") -and $embUri.Port -ne 11434) {
            if (-not (Test-TcpPort -Port $embUri.Port)) {
                Write-Warning "  Embedding server at $($embUri.Host):$($embUri.Port) is not running (RAG embedding may degrade). Start it or point LOCAL_EMBEDDING_BASE_URL to http://127.0.0.1:11434/v1."
            }
        }
    } catch { }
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

# 2. Ensure Docker Home Assistant container is running
if (-not $SkipBridge) {
    Write-Host "[2/5] Checking Docker Home Assistant ($HaContainerName)..."
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Warning "  docker CLI not found; skipping Home Assistant container check."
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
        }
    }
} else {
    Write-Host "[2/5] Skipping Home Assistant (-SkipBridge)"
}

# 3. Start Assistant Core
Write-Host "[3/5] Starting Assistant Core (127.0.0.1:$CorePort)..."
if (Test-TcpPort -Port $CorePort) {
    Write-Host "  OK: Assistant Core is already listening on 127.0.0.1:$CorePort"
} else {
    $coreOut = Join-Path $LogDir "assistant_core.out.log"
    $coreErr = Join-Path $LogDir "assistant_core.err.log"
    $coreProc = Start-Process -FilePath $VenvPython `
        -ArgumentList "-m", "app.main" `
        -WorkingDirectory $RepoRoot `
        -WindowStyle Hidden `
        -RedirectStandardOutput $coreOut `
        -RedirectStandardError $coreErr `
        -PassThru
    $pids["assistant_core"] = $coreProc.Id
    if (-not (Wait-TcpPort -Port $CorePort -TimeoutSeconds 25 -Label "Assistant Core")) {
        throw "Assistant Core failed to start. Check $coreErr"
    }
    Write-Host "  OK: Assistant Core started (PID $($coreProc.Id))"
}

# 4. Start Home Assistant Device Bridge
if (-not $SkipBridge) {
    $haEnvPath = if ([System.IO.Path]::IsPathRooted($HaEnvFile)) { $HaEnvFile } else { Join-Path $RepoRoot $HaEnvFile }
    Write-Host "[4/5] Starting Home Assistant Bridge (127.0.0.1:$BridgePort)..."
    if (Test-TcpPort -Port $BridgePort) {
        Write-Host "  OK: Home Assistant Bridge is already listening on 127.0.0.1:$BridgePort"
    } elseif (-not (Test-Path $haEnvPath)) {
        Write-Warning "  $haEnvPath not found — skipping Home Assistant Bridge. Create it per docs/LOCAL_RUN_GUIDE.md."
    } else {
        $haEnv = Read-EnvMap -Path $haEnvPath
        if ($haEnv.ContainsKey("AEGIS_BRIDGE_PORT") -and $haEnv["AEGIS_BRIDGE_PORT"]) {
            $BridgePort = [int]$haEnv["AEGIS_BRIDGE_PORT"]
        }
        $bridgeOut = Join-Path $LogDir "ha_bridge.out.log"
        $bridgeErr = Join-Path $LogDir "ha_bridge.err.log"
        # Apply .env.ha.local only to the child bridge process via Process env scope, then restore.
        $prevEnv = @{}
        foreach ($k in $haEnv.Keys) {
            $prevEnv[$k] = [Environment]::GetEnvironmentVariable($k, "Process")
            [Environment]::SetEnvironmentVariable($k, $haEnv[$k], "Process")
        }
        try {
            $bridgeProc = Start-Process -FilePath $VenvPython `
                -ArgumentList "-m", "bridges.home_assistant" `
                -WorkingDirectory $RepoRoot `
                -WindowStyle Hidden `
                -RedirectStandardOutput $bridgeOut `
                -RedirectStandardError $bridgeErr `
                -PassThru
            $pids["ha_bridge"] = $bridgeProc.Id
        } finally {
            foreach ($k in $prevEnv.Keys) {
                [Environment]::SetEnvironmentVariable($k, $prevEnv[$k], "Process")
            }
        }
        if (-not (Wait-TcpPort -Port $BridgePort -TimeoutSeconds 20 -Label "Home Assistant Bridge")) {
            Write-Warning "Home Assistant Bridge did not open port $BridgePort. Check $bridgeErr"
        } else {
            Write-Host "  OK: Home Assistant Bridge started (PID $($bridgeProc.Id))"
        }
    }
} else {
    Write-Host "[4/5] Skipping Home Assistant Bridge (-SkipBridge)"
}

$pids | ConvertTo-Json | Set-Content -Path $PidFile -Encoding UTF8

# 5. Connect Android Companion Device over USB adb reverse (+ optional APK build) & launch app
if (-not $SkipDevice) {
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
} else {
    Write-Host "[5/5] Skipping Android device step (-SkipDevice)"
}

Write-Host ""
Write-Host "=== Aegis Local Stack Ready ==="
Write-Host "  Assistant Core : http://127.0.0.1:$CorePort"
Write-Host "  Owner Console  : http://127.0.0.1:$CorePort/owner"
if (-not $SkipBridge) {
    Write-Host "  HA Bridge      : http://127.0.0.1:$BridgePort"
    Write-Host "  Home Assistant : http://127.0.0.1:$HaPort"
}
Write-Host "  Logs           : $LogDir"
Write-Host "  Stop stack     : .\scripts\run_local.ps1 -Stop"
