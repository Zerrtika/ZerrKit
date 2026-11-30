@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

rem Desktop GUI. Logs are written to logs\ by default (no console to mirror to).
rem Usage: run_gui.bat [--verbose] [port]   (default port: 8765)

set "PY="
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY set "PY=python.exe"

rem Resolve the interpreter to a full path first: pythonw.exe must come from the
rem same Python install, otherwise a different version without Sanic would exit
rem immediately and leave no GUI at all.
set "PYFULL="
for /f "delims=" %%P in ('where "%PY%" 2^>nul') do if not defined PYFULL set "PYFULL=%%P"
if defined PYFULL set "PY=%PYFULL%"

rem Prefer pythonw.exe: it is a windowless interpreter, so no empty console /
rem PowerShell window appears next to the GUI.
set "PYW="
if exist "%~dp0.venv\Scripts\pythonw.exe" (
    set "PYW=%~dp0.venv\Scripts\pythonw.exe"
) else (
    set "PYW=!PY:python.exe=pythonw.exe!"
)
if not exist "!PYW!" set "PYW="
if not defined PYW (
    for /f "delims=" %%P in ('where pythonw.exe 2^>nul') do set "PYW=%%P"
)

rem There is no console to mirror logs to, so drop --verbose/-v for the
rem windowless run (logs are still written to logs\ by loguru).
set "VERBOSE=0"
set "GUI_ARGS="
for %%A in (%*) do (
    if /I "%%~A"=="--verbose" set "VERBOSE=1"
    if /I "%%~A"=="-v" set "VERBOSE=1"
    if /I not "%%~A"=="--verbose" if /I not "%%~A"=="-v" set "GUI_ARGS=!GUI_ARGS! %%A"
)

if defined PYW if exist "!PYW!" (
    set "ZBCP_VERBOSE=0"
    start "" "!PYW!" -u "%~dp0control_panel\gui.py"!GUI_ARGS!
    endlocal & exit /b 0
)

rem Fallback: no pythonw found, so a console window is unavoidable. This path
rem also reports errors and keeps the window open on a non-zero exit.
set "ZBCP_VERBOSE=%VERBOSE%"
"%PY%" -u "%~dp0control_panel\gui.py" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo GUI exited with code %RC%.
    pause
)
endlocal & exit /b %RC%
