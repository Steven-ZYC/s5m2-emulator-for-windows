#!/usr/bin/env python3
"""Scriptable launcher for the s5m2 machine (Windows / macOS / Linux).

This is the portable port of ``run.sh``; ``run.cmd`` calls it so the same
commands work from a Windows CMD prompt.

  emulator\\run.cmd                               boot test (semihosting smoke test)
  emulator\\run.cmd --uart-test                   UART model test
  emulator\\run.cmd --full                        boot the real firmware end to end
  emulator\\run.cmd --camera                      boot V3.7 Linux and the three RTOS cores
  emulator\\run.cmd --camera-ui                   open the interactive camera from v37-rebuilt.raw
  emulator\\run.cmd --camera-ui --nand-raw FILE   open a modified NAND image
  emulator\\run.cmd --camera-ui --preview-rgb FILE  use a 960x640 RGB24 frame for preview
  emulator\\run.cmd --camera-ui --sd-image FILE   attach a writable raw card image to slot 1
  emulator\\run.cmd --camera-ui --sd-image2 FILE  attach a writable raw card image to slot 2
  emulator\\run.cmd --full --display sdl          same, with a window (Windows)
  emulator\\run.cmd --full --rtos-payload FILE --ram 512M
                                                  stage the V3.7 compress_pr component
  emulator\\run.cmd --full --rtos-lz4 FILE --ram 512M
                                                  stage a patched raw V3.7 LZ4 block
  emulator\\run.cmd --camera --nand-raw FILE      use an emulated NAND image
  emulator\\run.cmd --full --fb-test              paint a test pattern you can see
  emulator\\run.cmd --full --patch 4.19.124=4.19.999
                                                  inject a patch, watch the console
  emulator\\run.cmd --kernel K --dtb D            boot a real kernel
  emulator\\run.cmd --kernel K --dtb D --args "console=ttyUSI0 loglevel=8"

--full uses the artefacts this repo already contains:
  artifacts/ram/kernel_13.8mb.bin     the decompressed ARM64 Image
  artifacts/ram/rfs1.image             squashfs, 3.5 MB (mtdblock0)
  artifacts/ram/rfs2.image             squashfs, 19 MB  (mtdblock1)
  work/dtb/s5m2-1cpu.dtb               generated Linux-only DTB

The following board settings are required for the bundled kernel:
  * -m 256M together with mem=160M.  The DTB's memory node is 160 MiB but
    memblock allocates one page table just past 0x4_0D700000, so QEMU must
    physically provide more RAM than the kernel is told about.
  * -smp 4, because the RTOS runs on cores 1-3 (PSCI returns EINVAL for CPUs
    that do not exist, which is what "psci: failed to boot CPU1 (-22)" means).
  * a low RAM region covering 0x4_00000000..0x4_03700000, because the slram
    root filesystems live at 0x4_012A0000 / 0x4_016A0000, below the DTB's
    memory node.  The machine model provides it and loads the images.

Extra QEMU options can be passed with --qemu-args.

Display / control (--camera-ui):
  --scale-filter nearest|linear|best   texture filter for the scaled SDL window
  --qmp-port N                         local control port for emulator\\web-remote.cmd
  --affinity pcores|all|0xMASK         CPU cores the emulator may run on (default pcores)
  --priority above|high|normal         process priority (default above)
                                      (default 4444, 0 disables QMP)

Environment: QEMU, S5M2_LOG, S5M2_TIMEOUT, S5M2_SMP, S5M2_RTOS,
S5M2_RTOS_PAYLOAD, S5M2_RTOS_LZ4, S5M2_NAND_RAW, S5M2_DISPLAY,
S5M2_SDL_SCALE, S5M2_QMP_PORT, S5M2_AFFINITY, S5M2_PRIORITY.
"""
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE / "tools"))
import fdtlib  # noqa: E402
from hostutil import ascii_alias, with_toolchain_path  # noqa: E402

WINDOWS = os.name == "nt"
QEMU_EXE = "qemu-system-aarch64.exe" if WINDOWS else "qemu-system-aarch64"


def die(message):
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(1)


