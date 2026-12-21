<#
.SYNOPSIS
One-command idempotent Windows production deployer for Aegis Home Node.
Works in both a source repository checkout and an unpacked sourceless Windows release bundle.

.EXAMPLES
  deploy.cmd                                    # Fresh or idempotent full deploy
  deploy.cmd upgrade                            # Stop daemons, keep secrets/data, upgrade & restart
  deploy.cmd dry-run                            # Preview full deploy plan with zero side effects
  deploy.cmd stop                               # Stop local daemons
  deploy.cmd stop-all                           # Stop local daemons and Docker containers
  deploy.cmd -SkipVoiceModels -NonInteractive   # Skip voice downloads and interactive prompts
#>
[CmdletBinding()]
param(
    [switch]$Upgrade,
    [switch]$DryRun,
    [switch]$SkipVoiceModels,
    [switch]$NonInteractive,
    [switch]$SkipDevice,
    [switch]$SkipVoiceStation,
    [switch]$SkipBridge,
    [switch]$SkipOllama,
    [switch]$SkipSearxng,
    [switch]$BuildApk,
    [switch]$Help,
    [string]$EnvFile = ".env",
    [string]$HaEnvFile = ".env.ha.local",
    [string]$PythonExe = "",
    [string]$HaContainerName = "aegis-home-assistant",
    [string]$HaVolumeName = "aegis_ha_test_config"
)

$ErrorActionPreference = "Stop"

$RootDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RunLocalPs1 = Join-Path $PSScriptRoot "run_local.ps1"
$EnvExamplePath = Join-Path $RootDir ".env.example"
$EnvPath = if ([System.IO.Path]::IsPathRooted($EnvFile)) { $EnvFile } else { Join-Path $RootDir $EnvFile }
$HaEnvPath = if ([System.IO.Path]::IsPathRooted($HaEnvFile)) { $HaEnvFile } else { Join-Path $RootDir $HaEnvFile }

$SherpaDirName = "sherpa-onnx-zipformer-vi-30M-int8-2026-02-09"
$SherpaTarball = "$SherpaDirName.tar.bz2"
$SherpaUrl = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/$SherpaTarball"
$SileroVadUrl = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
$PiperVoice = "vi_VN-vais1000-medium"
$PiperOnnxUrl = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/vi/vi_VN/vais1000/medium/$PiperVoice.onnx"
$PiperJsonUrl = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/vi/vi_VN/vais1000/medium/$PiperVoice.onnx.json"

function Show-Usage {
    Write-Host "Usage: deploy.cmd [COMMAND] [OPTIONS]"
    Write-Host ""
    Write-Host "One-command deployer for Aegis Home Node on Windows."
    Write-Host ""
    Write-Host "Commands:"
    Write-Host "  (default)             Fresh or idempotent full deploy"
    Write-Host "  upgrade               Stop daemons, preserve secrets/data/volumes, upgrade & start"
    Write-Host "  dry-run               Preview full deployment plan with zero host changes"
    Write-Host "  stop                  Stop local daemons (Voice Station, Core, HA Bridge, Ollama)"
    Write-Host "  stop-all              Also stop Docker containers (Home Assistant, SearXNG)"
    Write-Host "  help                  Show this usage help"
    Write-Host ""
    Write-Host "Options (PowerShell flags):"
    Write-Host "  -Upgrade              Upgrade mode (stop existing daemons first)"
    Write-Host "  -DryRun               Preview steps without writing files or touching Docker/daemons"
    Write-Host "  -SkipVoiceModels      Skip copying/downloading Vietnamese Sherpa-ONNX/VAD/Piper models"
    Write-Host "  -NonInteractive       Never pause for HA_ACCESS_TOKEN prompt"
    Write-Host "  -SkipDevice           Skip Android Companion USB adb reverse step"
    Write-Host "  -SkipVoiceStation     Headless mode (skip Voice Station)"
    Write-Host "  -SkipBridge           Skip Docker Home Assistant and HA Device Bridge"
    Write-Host "  -SkipOllama           Skip local Ollama server and model setup"
    Write-Host "  -SkipSearxng          Skip Docker SearXNG local search engine"
    Write-Host "  -BuildApk             Rebuild and install Android Companion Release APK"
    Write-Host "  -PythonExe <path>     Explicit Python 3.13 executable path"
}

