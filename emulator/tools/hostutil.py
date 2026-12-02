#!/usr/bin/env python3
"""Host differences shared by the emulator tools and tests (Windows / macOS / Linux).

* File locks: fcntl on POSIX, msvcrt on Windows.
* QMP/QTest sockets: ``unix:PATH`` on POSIX, loopback TCP on Windows, where
  neither QEMU nor CPython has AF_UNIX.
* Launcher: ``emulator/run.cmd`` on Windows, ``emulator/run.sh`` elsewhere.
* Stopping a launcher: on Windows the process tree is ended with taskkill so
  the QEMU child does not outlive the cmd/python wrappers.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

WINDOWS = os.name == "nt"
REPO = Path(__file__).resolve().parents[2]

if WINDOWS:
    import msvcrt
else:
    import fcntl


def lock_exclusive(stream):
    """Hold an exclusive lock on an open file until it is closed."""
    if WINDOWS:
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
    else:
        fcntl.flock(stream, fcntl.LOCK_EX)


def publish(temp_name, target):
    """Atomically make *temp_name* visible as *target* without overwriting it.

    A hard link is used when the volume supports it (NTFS and every POSIX
    filesystem); exFAT/FAT fall back to a rename. *temp_name* must be closed.
    """
    try:
        os.link(temp_name, target)
    except FileExistsError:
        pass
    except OSError:
        if not Path(target).exists():
            os.replace(temp_name, target)


def launcher():
    """Path of the scriptable launcher (run.cmd on Windows, run.sh elsewhere)."""
    return REPO / "emulator" / ("run.cmd" if WINDOWS else "run.sh")


def temp_parent():
    """The host temporary directory (``/tmp`` on POSIX, ``%TEMP%`` on Windows)."""
    return Path(tempfile.gettempdir())


def is_ascii(text):
    return all(ord(ch) < 128 for ch in str(text))


def ascii_temp_dir():
    """A temporary directory MinGW's assembler/linker can use.

    GCC writes its intermediate files to %TEMP% through the ANSI code page,
    so a user name such as ``C:\\Users\\张三`` breaks every compile. Fall back to
    ``%SystemRoot%\\Temp``, which is ASCII on every Windows installation.
    """
    default = temp_parent()
    if not WINDOWS or is_ascii(default):
        return default
    fallback = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Temp"
    fallback.mkdir(exist_ok=True)
    return fallback


def work_root():
    """ASCII scratch root shared with build.cmd (``C:\\s5m2-work`` by default)."""
    root = os.environ.get("S5M2_WORK_ROOT")
    if not root:
        root = os.environ.get("SystemDrive", "C:") + "\\s5m2-work"
    return Path(root)


def ascii_dir(directory):
    """``directory`` itself, or an NTFS junction to it at an ASCII location.

    QEMU's ``-drive``/``-device loader,file=`` and the board model's env-file
    hooks open files through the C library, which cannot open paths that hold
    characters outside the active code page (a Chinese folder or user name).
    A junction needs no administrator rights and keeps writes going to the
    real file, so nothing is copied.
    """
    directory = Path(directory).resolve()
    if not WINDOWS or is_ascii(str(directory)):
        return directory
    import hashlib
    links = work_root() / "links"
    links.mkdir(parents=True, exist_ok=True)
    link = links / hashlib.sha1(str(directory).encode("utf-8")).hexdigest()[:16]
    try:
        if link.exists():
            if Path(os.path.realpath(link)) == directory:
                return link
            os.rmdir(link)                      # stale junction (directory moved)
    except OSError:
        pass
    try:
        import _winapi
        _winapi.CreateJunction(str(directory), str(link))
    except (ImportError, AttributeError, OSError):
        subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(directory)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return link


def ascii_alias(path):
    """ASCII path referring to the same file (see :func:`ascii_dir`)."""
    path = Path(path)
    if not WINDOWS or is_ascii(str(path)):
        return path
    return ascii_dir(path.parent) / path.name


def msys2_bin(env_name=None):
    """``<MSYS2>\\<ucrt64|mingw64>\\bin`` when MSYS2 is installed, else None."""
    if not WINDOWS:
        return None
    root = os.environ.get("MSYS2_ROOT") or r"C:\msys64"
    for env in [env_name] if env_name else (os.environ.get("MSYS2_ENV"), "ucrt64", "mingw64"):
        if env and (Path(root) / env / "bin" / "gcc.exe").is_file():
            return Path(root) / env / "bin"
    return None


def with_toolchain_path(env):
    """Prepend MSYS2's runtime DLL directory so the built QEMU finds glib, pixman..."""
    bin_dir = msys2_bin()
    if bin_dir is None:
        return env
    env = dict(env)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    return env


def compiler_environment(compiler):
    """PATH/TMP for running *compiler* (MinGW needs its bin dir on PATH)."""
    env = dict(os.environ)
    env["PATH"] = str(Path(compiler).parent) + os.pathsep + env.get("PATH", "")
    temp = ascii_temp_dir()
    env["TEMP"] = env["TMP"] = str(temp)
    return env


def free_port():
    with socket.socket(socket.AF_INET) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Endpoint:
    """A QEMU chardev socket: a Unix path on POSIX, a loopback TCP port on Windows."""

    def __init__(self, path, prefix="s5m2"):
        self.path = Path(path)
        self.port = free_port() if WINDOWS else None

    @property
    def qemu_arg(self):
        if WINDOWS:
            return f"tcp:127.0.0.1:{self.port},server=on,wait=off"
        return f"unix:{self.path},server=on,wait=off"

    def connect(self, timeout):
        sock = socket.socket(socket.AF_INET if WINDOWS else socket.AF_UNIX)
        sock.settimeout(timeout)
        try:
            sock.connect(("127.0.0.1", self.port) if WINDOWS else str(self.path))
        except OSError:
            sock.close()
            raise
        return sock

    def connect_until(self, process, deadline, retry=0.2):
        """Connect, retrying while QEMU starts. Raises when *process* exits first."""
        while True:
            if process is not None and process.poll() is not None:
                raise RuntimeError(f"QEMU exited with status {process.returncode}")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"{self.path.name} never became reachable")
            try:
                return self.connect(min(10, max(0.1, remaining)))
            except (ConnectionRefusedError, FileNotFoundError, TimeoutError, OSError):
                if process is not None and process.poll() is not None:
                    raise RuntimeError(f"QEMU exited with status {process.returncode}") from None
                time.sleep(retry)

    def __str__(self):
        return f"127.0.0.1:{self.port}" if WINDOWS else str(self.path)


def stop_tree(process, grace=8):
    """Terminate *process* and everything it started (cmd -> python -> qemu)."""
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            process.kill()
    else:
        process.terminate()
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            process.kill()
    process.wait()


def popen(cmd, **kwargs):
    """subprocess.Popen with the Windows console-group flag instead of setsid."""
    kwargs.pop("start_new_session", None)
    if WINDOWS:
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen(cmd, **kwargs)


def python():
    return sys.executable
