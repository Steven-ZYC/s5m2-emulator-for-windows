#!/usr/bin/env python3
"""Prepare the RTOS component and NAND image for the S5M2 V3.7 simulator."""

import argparse
import ctypes
from functools import lru_cache
import hashlib
import mmap
import os
import struct
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import aes_pure  # noqa: E402
from upd_inspect import looks_like_table, read_header  # noqa: E402
from hostutil import ascii_temp_dir, compiler_environment, msys2_bin  # noqa: E402

# 更新包的载荷密钥与 Panasonic 的 5 轮 AES-CBC 变体
PAYLOAD_KEY = bytes.fromhex("f38134d9946478057dd1e0566b3b579f")
PAYLOAD_ROUNDS = 5
PAYLOAD_BASE = 0x200


PAGE_SIZE = 2048
SPARE_SIZE = 64
PAGES_PER_BLOCK = 64
BLOCK_COUNT = 2048
BLOCK_SIZE = PAGE_SIZE * PAGES_PER_BLOCK
RAW_BLOCK_SIZE = (PAGE_SIZE + SPARE_SIZE) * PAGES_PER_BLOCK
RESERVED_BLOCKS = 8
PARTITION_START = 0x80000
PARTITION_SIZE = 0xF980000
SECTOR_SIZE = 512
POSTBOOT_BASES = (
    0x11EDB6000, 0x11F3F6000, 0x11F416000, 0x11FBF6000, 0x11FC16000,
)


def find_executable(name):
    """Locate a compiler: MSYS2's toolchain first, then whatever is on PATH."""
    bin_dir = msys2_bin()
    if bin_dir is not None:
        candidate = bin_dir / f"{name}.exe"
        if candidate.is_file():
            return str(candidate)
    return shutil.which(name)


@lru_cache(maxsize=1)
def native_decoder():
    """Use the host C compiler when available. The pure Python path is equivalent."""
    candidates = []
    if os.environ.get("CC"):
        candidates.append(shlex.split(os.environ["CC"]))
    if sys.platform == "win32":
        # MSYS2 UCRT64/MINGW64 gcc.exe first; a WinLibs gcc on PATH is often
        # broken by a non-ASCII user profile (its crt files live under it).
        candidates += [["gcc"], ["clang"]]
    else:
        candidates += [["cc"], ["gcc"], ["clang"]]
    if sys.platform == "win32":
        suffix, shared_flag = ".dll", "-shared"
    elif sys.platform == "darwin":
        suffix, shared_flag = ".dylib", "-dynamiclib"
    else:
        suffix, shared_flag = ".so", "-shared"
    # Keep the built library under work/ (Windows cannot delete a loaded DLL from
    # a temporary directory). MinGW's assembler and linker only accept ASCII
    # paths, so on Windows both compile in %SystemRoot%\\Temp and are moved here.
    library = ROOT / "work" / "dec" / f"v37-decode{suffix}"
    source = Path(__file__).with_name("v37-decode.c")
    if (not library.is_file() or library.stat().st_mtime < source.stat().st_mtime):
        library.parent.mkdir(parents=True, exist_ok=True)
        built_ok = False
        with tempfile.TemporaryDirectory(prefix="s5m2-decode-", dir=ascii_temp_dir()) as temp:
            temp = Path(temp)
            staged = temp / source.name
            shutil.copy2(source, staged)
            for candidate in candidates:
                executable = find_executable(candidate[0])
                if executable is None:
                    continue
                compiler = [executable, *candidate[1:]]
                env = compiler_environment(executable) if sys.platform == "win32" else None
                built = temp / f"v37-decode{suffix}"
                try:
                    subprocess.run([*compiler, "-O2", "-fPIC", shared_flag, str(staged),
                                    "-o", str(built)], check=True, env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except (OSError, subprocess.CalledProcessError):
                    continue
                pending = library.with_name(library.name + f".{os.getpid()}.tmp")
                shutil.copy2(built, pending)
                os.replace(pending, library)
                built_ok = True
                break
        if not built_ok:
            print("note: no working C compiler for the decoder; using the pure Python AES",
                  file=sys.stderr)
            return None
    decode = ctypes.CDLL(str(library)).v37_decode_cbc
    decode.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_char_p]
    decode.restype = None
    return decode