function Write-DeployLog {
    param([string]$Message)
    Write-Host "[aegis-deploy] $Message"
}

function Write-DeployWarn {
    param([string]$Message)
    Write-Warning "[aegis-deploy] $Message"
}

function Invoke-QuietNative {
    param([string]$Exe, [string[]]$Arguments)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        return & $Exe @Arguments 2>&1
    } finally {
        $ErrorActionPreference = $prev
    }
}

function Test-IsPlaceholder {
    param([string]$Value)
    if ([string]::IsNullOrWhiteSpace($Value)) {
        return $true
    }
    $trimmed = $Value.Trim()
    if ($trimmed -match '<CHANGE_ME_' -or $trimmed -match '^<.*>$') {
        return $true
    }
    return $false
}

function New-RandomHexSecret {
    param([int]$NumBytes = 24)
    $bytes = New-Object byte[] $NumBytes
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
    } finally {
        $rng.Dispose()
    }
    return ([System.BitConverter]::ToString($bytes) -replace '-', '').ToLowerInvariant()
}

function Read-EnvMap {
    param([string]$Path)
    $map = @{}
    if (-not (Test-Path $Path)) {
        return $map
    }
    $rawLines = [System.IO.File]::ReadAllLines($Path, [System.Text.Encoding]::UTF8)
    foreach ($line in $rawLines) {
        if ($line -match '^\s*#') { continue }
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
            $val = $matches[2].Trim()
            if (($val.Length -ge 2) -and (
                ($val.StartsWith('"') -and $val.EndsWith('"')) -or
                ($val.StartsWith("'") -and $val.EndsWith("'"))
            )) {
                $val = $val.Substring(1, $val.Length - 2)
            }
            $map[$matches[1]] = $val
        }
    }
    return $map
}

function Write-FileAtomically {
    param(
        [string]$Path,
        [string]$Content
    )
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $tmpPath = "$Path.tmp.$PID"
    try {
        [System.IO.File]::WriteAllText($tmpPath, $Content, $utf8NoBom)
        if (Test-Path $Path) {
            [System.IO.File]::Replace($tmpPath, $Path, [NullString]::Value)
        } else {
            [System.IO.File]::Move($tmpPath, $Path)
        }
    } finally {
        if (Test-Path $tmpPath) {
            Remove-Item -Path $tmpPath -Force -ErrorAction SilentlyContinue
        }
    }
}

function Set-EnvKey {
    param(
        [string]$Path,
        [string]$Key,
        [string]$Value
    )
    $lines = New-Object System.Collections.Generic.List[string]
    if (Test-Path $Path) {
        foreach ($existing in [System.IO.File]::ReadAllLines($Path, [System.Text.Encoding]::UTF8)) {
            [void]$lines.Add($existing)
        }
    }
    $pattern = '^\s*' + [regex]::Escape($Key) + '\s*='
    $updated = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -notmatch '^\s*#' -and $lines[$i] -match $pattern) {
            $lines[$i] = "$Key=$Value"
            $updated = $true
            break
        }
    }
    if (-not $updated) {
        [void]$lines.Add("$Key=$Value")
    }
    $content = ($lines.ToArray() -join "`r`n") + "`r`n"
    Write-FileAtomically -Path $Path -Content $content
}

