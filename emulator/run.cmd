@echo off
rem Windows CMD launcher for the s5m2 QEMU machine (port of emulator/run.sh).
rem
rem   emulator\run.cmd                        boot test (semihosting smoke test)
rem   emulator\run.cmd --uart-test            UART model test
rem   emulator\run.cmd --full                 boot the real firmware end to end
rem   emulator\run.cmd --camera-ui            open the interactive camera window
rem   emulator\run.cmd --help                 list every option
rem
rem All options are identical to run.sh; see run.py for the full list.
setlocal EnableExtensions
set "SCRIPT_DIR=%~dp0"

where py >nul 2>nul
if not errorlevel 1 (
    py -3 "%SCRIPT_DIR%run.py" %*
    exit /b %errorlevel%
)

where python >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python 3.9 or newer is required: https://www.python.org/downloads/windows/
    exit /b 1
)

python "%SCRIPT_DIR%run.py" %*
exit /b %errorlevel%