def note(message):
    print(message, file=sys.stderr, flush=True)


def qemu_path(path):
    """A path QEMU can open: ASCII (junction on Windows), forward slashes."""
    return str(ascii_alias(path)).replace("\\", "/")


def env_path(path):
    """A file path exported to the board model through the environment."""
    return str(ascii_alias(Path(path).resolve()))


def comma_escape(path):
    # A doubled comma escapes a literal comma in QEMU key/value options.
    return str(path).replace(",", ",,")


# Windows: the firmware spends its time in pure TCG code, so where the vCPU
# threads are scheduled matters a lot.  On hybrid CPUs (P + E cores) keep the
# emulator on the P cores; on homogeneous CPUs every logical CPU is kept.
PRIORITY_CLASSES = {"normal": 0x20, "above": 0x8000, "high": 0x80}


def pcore_affinity_mask():
    """Affinity mask of the logical CPUs that belong to the fastest core class."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    k32.GetSystemCpuSetInformation.argtypes = [
        ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG), ctypes.c_void_p, wintypes.ULONG]
    k32.GetSystemCpuSetInformation.restype = wintypes.BOOL
    needed = wintypes.ULONG(0)
    k32.GetSystemCpuSetInformation(None, 0, ctypes.byref(needed), None, 0)
    buf = ctypes.create_string_buffer(needed.value)
    if not k32.GetSystemCpuSetInformation(buf, needed, ctypes.byref(needed), None, 0):
        raise OSError("GetSystemCpuSetInformation failed")
    cores = {}  # (group, core index) -> [(cpu id, efficiency class)]
    off = 0
    while off + 8 <= needed.value:
        size, _kind = struct.unpack_from("<II", buf, off)
        if size == 0 or off + size > needed.value:
            break
        if _kind == 0:  # CpuSetInformation
            _id, group, cpu_no, _core, _llc, _numa, eff = struct.unpack_from("<IHBBBBB", buf, off + 8)
            # SetProcessAffinityMask indexes the group-0 logical processors.
            if group == 0:
                cores.setdefault(eff, []).append(cpu_no)
        off += size
    if not cores:
        raise OSError("no CPU sets reported")
    classes = sorted(cores)
    if len(classes) > 1:
        # Hybrid CPU: the performance cores carry the highest efficiency class
        # (Intel: "eff1" = P-cores, "eff0" = E-cores).
        chosen = [cores[classes[-1]]]
    else:
        chosen = list(cores.values())  # homogeneous CPU: keep everything
    mask = 0
    for cpus in chosen:
        for cpu_no in cpus:
            if cpu_no < 64:
                mask |= 1 << cpu_no
    return mask


def tune_child(child, o):
    """Pin the emulator to the chosen CPUs and raise its priority (Windows only)."""
    if not WINDOWS or (o["affinity"] == "all" and o["priority"] == "normal"):
        return
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    k32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    handle = wintypes.HANDLE(int(child._handle))
    if o["affinity"] != "all":
        try:
            mask = (int(o["affinity"], 16) if o["affinity"].startswith("0x")
                    else pcore_affinity_mask())
        except (OSError, AttributeError) as exc:
            note(f"affinity not applied ({exc}); leaving all CPUs")
        else:
            if k32.SetProcessAffinityMask(handle, ctypes.c_size_t(mask)):
                note(f"CPU affinity: 0x{mask:X} ({bin(mask).count('1')} logical CPUs)")
            else:
                note(f"SetProcessAffinityMask failed: error {ctypes.GetLastError()}")
    if o["priority"] != "normal":
        if k32.SetPriorityClass(handle, PRIORITY_CLASSES[o["priority"]]):
            note(f"process priority: {o['priority']}")
        else:
            note(f"SetPriorityClass failed: error {ctypes.GetLastError()}")


def parse_args(argv):
    opts = {
        "kernel": "", "dtb": "", "append": "", "ram": "160M", "smp": os.environ.get("S5M2_SMP", "4"),
        "rtos": os.environ.get("S5M2_RTOS", ""), "rtos_payload": os.environ.get("S5M2_RTOS_PAYLOAD", ""),
        "rtos_lz4": os.environ.get("S5M2_RTOS_LZ4", ""), "nand_raw": os.environ.get("S5M2_NAND_RAW", ""),
        "preview_rgb": "", "rootfs1": "", "rootfs2": "", "serial": "", "display": "",
        "fb_test": False, "patches": [], "byte_patches": [], "mode": "smoke",
        "timeout": os.environ.get("S5M2_TIMEOUT", "0"), "qemu_extra": [],
        "scale_filter": os.environ.get("S5M2_SDL_SCALE", "linear"),
        "qmp_port": os.environ.get("S5M2_QMP_PORT", "4444"),
        "affinity": os.environ.get("S5M2_AFFINITY", "pcores"),
        "priority": os.environ.get("S5M2_PRIORITY", "above"),
    }
    i = 0
    while i < len(argv):
        a = argv[i]

        def value(name):
            if i + 1 >= len(argv):
                die(f"{name} requires an argument")
            return argv[i + 1]

        if a in ("--kernel", "--dtb", "--args", "--ram", "--smp", "--rtos", "--rtos-payload",
                 "--rtos-lz4", "--nand-raw", "--preview-rgb", "--rootfs1", "--rootfs2",
                 "--serial", "--display", "--timeout", "--patch", "--byte-patch"):
            v = value(a)
            key = a[2:].replace("-", "_")
            if key in ("patch", "byte_patch"):
                opts[key + "es"].append(v)
            else:
                opts[key] = v
            if key == "kernel":
                opts["mode"] = "kernel"
            i += 2
        elif a in ("--sd-image", "--sd-image2"):
            sd_image = value(a)
            p = Path(sd_image)
            if not (p.is_file() and os.access(p, os.R_OK) and os.access(p, os.W_OK)):
                die(f"{a} requires a readable and writable local raw image file")
            slot = 1 if a == "--sd-image2" else 0
            opts["qemu_extra"].append("-drive")
            opts["qemu_extra"].append(
                f"if=sd,index={slot},file={comma_escape(qemu_path(p.resolve()))},format=raw")
            i += 2
        elif a == "--fb-test":
            opts["fb_test"] = True
            i += 1
        elif a == "--full":
            opts["mode"] = "full"
            i += 1
        elif a == "--camera":
            opts["mode"] = "camera"
            i += 1
        elif a == "--scale-filter":
            opts["scale_filter"] = value(a).lower()
            if opts["scale_filter"] not in ("nearest", "linear", "best"):
                die("--scale-filter expects nearest, linear or best")
            i += 2
        elif a == "--qmp-port":
            # Local control channel used by emulator/web-remote.cmd; 0 disables it.
            opts["qmp_port"] = str(int(value(a)))
            i += 2
        elif a == "--affinity":
            v = value(a).lower()
            if v not in ("pcores", "all") and not (v.startswith("0x") and int(v, 16) > 0):
                die("--affinity expects pcores, all or a 0x MASK")
            opts["affinity"] = v
            i += 2
        elif a == "--priority":
            v = value(a).lower()
            if v not in ("normal", "above", "high"):
                die("--priority expects normal, above or high")
            opts["priority"] = v
            i += 2
        elif a == "--camera-ui":
            opts["mode"] = "camera-ui"
            i += 1
        elif a == "--uart-test":
            opts["mode"] = "uart"
            i += 1
        elif a == "--smoke":
            opts["mode"] = "smoke"
            i += 1
        elif a == "--qemu-args":
            i += 1
            while i < len(argv) and not argv[i].startswith("--"):
                opts["qemu_extra"].append(argv[i])
                i += 1
        elif a in ("-h", "--help"):
            print(__doc__)
            sys.exit(0)
        else:
            die(f"unknown option: {a}")
    return opts


def ensure_runtime(component=None, nand=None):
    note("preparing runtime inputs (emulator/tools/prepare-runtime.py)")
    subprocess.run([sys.executable, str(HERE / "tools/prepare-runtime.py")], check=True)
    if component is not None and not component.is_file():
        die(f"expected {component} after prepare-runtime.py")
    if nand is not None and not nand.is_file():
        die(f"expected {nand} after prepare-runtime.py")


def write_temp_dtb(destination, build):
    """Write a DTB atomically like the shell script's mktemp/mv pair."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=destination.name + ".", dir=destination.parent)
    try:
        os.close(fd)
        Path(temp).unlink()
        build(Path(temp))
        os.replace(temp, destination)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def main():
    o = parse_args(sys.argv[1:])
    # The Windows build links against MSYS2's glib/pixman/... DLLs at runtime.
    env = with_toolchain_path(dict(os.environ))
    qemu = Path(os.environ.get("QEMU") or REPO / "work/qemu-s5m2/build" / QEMU_EXE)
    log = Path(os.environ.get("S5M2_LOG") or REPO / "work/qemu-s5m2/run.log")
    if not (qemu.is_file() and (os.access(qemu, os.X_OK) or WINDOWS)):
        die(f"{qemu} not built (run emulator\\build.cmd or emulator/build.sh)")

    mode = o["mode"]
    ram = o["ram"]
    kernel, dtb, append = o["kernel"], o["dtb"], o["append"]
    preview_rgb = o["preview_rgb"]
    camera_root_delay = ""
    nand_raw = o["nand_raw"]
    display_opt = o["display"] or os.environ.get("S5M2_DISPLAY", "")
    qemu_extra = list(o["qemu_extra"])

    if preview_rgb:
        if mode != "camera-ui" or not Path(preview_rgb).is_file():
            die("--preview-rgb requires --camera-ui and a local RGB24 image")
        env["S5M2_PREVIEW_RGB"] = env_path(preview_rgb)

    if mode == "camera-ui":
        # 4 GiB physical DRAM, including the separately mapped 55 MiB boot area.
        if ram == "160M":
            ram = "4041M"
        # Let the RTOS initialize ICC before Linux userspace sends its startup event.
        camera_root_delay = " rootdelay=30"
        mode = "camera"
        if not nand_raw:
            nand_raw = str(REPO / "work/nand/v37-rebuilt.raw")
            if not Path(nand_raw).is_file():
                ensure_runtime(nand=Path(nand_raw))
        if not Path(nand_raw).is_file():
            die(f"--camera-ui requires a NAND image at {nand_raw} "
                "(run emulator/tools/prepare-runtime.py for the stock image)")
        for key in ("S5M2_DISP", "S5M2_MICON", "S5M2_I2C", "S5M2_KEYS",
                    "S5M2_BIS_SPI", "S5M2_SENSOR_SYNC"):
            env[key] = "1"
        env["S5M2_GPU_VG"] = "gc355"
        # The macOS launcher opens a Cocoa window; on Windows an SDL window.
        if not display_opt:
            display_opt = "sdl" if WINDOWS else "none"

    if mode == "camera":
        mode = "full"
        # RTOS 世界的缓冲（图像/视频）落在 0x4_2Cxxxxxx–0x4_2DExxxxx，
        # 512 MB 窗口盖不住，写会静默丢失；默认给 1 GiB。
        if ram == "160M":
            ram = "1G"
        rtos_payload = o["rtos_payload"]
        rtos_lz4 = o["rtos_lz4"]
        if not rtos_payload and not rtos_lz4:
            rtos_payload = str(REPO / "work/dec/all/06_compress_pr.bin")
            if not Path(rtos_payload).is_file():
                ensure_runtime(component=Path(rtos_payload))
        if not display_opt:
            if sys.platform == "darwin":
                display_opt = "cocoa"
        if not dtb:
            dtb_path = REPO / "work/dtb/s5m2-camera.dtb"
            source = REPO / "artifacts/ram/s5m2-real.dtb"

            def build_camera_dtb(target):
                tree = fdtlib.DeviceTree.from_dtb(source)
                for name in ("/cpus/cpu@0", "/cpus/cpu@1", "/cpus/cpu@2"):
                    node = tree.node(name)
                    if node is None:
                        raise SystemExit(f"{name} missing from {source}")
                    node.delete()
                for name in ("/shared_commem", "/soc/snrtos0@6", "/soc/snrtos0@7"):
                    tree.node(name).set_prop("status", b"okay\0")
                tree.to_dtb(target)

            if not dtb_path.is_file():
                write_temp_dtb(dtb_path, build_camera_dtb)
            dtb = str(dtb_path)
        env["S5M2_BOOT_AFF3"] = "1"
        env["S5M2_EXTRA_MEM"] = "1"
        env.setdefault("S5M2_RTOS_DELAY_MS", "4000")
        for key in ("S5M2_RTOS_MPIDR", "S5M2_RTOS_HANDSHAKE", "S5M2_RTOS_NOPSTART",
                    "S5M2_RTOS_HIRAM", "S5M2_RTOS_L2FIX", "S5M2_IPCU_SPI_QUIET",
                    "S5M2_NAND_CMD"):
            env[key] = "1"
    else:
        rtos_payload = o["rtos_payload"]
        rtos_lz4 = o["rtos_lz4"]

    display_opt = display_opt or "none"
    if display_opt.startswith("sdl"):
        # Texture filter used when Windows DPI scaling stretches the 800x600 window.
        env["S5M2_SDL_SCALE"] = o["scale_filter"]

    def run(cmd):
        if o["timeout"] != "0":
            try:
                timeout = float(o["timeout"])
            except ValueError:
                die(f"invalid --timeout value: {o['timeout']}")
            child = subprocess.Popen(cmd, env=env)
            tune_child(child, o)
            try:
                child.wait(timeout=timeout)
                return child.returncode
            except subprocess.TimeoutExpired:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                return 0
        try:
            child = subprocess.Popen(cmd, env=env)
        except OSError as exc:
            die(f"cannot start {cmd[0]}: {exc}")
        tune_child(child, o)
        try:
            return child.wait()
        except KeyboardInterrupt:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            return 130

    if mode in ("smoke", "uart"):
        bin_path = ascii_alias(Path(tempfile.gettempdir())
                               / ("s5m2_smoke.bin" if mode == "smoke" else "s5m2_uart.bin"))
        script = HERE / ("tests/asm_boot_test.py" if mode == "smoke" else "tests/asm_uart_test.py")
        subprocess.run([sys.executable, str(script), str(bin_path)],
                       stdout=subprocess.DEVNULL, check=True)
        return run([str(qemu), "-M", "s5m2", "-m", ram, "-nographic", "-monitor", "none",
                    "-serial", "none",
                    "-device", f"loader,file={bin_path},addr=0x403880000,force-raw=on",
                    "-device", "loader,addr=0x403880000,cpu-num=0",
                    "-semihosting-config", "enable=on,target=native", *qemu_extra])

    # ---- full / kernel -------------------------------------------------
    if mode == "full":
        kernel = kernel or str(REPO / "artifacts/ram/kernel_13.8mb.bin")
        if not dtb:
            dtb_path = REPO / "work/dtb/s5m2-1cpu.dtb"
            if not dtb_path.is_file() and (REPO / "work/dtb/s5m2-256m.dtb").is_file():
                dtb_path = REPO / "work/dtb/s5m2-256m.dtb"
            if not dtb_path.is_file():
                def build_single_cpu_dtb(target):
                    subprocess.run([sys.executable, str(HERE / "tools/prepare_dtb.py"),
                                    "--single-cpu", str(REPO / "artifacts/ram/s5m2-real.dtb"),
                                    str(target)], check=True, stdout=subprocess.DEVNULL)
                    tree = fdtlib.DeviceTree.from_dtb(target)
                    tree.node("/memory@4,03700000").set_prop(
                        "reg", fdtlib.Node.from_cells([4, 0x3700000, 0, 0x10000000]))
                    tree.to_dtb(target)
                write_temp_dtb(dtb_path, build_single_cpu_dtb)
            dtb = str(dtb_path)
        rootfs1 = o["rootfs1"] or str(REPO / "artifacts/ram/rfs1.image")
        rootfs2 = o["rootfs2"] or str(REPO / "artifacts/ram/rfs2.image")
        ram = ram or "256M"
        if ram == "160M":
            ram = "256M"                      # see the header comment
        smp = o["smp"] or "4"                  # RTOS needs all four cores
        rtos = o["rtos"]
        if not rtos and (REPO / "artifacts/ram/rtos.bin").is_file():
            rtos = str(REPO / "artifacts/ram/rtos.bin")
        serial = o["serial"] or "stdio"
        if not append:
            append = "root=/dev/mtdblock0"
            append += " slram=slram0,0x4012A0000,+0x00400000,slram1,0x4016A0000,+0x02060000"
            append += " rootwait nr_cpu=1 nokaslr loglevel=7"
            append += f" console=ttyUSI0,115200n8 mem=160M{camera_root_delay}"
    else:
        rootfs1 = rootfs2 = ""
        smp = o["smp"]
        rtos = o["rtos"]
        serial = o["serial"] or "none"

    if not Path(kernel).is_file():
        die(f"kernel not found: {kernel}")

    if o["patches"] or o["byte_patches"]:
        patched = ascii_alias(Path(tempfile.gettempdir()) / "s5m2-kernel-patched.bin")
        args = []
        for x in o["patches"]:
            args += ["--string", x]
        for x in o["byte_patches"]:
            args += ["--patch", x]
        subprocess.run([sys.executable, str(REPO / "tools/patch_image.py"), kernel,
                        str(patched), *args], check=True)
        kernel = str(patched)
    boot = ["-kernel", qemu_path(kernel)]
    if dtb:
        boot += ["-dtb", qemu_path(dtb)]
    if append:
        boot += ["-append", append]
    if rootfs1 and Path(rootfs1).is_file():
        boot += ["-device", f"loader,file={qemu_path(rootfs1)},addr=0x4012a0000,force-raw=on"]
    if rootfs2 and Path(rootfs2).is_file():
        boot += ["-device", f"loader,file={qemu_path(rootfs2)},addr=0x4016a0000,force-raw=on"]

    serial_opts = ["-serial", serial]
    if serial == "stdio":
        log.parent.mkdir(parents=True, exist_ok=True)
        serial_opts = ["-chardev", f"stdio,id=s5m2-console,logfile={comma_escape(qemu_path(log))},logappend=on",
                       "-serial", "chardev:s5m2-console"]
        note(f"UART log: {log}")

    run_cmd = [str(qemu), "-M", "s5m2", "-m", ram, "-smp", smp, "-display", display_opt,
               *serial_opts, *boot, "-no-reboot", *qemu_extra]
    if o["qmp_port"] != "0" and not any(x == "-qmp" for x in qemu_extra):
        run_cmd += ["-qmp", f"tcp:127.0.0.1:{o['qmp_port']},server=on,wait=off"]
    if o["fb_test"]:
        env["S5M2_FB_TEST"] = "1"
        note("fb: test pattern 800x600x32 at 0x420000000")
    if rtos and Path(rtos).is_file():
        env["S5M2_RTOS"] = env_path(rtos)
        note(f"rtos: {rtos}")
    else:
        env.pop("S5M2_RTOS", None)
    if rtos_payload:
        if not env.get("S5M2_RTOS") or not Path(rtos_payload).is_file():
            die("--rtos-payload requires an RTOS image and a local V3.7 compress_pr component")
        env["S5M2_RTOS_PAYLOAD"] = env_path(rtos_payload)
    if rtos_lz4:
        if rtos_payload or not env.get("S5M2_RTOS") or not Path(rtos_lz4).is_file():
            die("--rtos-lz4 requires an RTOS image and a raw block file, "
                "and is exclusive with --rtos-payload")
        env["S5M2_RTOS_LZ4"] = env_path(rtos_lz4)
    if nand_raw:
        if not env.get("S5M2_RTOS") or not Path(nand_raw).is_file():
            die("--nand-raw requires an RTOS image and a local NAND image")
        env["S5M2_NAND_RAW"] = env_path(nand_raw)
        env["S5M2_NAND_CMD"] = "1"

    note("qemu: " + " ".join(run_cmd))
    return run(run_cmd)


if __name__ == "__main__":
    sys.exit(main())
