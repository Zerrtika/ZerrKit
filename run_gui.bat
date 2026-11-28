@echo off
setlocal
cd /d "%~dp0"

rem Desktop GUI. Logs are written to logs\ by default; pass --verbose to mirror
rem them to the console (ZBCP_VERBOSE=1).
rem Usage: run_gui.bat [--verbose] [port]   (default port: 8765)

set "PY="
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY set "PY=python"

set "ZBCP_VERBOSE=0"
for %%A in (%*) do (
    if /I "%%~A"=="--verbose" set "ZBCP_VERBOSE=1"
    if /I "%%~A"=="-v" set "ZBCP_VERBOSE=1"
)

"%PY%" -u "%~dp0control_panel\gui.py" %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
    echo.
    echo GUI exited with code %RC%.
    pause
)
endlocal & exit /b %RC%
