@echo off
setlocal EnableExtensions
rem Build qemu-system-aarch64 with the s5m2 machine on Windows, from a CMD prompt.
rem This is the port of emulator/build.sh (no WSL, no Linux shell scripts).
rem
rem   emulator\build.cmd                incremental build
rem   emulator\build.cmd --configure   re-run QEMU's configure first
rem
rem Requirements: MSYS2 (default C:\msys64) with the UCRT64 toolchain and
rem Python 3.9+. Run emulator\setup.cmd once to install the MSYS2 packages.
rem
rem Environment variables:
rem   MSYS2_ROOT              MSYS2 install directory       (default C:\msys64)
rem   MSYS2_ENV               ucrt64 or mingw64             (default ucrt64)
rem   BUILD_DIR               build directory               (default work\qemu-s5m2\build)
rem   QEMU_SOURCE             an existing QEMU 9.2.4 source tree
rem   S5M2_WORK_ROOT          ASCII directory for source+build when the repository
rem                           path contains non-ASCII characters (default C:\s5m2-work)
rem   S5M2_BUILD_JOBS         parallel compile jobs         (default: logical CPUs)
rem   S5M2_SDL                1 = windowed SDL display      (default 1)
rem   S5M2_PLUGINS            1 = TCG plugin support         (default off)
rem   S5M2_CONFIGURE_EXTRA    extra options appended to QEMU's configure

set "HERE=%~dp0"
for %%I in ("%HERE%..") do set "REPO=%%~fI"

rem ---- Python for the helper scripts --------------------------------------
set "PYCMD=python"
where py >nul 2>nul && set "PYCMD=py -3"
%PYCMD% -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul || (
    echo ERROR: Python 3.9 or newer is required: https://www.python.org/downloads/windows/
    exit /b 1
)

rem ---- MinGW only understands ASCII paths ------------------------------------
rem The assembler and linker refuse directories with characters outside the
rem active code page (for example a Chinese folder name or user name). When the
rem repository lives in such a path, the QEMU source and build output are put in
rem an ASCII work root instead of work\, and the finished executable is copied
rem back so emulator\run.cmd finds it in the usual place.
set "S5M2_REPO=%REPO%"
%PYCMD% -c "import os, sys; sys.exit(0 if os.environ['S5M2_REPO'].isascii() else 1)" >nul 2>nul
if errorlevel 1 (
    if not defined S5M2_WORK_ROOT set "S5M2_WORK_ROOT=%SystemDrive%\s5m2-work"
    echo NOTE: the repository path contains non-ASCII characters, which MinGW cannot build in.
    call :note_work_root
)
set "WORK=%REPO%\work"
if defined S5M2_WORK_ROOT set "WORK=%S5M2_WORK_ROOT%"
set "S5M2_TEMP=%TEMP% %TMP%"
%PYCMD% -c "import os, sys; sys.exit(0 if os.environ['S5M2_TEMP'].isascii() else 1)" >nul 2>nul
if errorlevel 1 (
    set "TEMP=%SystemRoot%\Temp"
    set "TMP=%SystemRoot%\Temp"
    echo NOTE: %%TEMP%% contains non-ASCII characters; using %%SystemRoot%%\Temp for this build.
)
goto :defaults

:note_work_root
echo       QEMU source and build output go to %S5M2_WORK_ROOT%
exit /b 0

:defaults

rem ---- defaults -------------------------------------------------------------
if not defined BUILD_DIR set "BUILD_DIR=%WORK%\qemu-s5m2\build"
if not defined S5M2_BUILD_JOBS set "S5M2_BUILD_JOBS=%NUMBER_OF_PROCESSORS%"
if not defined MSYS2_ROOT if exist "C:\msys64\usr\bin\bash.exe" set "MSYS2_ROOT=C:\msys64"
if not defined MSYS2_ENV set "MSYS2_ENV=ucrt64"
if not defined S5M2_SDL set "S5M2_SDL=1"
set "MSYSTEM=UCRT64"
if /i "%MSYS2_ENV%"=="mingw64" set "MSYSTEM=MINGW64"

rem ---- MSYS2 toolchain -----------------------------------------------------
if not defined MSYS2_ROOT (
    echo ERROR: MSYS2 not found. Install it from https://www.msys2.org/ or set MSYS2_ROOT.
    exit /b 1
)
if not exist "%MSYS2_ROOT%\usr\bin\bash.exe" (
    echo ERROR: %MSYS2_ROOT%\usr\bin\bash.exe is missing; MSYS2_ROOT points to the wrong place.
    exit /b 1
)
if not exist "%MSYS2_ROOT%\%MSYS2_ENV%\bin\gcc.exe" (
    echo ERROR: %MSYS2_ENV% toolchain missing. Run emulator\setup.cmd first.
    exit /b 1
)

