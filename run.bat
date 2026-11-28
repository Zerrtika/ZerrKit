@echo off
setlocal
cd /d "%~dp0"

rem Console TUI. Logs are written to logs\ by default; pass --verbose to mirror
rem them to the console (ZBCP_VERBOSE=1 is set for both this launcher and Python).
rem Usage: run.bat [--verbose] [port]   (default port: 8765)

set "PY="
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY set "PY=python"

rem Sanic and loguru must be available to this interpreter (pip install -r requirements.txt).

set "ZBCP_VERBOSE=0"
for %%A in (%*) do (
    if /I "%%~A"=="--verbose" set "ZBCP_VERBOSE=1"
    if /I "%%~A"=="-v" set "ZBCP_VERBOSE=1"
)

"%PY%" -u "%~dp0control_panel\tui.py" %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
    echo.
    echo TUI exited with code %RC%.
    pause
)
endlocal & exit /b %RC%
