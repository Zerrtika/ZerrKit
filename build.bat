@echo off
setlocal
cd /d "%~dp0"

rem Build single-file Windows executables with PyInstaller:
rem   dist\Zerrkit.exe     - console TUI (or --server)
rem   dist\ZerrkitGUI.exe  - desktop GUI
rem Each gets a Desktop shortcut. PyInstaller is build-only, not a runtime dep.

set "PY="
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY set "PY=python"

"%PY%" -c "import PyInstaller" >nul 2>&1
if errorlevel 1 (
    echo Installing PyInstaller into the build interpreter...
    "%PY%" -m pip install --upgrade "pyinstaller>=6,<7"
    if errorlevel 1 goto :fail
)

if exist "%~dp0build" rmdir /s /q "%~dp0build"
if exist "%~dp0dist\Zerrkit.exe" del /q "%~dp0dist\Zerrkit.exe"
if exist "%~dp0dist\ZerrkitGUI.exe" del /q "%~dp0dist\ZerrkitGUI.exe"

echo Building Zerrkit.exe (console TUI)...
set "EXTRA_FLAGS="
call :build Zerrkit launcher.py
if errorlevel 1 goto :fail

echo Building ZerrkitGUI.exe (desktop GUI, no console window)...
set "EXTRA_FLAGS=--noconsole"
call :build ZerrkitGUI gui_launcher.py
if errorlevel 1 goto :fail

rem Windows launcher shortcuts (pin either one to the taskbar if you like).
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$s = New-Object -ComObject WScript.Shell; $p = $s.CreateShortcut([IO.Path]::Combine($s.SpecialFolders('Desktop'), 'Zerrkit.lnk')); $p.TargetPath = '%~dp0dist\Zerrkit.exe'; $p.WorkingDirectory = '%~dp0dist'; $p.Description = 'ZerrKit - Power User Toolkit (console TUI)'; $p.Save()"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$s = New-Object -ComObject WScript.Shell; $p = $s.CreateShortcut([IO.Path]::Combine($s.SpecialFolders('Desktop'), 'Zerrkit GUI.lnk')); $p.TargetPath = '%~dp0dist\ZerrkitGUI.exe'; $p.WorkingDirectory = '%~dp0dist'; $p.Description = 'ZerrKit - Power User Toolkit (desktop GUI)'; $p.Save()"

echo.
echo Built: dist\Zerrkit.exe and dist\ZerrkitGUI.exe
echo Desktop shortcuts: Zerrkit.lnk and Zerrkit GUI.lnk
echo Keep the zerrkit_plugins folder beside the exe (or set ZBCP_PLUGINS_ROOT).
echo Runtime state lives next to the exe; override with ZBCP_DATA_DIR.
endlocal & exit /b 0

:build
"%PY%" -m PyInstaller --noconfirm --onefile --clean --name %1 ^
    --distpath "%~dp0dist" --workpath "%~dp0build" --specpath "%~dp0." %EXTRA_FLAGS% ^
    --paths "control_panel" ^
    --add-data "control_panel\templates;control_panel\templates" ^
    --add-data "control_panel\static;control_panel\static" ^
    --add-data "version.json;." ^
    --hidden-import sanic ^
    --hidden-import loguru ^
    --hidden-import redis ^
    --hidden-import psycopg ^
    --hidden-import psycopg.rows ^
    --hidden-import pymysql ^
    --collect-all psycopg_binary ^
    --collect-data tracerite ^
    %2
exit /b %ERRORLEVEL%

:fail
echo.
echo Build failed.
endlocal & exit /b 1
