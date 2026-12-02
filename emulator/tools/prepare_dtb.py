#!/usr/bin/env python3
"""Prepare an emulator-friendly device tree from the camera's own DTB.

The production DTB is deliberately hostile to observation:

    bootargs = "... loglevel=0 console=null"
    status   = "disabled"          on the console UART

so nothing is ever printed.  For emulator work we keep every address and
property identical, and change only what is needed to see the kernel boot:

  * /chosen/bootargs          console=null -> console=ttyUSI0,115200n8
                              loglevel=0   -> loglevel=8
                              (+ earlycon=mlb_usio,mmio,0xe700070)
  * /soc/usio_uart@e700070    status       "disabled" -> "okay"

Everything else is left byte-identical in meaning.  The tree is edited in
place with the bundled pure-Python FDT reader/writer (tools/fdtlib.py), so
dtc/fdtput are not required on Windows, macOS or Linux.

Usage:
    prepare_dtb.py <input.dtb> <output.dtb> [--root=...] [--append=...]
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fdtlib  # noqa: E402

CONSOLE_MMIO = 0x0E700070
CONSOLE_NODE = "usio_uart@e700070"


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--single-cpu", action="store_true",
                    help="删掉 cpu@1..3，让 Linux 只用一个核（核 1-3 留给 RTOS）")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--root", default=None,
                    help="override root= in bootargs (e.g. /dev/ram0)")
    ap.add_argument("--append", default="",
                    help="extra bootargs appended verbatim")
    ap.add_argument("--console", default="ttyUSI0,115200n8")
    ap.add_argument("--keep-bootargs", action="store_true",
                    help="do not rewrite bootargs at all")
    args = ap.parse_args()

    try:
        tree = fdtlib.DeviceTree.from_dtb(args.input)
        root = tree.root

        chosen = root.find("/chosen")
        if chosen is None:
            raise SystemExit("bootargs not found in /chosen")
        raw = chosen.get_prop("bootargs")
        if raw is None:
            raise SystemExit("bootargs not found in /chosen")
        ba = fdtlib.Node.string(raw)

        if not args.keep_bootargs:
            if args.root:
                ba = re.sub(r"root=\S+", f"root={args.root}", ba)

            # console=null must go, otherwise the kernel stays silent
            if "console=" in ba:
                ba = re.sub(r"console=\S+", f"console={args.console}", ba)
            else:
                ba += f" console={args.console}"

            if "loglevel=" in ba:
                ba = re.sub(r"loglevel=\d+", "loglevel=8", ba)
            else:
                ba += " loglevel=8"

            if "earlycon" not in ba:
                ba += f" earlycon=mlb_usio,mmio,0x{CONSOLE_MMIO:x}"

            if args.append:
                ba += " " + args.append

            chosen.set_prop("bootargs", ba.encode() + b"\0")

        if args.single_cpu:
            # Linux 只留 cpu@0。真实固件里 cpu@1..3 是给 RTOS 的（DTB 原本把
            # cpu@0..2 标成 disabeld/disabled、只留 cpu@3 okay），但 4.19 的
            # PSCI SMP 路径不查 status，仍会把它们拉起来覆盖 RTOS。
            # 直接删掉节点最干净：Linux 只剩一个核。
            cpus = root.find("/cpus")
            for n in ("1", "2", "3"):
                node = cpus.find(f"/cpus/cpu@{n}") if cpus else None
                if node is None:
                    raise SystemExit(f"cpu@{n}: expected 1 match, got 0")
                node.delete()

        # enable the console UART node only
        node = root.find(f"/soc/{CONSOLE_NODE}") or root.find(CONSOLE_NODE)
        if node is None:
            raise SystemExit(f"node {CONSOLE_NODE} not found")
        node.set_prop("status", b"okay\0")

        tree.to_dtb(args.output)
    except (OSError, fdtlib.FdtError) as exc:
        raise SystemExit(f"prepare_dtb.py: {exc}")

    print(f"wrote {args.output}")
    # echo the result for review
    print("\n/chosen:")
    for name, _ in chosen.props:
        print(f"    {name} = {chosen.describe(name)}")
    print(f"\n{CONSOLE_NODE}:")
    for name, _ in node.props:
        print(f"    {name} = {node.describe(name)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
