@echo off
setlocal EnableExtensions
set "SCRIPT=%~dp0run_local.ps1"
set "CMD=%~1"
set "ARGS="

if /I "%CMD%"=="stop" (
    set "ARGS=-Stop"
    shift
    goto :collect
)
if /I "%CMD%"=="stop-all" (
    set "ARGS=-Stop -StopDocker"
    shift
    goto :collect
)
if /I "%CMD%"=="setup" (
    set "ARGS=-Setup"
    shift
    goto :collect
)
if /I "%CMD%"=="dry-run" (
    set "ARGS=-DryRun -SkipDevice"
    shift
    goto :collect
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" %*
exit /b %ERRORLEVEL%

:collect
if "%~1"=="" goto :run
set "ARGS=%ARGS% %1"
shift
goto :collect

:run
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" %ARGS%
exit /b %ERRORLEVEL%
