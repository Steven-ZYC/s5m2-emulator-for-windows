@echo off
setlocal EnableExtensions
rem One-time setup: install the MSYS2 packages needed to build QEMU with the
rem s5m2 machine. Run this from a CMD prompt on Windows.
rem
rem   1. Install MSYS2 from https://www.msys2.org/ (default location C:\msys64).
rem   2. Install Python 3.9+ from https://www.python.org/downloads/windows/
rem      and tick "Add python.exe to PATH".
rem   3. Run:  emulator\setup.cmd
rem   4. Run:  emulator\build.cmd
rem
rem Environment: MSYS2_ROOT (default C:\msys64), MSYS2_ENV (ucrt64|mingw64, default ucrt64)

if not defined MSYS2_ROOT if exist "C:\msys64\usr\bin\pacman.exe" set "MSYS2_ROOT=C:\msys64"
if not defined MSYS2_ROOT (
    echo ERROR: MSYS2 not found. Install it from https://www.msys2.org/ or set MSYS2_ROOT.
    exit /b 1
)
if not exist "%MSYS2_ROOT%\usr\bin\pacman.exe" (
    echo ERROR: %MSYS2_ROOT%\usr\bin\pacman.exe is missing; MSYS2_ROOT points to the wrong place.
    exit /b 1
)
if not defined MSYS2_ENV set "MSYS2_ENV=ucrt64"
set "PKG=mingw-w64-ucrt-x86_64"
set "MSYSTEM=UCRT64"
if /i "%MSYS2_ENV%"=="mingw64" (
    set "PKG=mingw-w64-x86_64"
    set "MSYSTEM=MINGW64"
)

set "PACKAGES=%PKG%-toolchain %PKG%-glib2 %PKG%-pixman %PKG%-dtc %PKG%-libjpeg-turbo %PKG%-ninja %PKG%-meson %PKG%-pkgconf %PKG%-python %PKG%-python-pip %PKG%-sdl2-compat %PKG%-lz4"

echo == installing MSYS2 packages for %MSYS2_ENV% ==
echo %PACKAGES%
"%MSYS2_ROOT%\usr\bin\bash.exe" -lc "pacman -S --needed --noconfirm %PACKAGES%"
if errorlevel 1 (
    echo.
    echo ERROR: pacman failed. Open the "%MSYS2_ENV%" shell from the Start menu, run
    echo     pacman -Syu
    echo once, then run emulator\setup.cmd again.
    exit /b 1
)
echo.
echo Done. Next: emulator\build.cmd
exit /b 0
