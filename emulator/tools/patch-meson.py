#!/usr/bin/env python3
"""Register the s5m2 board model (and its libturbojpeg/libjpeg deps) in hw/arm/meson.build.

Used by both build.sh and build.cmd. Idempotent: prints whether the file changed.
Usage: patch-meson.py <qemu-source>/hw/arm/meson.build
"""
import pathlib
import sys


def patch(path):
    path = pathlib.Path(path)
    text = path.read_text()
    prefix = "arm_ss.add(when: 'CONFIG_VEXPRESS', if_true: "
    old = (prefix + "files('s5m2.c'))\n",
           prefix + "[files('s5m2.c'), dependency('libturbojpeg')])\n",
           prefix + "[files('s5m2.c', 's5m2-jpeg.c'), dependency('libturbojpeg')])\n")
    line = (prefix + "[files('s5m2.c', 's5m2-jpeg.c'), "
            "dependency('libturbojpeg'), dependency('libjpeg')])\n")
    if line not in text:
        for previous in old:
            text = text.replace(previous, '')
        path.write_text(text.rstrip() + '\n\n' + line)
        print("meson.build updated")
    else:
        print("meson.build already up to date")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    patch(sys.argv[1])