function Test-EnvKeyExists {
    param([string]$Path, [string]$Key)
    if (-not (Test-Path $Path)) {
        return $false
    }
    $pattern = '^\s*' + [regex]::Escape($Key) + '\s*='
    foreach ($line in [System.IO.File]::ReadAllLines($Path, [System.Text.Encoding]::UTF8)) {
        if ($line -notmatch '^\s*#' -and $line -match $pattern) {
            return $true
        }
    }
    return $false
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

function Invoke-QuietNativeFirstLine {
    param([string]$Exe, [string[]]$Arguments)
    # Never pipe native commands into Select-Object -First 1 in PS 5.1: early pipeline stop poisons $LASTEXITCODE to -1.
    $lines = @(Invoke-QuietNative -Exe $Exe -Arguments $Arguments)
    $rc = $LASTEXITCODE
    $first = if ($lines.Count -gt 0) { "$($lines[0])".Trim() } else { "" }
    return @{ Line = $first; ExitCode = $rc }
}

function Resolve-PythonCandidate {
    if ($PythonExe -and (Test-Path $PythonExe)) {
        return $PythonExe
    }
    $localVenvPy = Join-Path $RootDir ".venv\Scripts\python.exe"
    if (Test-Path $localVenvPy) {
        return $localVenvPy
    }
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher -and $pyLauncher.Source) {
        $probe = Invoke-QuietNativeFirstLine -Exe $pyLauncher.Source -Arguments @("-3.13", "-c", "import sys; print(sys.executable)")
        if ($probe.ExitCode -eq 0 -and $probe.Line -and (Test-Path $probe.Line)) {
            return $probe.Line
        }
    }
    foreach ($known313 in @(
        "C:\Python313\python.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe")
    )) {
        if ($known313 -and (Test-Path $known313)) {
            return $known313
        }
    }
    $sysPy = Get-Command python -ErrorAction SilentlyContinue
    if ($sysPy -and $sysPy.Source) {
        return $sysPy.Source
    }
    return $null
}

function Find-OfflineVoiceModelsDir {
    $parentDir = Split-Path $RootDir -Parent
    foreach ($candidate in @(
        (Join-Path $RootDir "voice_models"),
        (Join-Path $parentDir "voice_models")
    )) {
        if ((Test-Path (Join-Path $candidate "sherpa")) -or (Test-Path (Join-Path $candidate "piper"))) {
            return $candidate
        }
    }
    return $null
}