def load_partition(update, entry, cache):
    """取一个分区的**明文**。

    更新包里 flags=3 的载荷是密文（AES-CBC，5 轮变体），
    相机写 NAND 前会解密；flags=2 的本来就是明文。二者在包内的位置都是
    ``0x200 + addrA``，解出来的明文就是应写入 NAND 的字节（postboot 的
    ``LOAD`` 头本来就在明文开头，不需要再造）。
    """
    name = entry["name"]
    size = entry["size"]
    want = entry["sha256"]
    cached = cache / f"{name}.bin"
    if cached.is_file():
        data = bytearray(cached.read_bytes())
        if len(data) == size and hashlib.sha256(bytes(data)).hexdigest() == want:
            return data
    start = PAYLOAD_BASE + int(entry["addr_a"], 16)
    with update.open("rb") as handle:
        handle.seek(start)
        raw = handle.read(size)
    if len(raw) != size:
        raise ValueError(f"{name}: 更新包读取越界")
    if entry["flags"] == 3:
        iv = bytes.fromhex(entry["nonce"])[:16]
        if size % 16:
            raise ValueError(f"{name}: invalid CBC block length")
        decode = native_decoder()
        if decode is None:
            data = bytearray(aes_pure.cbc_decrypt(PAYLOAD_KEY, iv, raw, PAYLOAD_ROUNDS))
        else:
            data = bytearray(raw)
            decode((ctypes.c_ubyte * size).from_buffer(data), size, PAYLOAD_KEY, iv)
    else:
        data = bytearray(raw)
    if hashlib.sha256(bytes(data)).hexdigest() != want:
        raise ValueError(f"{name}: 明文 SHA-256 不符")
    cache.mkdir(parents=True, exist_ok=True)
    fd, pending = tempfile.mkstemp(dir=cache, prefix=".pending-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(pending, cached)
    finally:
        Path(pending).unlink(missing_ok=True)
    return data


def collect_blocks(update, components):
    with update.open("rb") as source, mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as image:
        entries = looks_like_table(image, 0x2EC, 58)
        if (read_header(image)["model_id"] != "MC8223" or not entries or
                len(entries) != 58 or entries[6]["name"] != "compress_pr"):
            raise ValueError("expected the S5M2 V3.7 update directory")

    mbr = bytearray(BLOCK_SIZE)
    struct.pack_into("<B3xII", mbr, 0x1C2, 0x0B,
                     PARTITION_START // SECTOR_SIZE, PARTITION_SIZE // SECTOR_SIZE)
    mbr[0x1FE:0x200] = b"\x55\xaa"
    mbr[PAGE_SIZE:] = b"\xff" * (BLOCK_SIZE - PAGE_SIZE)
    blocks = {0: mbr}

    # The program partition also supplies a load table and ancillary data
    # that the application reads from NAND after the kernel has started.
    # compress_pr uses the machine's existing boot path. The final entry
    # is an installer placeholder for the MBR.
    cache = Path(os.environ.get("S5M2_PLAIN_CACHE",
                                ROOT / "work" / "nand" / "plain"))
    component = components / "06_compress_pr.bin"
    if not component.is_file():
        payload = load_partition(update, entries[6], cache)
        components.mkdir(parents=True, exist_ok=True)
        fd, pending = tempfile.mkstemp(dir=components, prefix=".pending-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
            try:
                os.link(pending, component)
            except OSError:
                if not component.is_file():
                    os.replace(pending, component)
        finally:
            Path(pending).unlink(missing_ok=True)
        del payload

    for index in (5, *range(7, 57)):
        entry = entries[index]
        if not entry["size"]:
            continue
        data = load_partition(update, entry, cache)
        address = int(entry["addr_b"], 16)
        if len(data) != entry["size"] or not PARTITION_START <= address:
            raise ValueError(f"{entry['name']}: unexpected V3.7 partition size or address")
        if address + len(data) > PARTITION_START + PARTITION_SIZE:
            raise ValueError(f"{entry['name']}: partition exceeds simulated NAND")

        if 7 <= index < 7 + len(POSTBOOT_BASES):
            valid_end, data_address, zero_end, load_address = struct.unpack_from(
                "<QQQQ", data, 0x10
            )
            if load_address != POSTBOOT_BASES[index - 7] or not (
                    0x120F96000 <= data_address <= valid_end <= zero_end <= 0x122456000):
                raise ValueError(f"{entry['name']}: unexpected postboot load header")

        offset = 0
        while offset < len(data):
            block, position = divmod(address + offset, BLOCK_SIZE)
            count = min(len(data) - offset, BLOCK_SIZE - position)
            if block not in blocks:
                blocks[block] = bytearray(b"\xff" * BLOCK_SIZE)
            blocks[block][position:position + count] = data[offset:offset + count]
            offset += count
    return blocks


def write_image(output, blocks):
    erased = b"\xff" * RAW_BLOCK_SIZE
    if output.exists():
        raise FileExistsError(f"NAND output already exists: {output}")
    fd, pending = tempfile.mkstemp(dir=output.parent, prefix=".nand-")
    try:
        with os.fdopen(fd, "wb") as image:
            for physical in range(BLOCK_COUNT):
                logical = physical - RESERVED_BLOCKS
                if logical not in blocks:
                    image.write(erased)
                    continue
                data = blocks[logical]
                spare = bytearray(b"\xff" * SPARE_SIZE)
                # Keep both bad-block marker bytes erased. The FTL skips them
                # when reading the type, big-endian logical block and serial.
                struct.pack_into(">BHBB", spare, 2, 0, logical, 1, 0)
                # App 扫描块时先读 page 1 的 spare 再读 page 0，
                # 所以 page 0/1 都要带 FTL 元数据，否则会被判成擦除块。
                for offset in range(0, BLOCK_SIZE, PAGE_SIZE):
                    image.write(data[offset:offset + PAGE_SIZE])
                    image.write(spare if offset < 2 * PAGE_SIZE
                                 else erased[:SPARE_SIZE])
        try:
            os.link(pending, output)
        except OSError:
            os.replace(pending, output)
    finally:
        Path(pending).unlink(missing_ok=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("update", type=Path, help="local S5m2_V37.bin update")
    parser.add_argument("components", type=Path,
                        help="directory for the boot component 06_compress_pr.bin")
    parser.add_argument("output", type=Path, help="new raw NAND image to create")
    args = parser.parse_args()
    try:
        blocks = collect_blocks(args.update, args.components)
        write_image(args.output, blocks)
    except (OSError, ValueError, struct.error, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
    print(f"{args.output}: {BLOCK_COUNT * RAW_BLOCK_SIZE} bytes, {len(blocks)} mapped blocks")


if __name__ == "__main__":
    main()
