#!/usr/bin/env python3
"""Expand the bundled QEMU source and pinned subprojects into a local work tree."""

import configparser
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from shutil import copytree


def untar(archive, destination):
    """Expand a tarball. Windows hosts have no reliable symlinks, so there the
    seven Linux-only libvduse/libvhost-user links are replaced by copies."""
    if os.name != "nt":
        subprocess.run(["tar", "-xf", str(archive), "-C", str(destination)], check=True)
        return
    with tarfile.open(archive) as bundle:
        members = bundle.getmembers()
        pending = [m for m in members if m.issym() or m.islnk()]
        regular = [m for m in members if not (m.issym() or m.islnk())]
        try:
            bundle.extractall(destination, members=regular, filter="data")
        except TypeError:  # Python < 3.12 without the filter= backport
            bundle.extractall(destination, members=regular)
        for member in pending:
            link = Path(destination) / member.name
            if member.issym():
                target = (link.parent / member.linkname).resolve()
            else:
                target = Path(destination) / member.linkname
            if target.is_dir():
                copytree(target, link)
            else:
                shutil.copy2(target, link)


def check_archives(vendor):
    for entry in (vendor / "SHA256SUMS").read_text().splitlines():
        expected, name = entry.split()
        digest = hashlib.sha256()
        with (vendor / name).open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != expected:
            raise ValueError(f"SHA-256 mismatch for {name}")


def unpack(destination):
    vendor = Path(__file__).resolve().parent
    check_archives(vendor)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".qemu-source-", dir=destination.parent) as scratch:
        staging = Path(scratch)
        untar(vendor / "qemu-9.2.4.tar.gz", staging)
        source = staging / "qemu-9.2.4"
        projects = source / "subprojects"
        for name in ("berkeley-softfloat-3", "berkeley-testfloat-3", "keycodemapdb"):
            untar(vendor / (name + ".tar.gz"), projects)
            wrap = configparser.ConfigParser()
            wrap.read(projects / (name + ".wrap"))
            patch = wrap["wrap-git"].get("patch_directory")
            if patch:
                copytree(projects / "packagefiles" / patch, projects / name, dirs_exist_ok=True)
        source.rename(destination)


if __name__ == "__main__":
    unpack(Path(sys.argv[1]).resolve())