rem ---- drop other MinGW distributions from PATH ------------------------------
rem A WinLibs / winget gcc or ccache further down PATH confuses QEMU's configure:
rem it picks up a broken ccache whose output cannot be decoded (and whose
rem install path often contains non-ASCII characters). Only MSYS2 is used here.
set "S5M2_PATH="
for %%P in ("%PATH:;=" "%") do (
    echo %%~P | findstr /i /c:"winlibs" /c:"brechtsanders" /c:"w64devkit" /c:"tdm-gcc" >nul || call set "S5M2_PATH=%%S5M2_PATH%%;%%~P"
)
set "PATH=%MSYS2_ROOT%\%MSYS2_ENV%\bin;%MSYS2_ROOT%\usr\bin%S5M2_PATH%"

rem ---- QEMU source --------------------------------------------------------
if not defined QEMU_SOURCE set "QEMU_SOURCE=%WORK%\qemu-s5m2\qemu-9.2.4"
if not exist "%QEMU_SOURCE%\configure" (
    echo == preparing bundled QEMU source ==
    %PYCMD% "%REPO%\vendor\unpack-qemu.py" "%QEMU_SOURCE%" || exit /b 1
)
for %%F in (configure subprojects\keycodemapdb\README subprojects\berkeley-softfloat-3\meson.build subprojects\berkeley-testfloat-3\meson.build) do (
    if not exist "%QEMU_SOURCE%\%%F" (
        echo ERROR: missing %QEMU_SOURCE%\%%F; see vendor\README.md.
        exit /b 1
    )
)

echo == installing board model into QEMU source ==
%PYCMD% "%HERE%tools\patch-qemu-source.py" "%QEMU_SOURCE%" || exit /b 1
for %%M in (s5m2.c s5m2-jpeg.c s5m2-jpeg.h) do (
    fc /b "%HERE%qemu\%%M" "%QEMU_SOURCE%\hw\arm\%%M" >nul 2>nul || copy /y "%HERE%qemu\%%M" "%QEMU_SOURCE%\hw\arm\" >nul || exit /b 1
)
%PYCMD% "%HERE%tools\patch-meson.py" "%QEMU_SOURCE%\hw\arm\meson.build" || exit /b 1

if not exist "%BUILD_DIR%" mkdir "%BUILD_DIR%"
cd /d "%BUILD_DIR%"

rem ---- configure -----------------------------------------------------------
rem ccache is deliberately not used: Meson silently wraps the compiler with any
rem ccache.exe it finds on PATH (there is no option to turn that off), and the
rem WinLibs one breaks here. The PATH cleanup above keeps it out of reach.
set "CONFIGURE_OPTS=--target-list=aarch64-softmmu --without-default-features --enable-tcg --enable-system --enable-fdt=system --disable-user --disable-werror --disable-download --disable-docs --disable-tools --disable-guest-agent --enable-pixman --enable-vnc"
if "%S5M2_SDL%"=="1" set "CONFIGURE_OPTS=%CONFIGURE_OPTS% --enable-sdl"
if "%S5M2_PLUGINS%"=="1" set "CONFIGURE_OPTS=%CONFIGURE_OPTS% --enable-plugins"
if defined S5M2_CONFIGURE_EXTRA set "CONFIGURE_OPTS=%CONFIGURE_OPTS% %S5M2_CONFIGURE_EXTRA%"
set "S5M2_QEMU_SOURCE=%QEMU_SOURCE%"
set "S5M2_CONFIGURE_OPTS=%CONFIGURE_OPTS%"
set "CHERE_INVOKING=1"
rem keep tool output in English: localized (GBK) messages from gdb & friends
rem cannot be decoded by Meson's Python
set "LC_ALL=C"
set "LANG=C"

if not exist build.ninja goto configure
if /i "%~1"=="--configure" goto configure
rem a build directory configured before ccache was disabled must be redone
findstr /m /i /c:"ccache" build.ninja >nul 2>nul && goto configure
goto build

:configure
rem QEMU's configure is itself a shell script, so only this one step runs
rem through MSYS2's bash. Everything else stays in CMD.
echo == configuring QEMU ==
"%MSYS2_ROOT%\usr\bin\bash.exe" -lc "cd \"$PWD\" && \"$(cygpath -u \"$S5M2_QEMU_SOURCE\")\"/configure $S5M2_CONFIGURE_OPTS"
if errorlevel 1 (
    echo ERROR: QEMU configure failed. See the messages above.
    exit /b 1
)

:build
echo == building qemu-system-aarch64 with %S5M2_BUILD_JOBS% jobs ==
ninja -j %S5M2_BUILD_JOBS% qemu-system-aarch64.exe || exit /b 1
qemu-system-aarch64.exe --version || exit /b 1
echo == machine list ==
qemu-system-aarch64.exe -machine help | findstr /i s5m2 || (
    echo ERROR: s5m2 machine not registered
    exit /b 1
)

if /i not "%BUILD_DIR%"=="%REPO%\work\qemu-s5m2\build" (
    if not exist "%REPO%\work\qemu-s5m2\build" mkdir "%REPO%\work\qemu-s5m2\build"
    copy /y "%BUILD_DIR%\qemu-system-aarch64.exe" "%REPO%\work\qemu-s5m2\build\" >nul || exit /b 1
)

echo.
echo Build finished: %BUILD_DIR%\qemu-system-aarch64.exe
echo Run:  emulator\run.cmd --smoke      emulator\run.cmd --camera-ui
exit /b 0