function Initialize-EnvConfig {
    $envExisted = Test-Path $EnvPath
    $haEnvExisted = Test-Path $HaEnvPath

    if (-not $envExisted) {
        if (Test-Path $EnvExamplePath) {
            Write-FileAtomically -Path $EnvPath -Content ([System.IO.File]::ReadAllText($EnvExamplePath, [System.Text.Encoding]::UTF8))
            Write-DeployLog "  Created $EnvPath from .env.example."
        } else {
            Write-FileAtomically -Path $EnvPath -Content ""
            Write-DeployLog "  Created $EnvPath."
        }
    } else {
        Write-DeployLog "  Preserved existing $EnvPath."
    }

    $envMap = Read-EnvMap -Path $EnvPath
    $haMap = Read-EnvMap -Path $HaEnvPath

    $corePort = "8001"
    if ($envMap.ContainsKey("BACKEND_PORT") -and -not [string]::IsNullOrWhiteSpace($envMap["BACKEND_PORT"])) {
        $corePort = $envMap["BACKEND_PORT"].Trim()
    }

    $curApiTokens = if ($envMap.ContainsKey("API_TOKENS")) { $envMap["API_TOKENS"] } else { "" }
    $curOwnerToken = if ($haMap.ContainsKey("AEGIS_OWNER_TOKEN")) { $haMap["AEGIS_OWNER_TOKEN"] } else { "" }
    $ownerToken = ""
    $ownerTokenGenerated = $false

    if (-not (Test-IsPlaceholder -Value $curOwnerToken)) {
        $ownerToken = $curOwnerToken.Trim()
    } elseif (-not (Test-IsPlaceholder -Value $curApiTokens) -and ($curApiTokens -match '(?:^|,)owner:([^,\s]+)')) {
        $ownerToken = $matches[1].Trim()
    } else {
        $ownerToken = New-RandomHexSecret -NumBytes 24
        $ownerTokenGenerated = $true
    }

    if (Test-IsPlaceholder -Value $curApiTokens) {
        Set-EnvKey -Path $EnvPath -Key "API_TOKENS" -Value "owner:$ownerToken"
    }

    $curVoiceToken = if ($envMap.ContainsKey("VOICE_STATION_TOKEN")) { $envMap["VOICE_STATION_TOKEN"] } else { "" }
    if (Test-IsPlaceholder -Value $curVoiceToken) {
        Set-EnvKey -Path $EnvPath -Key "VOICE_STATION_TOKEN" -Value (New-RandomHexSecret -NumBytes 24)
    }

    $curSearxSecret = if ($envMap.ContainsKey("SEARXNG_SECRET")) { $envMap["SEARXNG_SECRET"] } else { "" }
    if (Test-IsPlaceholder -Value $curSearxSecret) {
        Set-EnvKey -Path $EnvPath -Key "SEARXNG_SECRET" -Value (New-RandomHexSecret -NumBytes 32)
    }

    if (-not $haEnvExisted) {
        $initialLines = @(
            "AEGIS_CORE_URL=http://127.0.0.1:$corePort",
            "AEGIS_OWNER_TOKEN=$ownerToken",
            "AEGIS_BRIDGE_ID=home_assistant",
            "AEGIS_BRIDGE_HOST=127.0.0.1",
            "AEGIS_BRIDGE_PORT=9120",
            "AEGIS_BRIDGE_TOKEN=$(New-RandomHexSecret -NumBytes 24)",
            "AEGIS_BRIDGE_WEBHOOK_SECRET=$(New-RandomHexSecret -NumBytes 24)",
            "HA_BASE_URL=http://127.0.0.1:8123",
            "HA_EVENT_SECRET=$(New-RandomHexSecret -NumBytes 24)",
            "HA_ACCESS_TOKEN="
        )
        Write-FileAtomically -Path $HaEnvPath -Content (($initialLines -join "`r`n") + "`r`n")
        Write-DeployLog "  Created $HaEnvPath with generated bridge secrets."
    } else {
        Write-DeployLog "  Preserved existing $HaEnvPath."
        $defaults = [ordered]@{
            "AEGIS_CORE_URL"    = "http://127.0.0.1:$corePort"
            "AEGIS_BRIDGE_ID"   = "home_assistant"
            "AEGIS_BRIDGE_HOST" = "127.0.0.1"
            "AEGIS_BRIDGE_PORT" = "9120"
            "HA_BASE_URL"       = "http://127.0.0.1:8123"
        }
        foreach ($k in $defaults.Keys) {
            $v = if ($haMap.ContainsKey($k)) { $haMap[$k] } else { "" }
            if (Test-IsPlaceholder -Value $v) {
                Set-EnvKey -Path $HaEnvPath -Key $k -Value $defaults[$k]
            }
        }
        if (Test-IsPlaceholder -Value $curOwnerToken) {
            Set-EnvKey -Path $HaEnvPath -Key "AEGIS_OWNER_TOKEN" -Value $ownerToken
        }
        foreach ($sk in @("AEGIS_BRIDGE_TOKEN", "AEGIS_BRIDGE_WEBHOOK_SECRET", "HA_EVENT_SECRET")) {
            $sv = if ($haMap.ContainsKey($sk)) { $haMap[$sk] } else { "" }
            if (Test-IsPlaceholder -Value $sv) {
                Set-EnvKey -Path $HaEnvPath -Key $sk -Value (New-RandomHexSecret -NumBytes 24)
            }
        }
        if (-not (Test-EnvKeyExists -Path $HaEnvPath -Key "HA_ACCESS_TOKEN")) {
            Set-EnvKey -Path $HaEnvPath -Key "HA_ACCESS_TOKEN" -Value ""
        }
    }

    return @{
        OwnerToken          = $ownerToken
        OwnerTokenGenerated = $ownerTokenGenerated
        CorePort            = $corePort
    }
}

function Invoke-DownloadFile {
    param([string]$Url, [string]$DestPath)
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $prevProgress = $ProgressPreference
    $ProgressPreference = "SilentlyContinue"
    try {
        Invoke-WebRequest -Uri $Url -OutFile $DestPath -UseBasicParsing -ErrorAction Stop
    } finally {
        $ProgressPreference = $prevProgress
    }
}

