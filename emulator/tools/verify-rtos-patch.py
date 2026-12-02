#!/usr/bin/env python3
"""Patch a string in the V3.7 RTOS image and prove the patch reaches the guest.

The script runs the whole loop by itself:

  1. unpack the original compress_pr block,
  2. replace a same-length ASCII string in the 36 MB image,
  3. pack it back into a raw LZ4 block,
  4. boot the camera (`run.cmd`/`run.sh --camera --rtos-lz4`) with a QMP socket,
  5. read the patched bytes back out of guest physical memory.

Exit status is 0 only when the patched string is found in guest RAM.
"""

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hostutil import Endpoint, launcher, lock_exclusive, popen, stop_tree, temp_parent  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
IMAGE_PA = 0x41CA36000          # where the firmware decompressor writes the image
DEFAULT_COMPONENT = REPO / "work/dec/all/06_compress_pr.bin"
DEFAULT_WORKDIR = REPO / "work/rtos-patch"


def run(cmd, **kwargs):
    print(f"+ {' '.join(str(c) for c in cmd)}", flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, **kwargs)


def qmp_cmd(stream, payload):
    stream.write(json.dumps(payload).encode() + b"\n")
    while True:
        line = stream.readline()
        if not line:
            raise ConnectionError("QMP closed")
        reply = json.loads(line)
        if "return" in reply:
            return reply["return"]
        if "error" in reply:
            raise RuntimeError(reply["error"])


def read_guest_bytes(stream, address, length, scratch):
    qmp_cmd(stream, {"execute": "pmemsave",
                     "arguments": {"val": address, "size": length,
                                   "filename": str(scratch)}})
    return scratch.read_bytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old", default="IM_RDMA_Init")
    parser.add_argument("--new", default="IM_RDMA_Test")
    parser.add_argument("--component", type=Path, default=DEFAULT_COMPONENT)
    parser.add_argument("--workdir", type=Path, default=DEFAULT_WORKDIR)
    parser.add_argument("--timeout", type=float, default=180.0,
                        help="seconds to wait for the patch to show up")
    args = parser.parse_args()

    old = args.old.encode()
    new = args.new.encode()
    if not old or old == new:
        parser.error("specify a non-empty string and a different replacement")
    if len(old) != len(new):
        parser.error("--old and --new must have the same length")
    if args.component == DEFAULT_COMPONENT and not args.component.is_file():
        run([sys.executable, REPO / "emulator/tools/prepare-runtime.py"])
    if not args.component.is_file():
        parser.error(f"missing component: {args.component}")

    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    args.workdir.mkdir(parents=True, exist_ok=True)
    # The saved base, patched image and LZ4 block belong to one verification.
    with (args.workdir / ".verify.lock").open("a") as lock:
        lock_exclusive(lock)
        with tempfile.TemporaryDirectory(prefix="s5m2-verify-", dir=temp_parent()) as tmp:
            return verify(args, old, new, Path(tmp))


def verify(args, old, new, runtime):
    base = args.workdir / "base.bin"
    patched = args.workdir / "patched.bin"
    block = args.workdir / "patched.lz4"

    run([sys.executable, REPO / "emulator/tools/rtos-lz4.py",
         "unpack", args.component, base])

    image = base.read_bytes()
    offsets = []
    start = 0
    while True:
        at = image.find(old, start)
        if at < 0:
            break
        offsets.append(at)
        start = at + 1
    if not offsets:
        raise ValueError(f"{args.old!r} not found in the image")
    print(f"{args.old} -> {args.new}: {len(offsets)} hit(s) at "
          f"{[hex(o) for o in offsets]}")

    data = bytearray(image)
    for at in offsets:
        data[at:at + len(old)] = new
    patched.write_bytes(bytes(data))

    run([sys.executable, REPO / "emulator/tools/rtos-lz4.py",
         "pack", patched, block])

    qmp = Endpoint(runtime / "q.sock")
    scratch = runtime / "guest.bin"

    cmd = [launcher(), "--camera", "--display", "none",
           "--rtos-lz4", block, "--qemu-args",
           "-monitor", "none", "-qmp", qmp.qemu_arg]
    # The launcher hands over to QEMU when its timeout is disabled. Own the VM directly.
    env = dict(os.environ, S5M2_TIMEOUT="0")
    print(f"+ {' '.join(str(c) for c in cmd)}", flush=True)
    qemu = popen([str(c) for c in cmd], env=env,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                 start_new_session=True)
    try:
        deadline = time.monotonic() + args.timeout
        sock = qmp.connect_until(qemu, deadline)
        with sock, sock.makefile("rwb", buffering=0) as stream:
            if "QMP" not in json.loads(stream.readline()):
                raise ConnectionError("QEMU did not send its QMP greeting")
            qmp_cmd(stream, {"execute": "qmp_capabilities"})
            target = IMAGE_PA + offsets[0]
            blob = b""
            while time.monotonic() < deadline:
                blob = read_guest_bytes(stream, target, len(new), scratch)
                if blob == new:
                    print(f"PASS: {target:#x} holds {new!r} "
                          f"(patched image is live in guest RAM)")
                    return 0
                time.sleep(0.5)
            raise TimeoutError(f"patch never appeared at {target:#x} (read {blob!r})")
    finally:
        stop_tree(qemu, grace=10)


def terminate(signum, frame):
    # Unwind the active VM and temporary-directory contexts on CI cancellation.
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, terminate)
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
