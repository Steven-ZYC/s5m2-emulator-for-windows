@echo off
rem Browser remote control for the camera emulator (port of nothing - Windows only).
rem
rem   emulator\web-remote.cmd                start emulator if needed, open the control page
rem   emulator\web-remote.cmd --lan          also reachable from a phone on the same Wi-Fi
rem   emulator\web-remote.cmd --no-launch    only serve the page (emulator already running)
rem   emulator\web-remote.cmd --no-browser    do not open the browser automatically
rem
rem Options are passed straight to web-remote.py; see there for --qmp-port / --http-port.
setlocal EnableExtensions
set "SCRIPT_DIR=%~dp0"

where py >nul 2>nul
if not errorlevel 1 (
    py -3 "%SCRIPT_DIR%web-remote.py" %*
    exit /b %errorlevel%
)

where python >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python 3.9 or newer is required: https://www.python.org/downloads/windows/
    exit /b 1
)

python "%SCRIPT_DIR%web-remote.py" %*
exit /b %errorlevel%