function Expand-TarBz2 {
    param(
        [string]$ArchivePath,
        [string]$DestDir,
        [string]$PythonFallback
    )
    $tarCmd = Get-Command tar -ErrorAction SilentlyContinue
    if ($tarCmd -and $tarCmd.Source) {
        Invoke-QuietNative -Exe $tarCmd.Source -Arguments @("-xjf", $ArchivePath, "-C", $DestDir) | Out-Null
        if ($LASTEXITCODE -eq 0) {
            return
        }
    }
    if (-not $PythonFallback -or -not (Test-Path $PythonFallback)) {
        throw "Failed to extract $ArchivePath with tar and no Python interpreter is available for tarfile fallback."
    }
    $pyCode = "import sys, tarfile; tf = tarfile.open(sys.argv[1], 'r:bz2'); tf.extractall(sys.argv[2], filter='data'); tf.close()"
    $out = Invoke-QuietNative -Exe $PythonFallback -Arguments @("-c", $pyCode, $ArchivePath, $DestDir)
    if ($LASTEXITCODE -ne 0) {
        throw "Python tarfile extraction failed for ${ArchivePath}: $($out -join ' ')"
    }
}

if ($MyInvocation.InvocationName -ne ".") {
if ($Help) {
    Show-Usage
    exit 0
}

if (-not (Test-Path $RunLocalPs1)) {
    throw "Required launcher script not found: $RunLocalPs1"
}

$modeLabel = if ($Upgrade) { "upgrade" } else { "fresh-install" }
Write-DeployLog "Aegis Home Node Windows Deployer (mode=$modeLabel, dry_run=$([bool]$DryRun), root=$RootDir)"
if ($DryRun) {
    Write-DeployLog "DRY-RUN mode: no files, virtualenvs, downloads, or daemons will be modified."
}

# Step 1: Check prerequisites (Python 3.13 / existing .venv, Ollama, Docker Desktop)
Write-DeployLog "[1/6] Checking Windows prerequisites (Python 3.13, Ollama, Docker Desktop)"
$missingPrereqs = New-Object System.Collections.Generic.List[string]
$resolvedPython = Resolve-PythonCandidate
if ($resolvedPython) {
    $pyProbe = Invoke-QuietNativeFirstLine -Exe $resolvedPython -Arguments @("--version")
    $pyVerText = $pyProbe.Line
    if ($pyVerText -and ($pyVerText -notmatch '3\.13\.')) {
        Write-DeployWarn "  Python 3.13 is required by Aegis (detected: $pyVerText at $resolvedPython)."
        [void]$missingPrereqs.Add("Python 3.13 (detected $pyVerText; install via: winget install Python.Python.3.13)")
    } else {
        Write-DeployLog "  [OK] Python: $resolvedPython ($pyVerText)"
    }
} else {
    Write-DeployLog "  [MISSING] Python 3.13 (or .venv) not found. Install: winget install Python.Python.3.13"
    [void]$missingPrereqs.Add("Python 3.13 (install via: winget install Python.Python.3.13)")
}

if (-not $SkipOllama) {
    $ollamaExe = Resolve-OllamaExe
    if ($ollamaExe) {
        Write-DeployLog "  [OK] Ollama: $ollamaExe"
    } else {
        Write-DeployLog "  [MISSING] Ollama not found. Install: winget install Ollama.Ollama (or https://ollama.com/download/windows)"
        [void]$missingPrereqs.Add("Ollama (install via: winget install Ollama.Ollama)")
    }
} else {
    Write-DeployLog "  [SKIP] Ollama check (-SkipOllama)"
}

$needDocker = (-not $SkipBridge) -or (-not $SkipSearxng)
if ($needDocker) {
    $dockerCmd = Get-Command docker -ErrorAction SilentlyContinue
    if ($dockerCmd -and $dockerCmd.Source) {
        if ($DryRun) {
            Write-DeployLog "  [OK] Docker CLI: $($dockerCmd.Source) (dry-run: skipping daemon probe)"
        } else {
            $dockerProbe = Invoke-QuietNativeFirstLine -Exe $dockerCmd.Source -Arguments @("info", "--format", "{{.ServerVersion}}")
            if ($dockerProbe.ExitCode -eq 0) {
                Write-DeployLog "  [OK] Docker Desktop daemon running (Engine $($dockerProbe.Line))"
            } else {
                Write-DeployLog "  [MISSING] Docker Desktop daemon is not running. Launch Docker Desktop and wait until Engine is ready."
                [void]$missingPrereqs.Add("Docker Desktop daemon (start Docker Desktop before deploying)")
            }
        }
    } else {
        Write-DeployLog "  [MISSING] Docker Desktop CLI not found. Install: winget install Docker.DockerDesktop"
        [void]$missingPrereqs.Add("Docker Desktop (install via: winget install Docker.DockerDesktop)")
    }
} else {
    Write-DeployLog "  [SKIP] Docker Desktop check (-SkipBridge and -SkipSearxng)"
}

if (-not $DryRun -and $missingPrereqs.Count -gt 0) {
    throw ("Missing required prerequisites:`n  - " + ($missingPrereqs.ToArray() -join "`n  - "))
}

# Step 2: Under -Upgrade, stop running daemons first while preserving secrets/data/volumes
Write-DeployLog "[2/6] Managing existing Aegis daemons"
if ($Upgrade) {
    if ($DryRun) {
        Write-DeployLog "  [dry-run] Upgrade mode: would run '$RunLocalPs1 -Stop' to cleanly stop running daemons while preserving .env, .env.ha.local, data/, and Docker volumes."
    } else {
        Write-DeployLog "  Upgrade mode: stopping running daemons (preserving .env, .env.ha.local, data/, and Docker volumes)..."
        & $RunLocalPs1 -Stop
    }
} else {
    Write-DeployLog "  Fresh/idempotent deploy (existing secrets and runtime data are always preserved)."
}

# Step 3: Idempotently initialize .env and .env.ha.local with cryptographically random secrets
Write-DeployLog "[3/6] Configuring environment & secrets (.env and .env.ha.local)"
$ownerToken = ""
$ownerTokenGenerated = $false
$corePort = "8001"
if ($DryRun) {
    $envReadSource = if (Test-Path $EnvPath) { $EnvPath } elseif (Test-Path $EnvExamplePath) { $EnvExamplePath } else { "" }
    if ($envReadSource) {
        $previewEnv = Read-EnvMap -Path $envReadSource
        if ($previewEnv.ContainsKey("BACKEND_PORT") -and $previewEnv["BACKEND_PORT"]) {
            $corePort = $previewEnv["BACKEND_PORT"].Trim()
        }
    }
    if (Test-Path $EnvPath) {
        Write-DeployLog "  [dry-run] Existing $EnvPath found; would preserve existing values and fill only missing/placeholder secrets."
    } else {
        Write-DeployLog "  [dry-run] Would initialize $EnvPath from .env.example with random API_TOKENS, VOICE_STATION_TOKEN, and SEARXNG_SECRET."
    }
    if (Test-Path $HaEnvPath) {
        Write-DeployLog "  [dry-run] Existing $HaEnvPath found; would preserve existing secrets and HA_ACCESS_TOKEN."
    } else {
        Write-DeployLog "  [dry-run] Would initialize $HaEnvPath with matching AEGIS_OWNER_TOKEN and random bridge/HA secrets."
    }
} else {
    $cfgResult = Initialize-EnvConfig
    $ownerToken = $cfgResult.OwnerToken
    $ownerTokenGenerated = $cfgResult.OwnerTokenGenerated
    $corePort = $cfgResult.CorePort
}

# Step 4: Start Home Assistant first & one-time HA_ACCESS_TOKEN prompt
Write-DeployLog "[4/6] Bootstrapping Home Assistant & checking HA_ACCESS_TOKEN"
if ($SkipBridge) {
    Write-DeployLog "  Skipping Home Assistant bootstrap (-SkipBridge)."
} else {
    $curHaMap = Read-EnvMap -Path $HaEnvPath
    $curHaToken = if ($curHaMap.ContainsKey("HA_ACCESS_TOKEN")) { $curHaMap["HA_ACCESS_TOKEN"] } else { "" }

    if ($DryRun) {
        Write-DeployLog "  [dry-run] Would ensure Docker volume '$HaVolumeName' and container '$HaContainerName' are running on 127.0.0.1:8123."
        if (-not (Test-IsPlaceholder -Value $curHaToken)) {
            Write-DeployLog "  [dry-run] HA_ACCESS_TOKEN already configured in $HaEnvPath; would skip interactive prompt."
        } elseif ($NonInteractive) {
            Write-DeployLog "  [dry-run] -NonInteractive active; would skip HA_ACCESS_TOKEN prompt."
        } else {
            Write-DeployLog "  [dry-run] Would wait for http://127.0.0.1:8123 and pause once to prompt for HA_ACCESS_TOKEN if empty."
        }
    } else {
        $global:LASTEXITCODE = 0
        & $RunLocalPs1 -OnlyHomeAssistant -HaContainerName $HaContainerName -HaVolumeName $HaVolumeName
        if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) {
            Write-DeployWarn "Home Assistant bootstrap returned exit $LASTEXITCODE; continuing."
        }

        if (-not (Test-IsPlaceholder -Value $curHaToken)) {
            Write-DeployLog "  HA_ACCESS_TOKEN already configured in $HaEnvPath; skipping prompt."
        } elseif ($NonInteractive -or [Console]::IsInputRedirected) {
            Write-DeployWarn "HA_ACCESS_TOKEN is not set and running non-interactively; set it in $HaEnvPath and re-run deploy.cmd when ready."
        } else {
            Write-Host ""
            Write-DeployLog "  Open Home Assistant at http://127.0.0.1:8123, finish onboarding, then go to:"
            Write-DeployLog "  Profile -> Security -> Long-Lived Access Tokens -> Create Token."
            $secToken = Read-Host -AsSecureString "[aegis-deploy] Paste HA_ACCESS_TOKEN (or press Enter to skip for now)"
            $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secToken)
            try {
                $plainToken = ([System.Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)).Trim()
            } finally {
                [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
            }
            if ($plainToken) {
                Set-EnvKey -Path $HaEnvPath -Key "HA_ACCESS_TOKEN" -Value $plainToken
                Write-DeployLog "  Saved HA_ACCESS_TOKEN to $HaEnvPath."
            } else {
                Write-DeployWarn "Skipped HA_ACCESS_TOKEN for now; set it later in $HaEnvPath and re-run deploy.cmd."
            }
        }
    }
}

