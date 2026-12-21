@echo off
setlocal EnableExtensions
set "DEPLOY_SCRIPT=%~dp0scripts\deploy_windows.ps1"
set "RUN_LOCAL_SCRIPT=%~dp0scripts\run_local.ps1"
set "TARGET=%DEPLOY_SCRIPT%"
set "CMD=%~1"
set "ARGS="
set "HAS_DRYRUN="
set "HAS_SKIPDEVICE="

if /I "%CMD%"=="upgrade" (
    set "ARGS=-Upgrade"
    shift
    goto :collect
)
if /I "%CMD%"=="dry-run" (
    set "ARGS=-DryRun -SkipDevice"
    set "HAS_DRYRUN=1"
    set "HAS_SKIPDEVICE=1"
    shift
    goto :collect
)
if /I "%CMD%"=="stop" (
    set "TARGET=%RUN_LOCAL_SCRIPT%"
    set "ARGS=-Stop"
    shift
    goto :collect
)
if /I "%CMD%"=="stop-all" (
    set "TARGET=%RUN_LOCAL_SCRIPT%"
    set "ARGS=-Stop -StopDocker"
    shift
    goto :collect
)
if /I "%CMD%"=="help" goto :help
if /I "%CMD%"=="-h" goto :help
if /I "%CMD%"=="--help" goto :help
if /I "%CMD%"=="/?" goto :help

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%DEPLOY_SCRIPT%" %*
exit /b %ERRORLEVEL%

:help
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%DEPLOY_SCRIPT%" -Help
exit /b %ERRORLEVEL%

:collect
if "%~1"=="" goto :run
if defined HAS_DRYRUN if /I "%~1"=="-DryRun" (
    shift
    goto :collect
)
if defined HAS_SKIPDEVICE if /I "%~1"=="-SkipDevice" (
    shift
    goto :collect
)
set "ARGS=%ARGS% %1"
shift
goto :collect

:run
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%TARGET%" %ARGS%
exit /b %ERRORLEVEL%