# Step 5: Provision offline Vietnamese speech models (Sherpa-ONNX, Silero VAD, Piper)
Write-DeployLog "[5/6] Provisioning offline Vietnamese voice models (Sherpa-ONNX, Silero VAD, Piper)"
if ($SkipVoiceModels) {
    Write-DeployLog "  Skipping voice model provisioning (-SkipVoiceModels)."
} else {
    $sherpaDest = Join-Path $RootDir "data\voice_models\sherpa"
    $piperDest = Join-Path $RootDir "data\voice_models\piper"
    $offlineVoiceDir = Find-OfflineVoiceModelsDir

    if ($DryRun) {
        if ($offlineVoiceDir) {
            Write-DeployLog "  [dry-run] Detected offline voice_models directory: $offlineVoiceDir"
            Write-DeployLog "  [dry-run] Would copy offline sherpa/ and piper/ models into $sherpaDest and $piperDest."
        } else {
            Write-DeployLog "  [dry-run] Would ensure $SherpaTarball, silero_vad.onnx, and $PiperVoice.onnx(.json) exist in $sherpaDest and $piperDest."
        }
    } else {
        New-Item -ItemType Directory -Path $sherpaDest -Force | Out-Null
        New-Item -ItemType Directory -Path $piperDest -Force | Out-Null

        if ($offlineVoiceDir) {
            Write-DeployLog "  Copying offline voice models from $offlineVoiceDir ..."
            $srcSherpa = Join-Path $offlineVoiceDir "sherpa"
            if ((Test-Path $srcSherpa) -and (Get-ChildItem -Path $srcSherpa -ErrorAction SilentlyContinue)) {
                Copy-Item -Path (Join-Path $srcSherpa "*") -Destination $sherpaDest -Recurse -Force
            }
            $srcPiper = Join-Path $offlineVoiceDir "piper"
            if ((Test-Path $srcPiper) -and (Get-ChildItem -Path $srcPiper -ErrorAction SilentlyContinue)) {
                Copy-Item -Path (Join-Path $srcPiper "*") -Destination $piperDest -Recurse -Force
            }
        }

        $needSherpa = -not (Test-Path (Join-Path $sherpaDest "$SherpaDirName\tokens.txt"))
        $needVad = -not (Test-Path (Join-Path $sherpaDest "silero_vad.onnx"))
        $needPiper = (-not (Test-Path (Join-Path $piperDest "$PiperVoice.onnx"))) -or (-not (Test-Path (Join-Path $piperDest "$PiperVoice.onnx.json")))

        if (-not ($needSherpa -or $needVad -or $needPiper)) {
            Write-DeployLog "  Voice models already present in data\voice_models\."
        } else {
            $stageDir = Join-Path ([System.IO.Path]::GetTempPath()) ("aegis-voice-" + [System.Guid]::NewGuid().ToString("N"))
            New-Item -ItemType Directory -Path $stageDir -Force | Out-Null
            try {
                if ($needSherpa) {
                    $tarPath = Join-Path $stageDir $SherpaTarball
                    Write-DeployLog "  Downloading $SherpaTarball ..."
                    Invoke-DownloadFile -Url $SherpaUrl -DestPath $tarPath
                    Write-DeployLog "  Extracting $SherpaTarball into $sherpaDest ..."
                    Expand-TarBz2 -ArchivePath $tarPath -DestDir $sherpaDest -PythonFallback $resolvedPython
                }
                if ($needVad) {
                    Write-DeployLog "  Downloading silero_vad.onnx ..."
                    Invoke-DownloadFile -Url $SileroVadUrl -DestPath (Join-Path $sherpaDest "silero_vad.onnx")
                }
                if ($needPiper) {
                    Write-DeployLog "  Downloading Piper Vietnamese voice ($PiperVoice) ..."
                    Invoke-DownloadFile -Url $PiperOnnxUrl -DestPath (Join-Path $piperDest "$PiperVoice.onnx")
                    Invoke-DownloadFile -Url $PiperJsonUrl -DestPath (Join-Path $piperDest "$PiperVoice.onnx.json")
                }
            } finally {
                Remove-Item -Path $stageDir -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

# Step 6: Delegate venv/wheel setup, Ollama, SearXNG, HA Bridge, Core, Voice Station & health checks to run_local.ps1
Write-DeployLog "[6/6] Running Home Node launcher & health checks (scripts\run_local.ps1 -Setup)"
$launchParams = @{
    Setup           = $true
    EnvFile         = $EnvPath
    HaEnvFile       = $HaEnvPath
    HaContainerName = $HaContainerName
    HaVolumeName    = $HaVolumeName
}
if ($DryRun)           { $launchParams["DryRun"]           = $true }
if ($SkipDevice)       { $launchParams["SkipDevice"]       = $true }
if ($SkipVoiceStation) { $launchParams["SkipVoiceStation"] = $true }
if ($SkipBridge)       { $launchParams["SkipBridge"]       = $true }
if ($SkipOllama)       { $launchParams["SkipOllama"]       = $true }
if ($SkipSearxng)      { $launchParams["SkipSearxng"]      = $true }
if ($BuildApk)         { $launchParams["BuildApk"]         = $true }
if ($PythonExe) {
    $launchParams["PythonExe"] = $PythonExe
} elseif ($resolvedPython) {
    $launchParams["BootstrapPython"] = $resolvedPython
}

$global:LASTEXITCODE = 0
& $RunLocalPs1 @launchParams
if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host ""
Write-DeployLog "=== Aegis Home Node Deployment Summary ==="
Write-DeployLog "  Owner Console URL : http://127.0.0.1:$corePort/ui/"
if (-not $SkipBridge) {
    Write-DeployLog "  Home Assistant    : http://127.0.0.1:8123"
}
Write-DeployLog "  Manage stack      : deploy.cmd upgrade | deploy.cmd stop | deploy.cmd stop-all"
if ($ownerTokenGenerated -and -not $DryRun) {
    Write-Host ""
    Write-DeployLog "  [ONE-TIME] Newly generated Owner access token (saved in .env & .env.ha.local):"
    Write-DeployLog "    $ownerToken"
}
}
