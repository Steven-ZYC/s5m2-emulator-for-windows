#!/usr/bin/env python3
"""Minimal pure-Python Flattened Device Tree (DTB) reader/writer.

Only the operations this repository needs are provided: walk nodes, read,
replace, add and remove properties, delete nodes, and write the tree back.
It replaces dtc/fdtput so the Windows launcher has no extra dependencies.

    import fdtlib
    tree = fdtlib.DeviceTree.from_dtb(path)
    tree.node("/cpus/cpu@1").delete()
    tree.node("/soc/usio_uart@e700070").set_prop("status", b"okay\\0")
    tree.to_dtb(output)
"""

from __future__ import annotations

import struct
from pathlib import Path

FDT_MAGIC = 0xD00DFEED
FDT_BEGIN_NODE = 1
FDT_END_NODE = 2
FDT_PROP = 3
FDT_NOP = 4
FDT_END = 9
SUPPORTED_VERSIONS = (16, 17)


class FdtError(ValueError):
    """Malformed or unsupported device tree data."""


def _align4(n):
    return (n + 3) & ~3


class Node:
    def __init__(self, name, parent=None):
        self.name = name
        self.parent = parent
        self.props = []          # list of [name, bytes] in file order
        self.children = []      # list of Node in file order

    # ---- structure -------------------------------------------------------
    @property
    def path(self):
        parts = []
        node = self
        while node.parent is not None:
            parts.append(node.name)
            node = node.parent
        return "/" + "/".join(reversed(parts))

    def children_by_name(self, name):
        return [c for c in self.children if c.name == name]

    def find(self, path):
        """Return the node at *path* (``/soc/usio_uart@e700070``) or None.

        A name without a leading slash is looked up among all descendants,
        which is handy for ``fdtput``-style references like ``usio_uart@e700070``.
        """
        if path.startswith("/"):
            node = self.root
            parts = [p for p in path.split("/") if p]
        else:
            matches = [n for n in self.root.walk() if n.name == path]
            return matches[0] if len(matches) == 1 else None
        for part in parts:
            node = next((c for c in node.children if c.name == part), None)
            if node is None:
                return None
        return node

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    @property
    def root(self):
        node = self
        while node.parent is not None:
            node = node.parent
        return node

    def new_child(self, name):
        child = Node(name, self)
        self.children.append(child)
        return child

    def delete(self):
        """Remove this node from its parent."""
        if self.parent is None:
            raise FdtError("cannot delete the root node")
        self.parent.children.remove(self)

    # ---- properties -----------------------------------------------------
    def get_prop(self, name):
        for prop in self.props:
            if prop[0] == name:
                return prop[1]
        return None

    def set_prop(self, name, value):
        """Create or replace a property. *value* is raw bytes (list[int] also ok)."""
        value = bytes(value)
        for prop in self.props:
            if prop[0] == name:
                prop[1] = value
                return
        self.props.append([name, value])

    def remove_prop(self, name):
        self.props = [p for p in self.props if p[0] != name]

    # ---- value helpers ---------------------------------------------------
    @staticmethod
    def cells(value):
        """Decode a property as big-endian 32-bit cells (len must be a multiple of 4)."""
        if len(value) % 4:
            raise FdtError(f"property length {len(value)} is not a multiple of 4")
        return list(struct.unpack(f">{len(value) // 4}I", value))

    @staticmethod
    def from_cells(values):
        return b"".join(struct.pack(">I", int(v) & 0xFFFFFFFF) for v in values)

    @staticmethod
    def string(value):
        """Decode a NUL-terminated string property."""
        return value.split(b"\0", 1)[0].decode("utf-8", "replace")

    def describe(self, name):
        """Human readable property value for status output."""
        value = self.get_prop(name)
        if value is None:
            return None
        text = value.rstrip(b"\0")
        if text and all(32 <= b < 127 for b in text):
            return f'"{text.decode()}"'
        if len(value) % 4 == 0:
            return "<" + " ".join(f"0x{x:x}" for x in self.cells(value)) + ">"
        return "[" + value.hex() + "]"


class DeviceTree:
    def __init__(self, root, boot_cpuid=0, reservemap=()):
        self.root = root
        self.boot_cpuid = boot_cpuid
        self.reservemap = list(reservemap)   # (address, size) pairs

    @classmethod
    def from_dtb(cls, source):
        data = Path(source).read_bytes()
        if len(data) < 40:
            raise FdtError("file too short for a device tree blob")
        (magic, total, off_struct, off_strings, off_rsv, version, last_comp,
         boot_cpuid, _size_strings, _size_struct) = struct.unpack_from(">10I", data)
        if magic != FDT_MAGIC:
            raise FdtError("not a device tree blob (bad magic)")
        if version not in SUPPORTED_VERSIONS or last_comp > 17:
            raise FdtError(f"unsupported device tree version {version}/{last_comp}")
        if total > len(data):
            raise FdtError("truncated device tree blob")

        reservemap = []
        offset = off_rsv
        while True:
            address, size = struct.unpack_from(">QQ", data, offset)
            offset += 16
            if address == 0 and size == 0:
                break
            reservemap.append((address, size))

        strings = data[off_strings:]
        root = None
        stack = []
        offset = off_struct
        end = off_struct + struct.unpack_from(">I", data, 36)[0]
        while offset < end:
            token = struct.unpack_from(">I", data, offset)[0]
            offset += 4
            if token == FDT_NOP:
                continue
            if token == FDT_BEGIN_NODE:
                stop = data.index(b"\0", offset)
                name = data[offset:stop].decode()
                offset = _align4(stop + 1)
                node = Node(name, stack[-1] if stack else None)
                if stack:
                    stack[-1].children.append(node)
                elif root is None:
                    root = node
                else:
                    raise FdtError("multiple root nodes")
                stack.append(node)
            elif token == FDT_END_NODE:
                if not stack:
                    raise FdtError("unbalanced FDT_END_NODE")
                stack.pop()
            elif token == FDT_PROP:
                length, nameoff = struct.unpack_from(">II", data, offset)
                offset += 8
                value = bytes(data[offset:offset + length])
                offset = _align4(offset + length)
                stop = strings.index(b"\0", nameoff)
                pname = strings[nameoff:stop].decode()
                if not stack:
                    raise FdtError("property outside of a node")
                stack[-1].props.append([pname, value])
            elif token == FDT_END:
                break
            else:
                raise FdtError(f"unknown structure token {token}")
        if stack or root is None:
            raise FdtError("device tree structure block is not balanced")
        return cls(root, boot_cpuid, reservemap)

    def node(self, path):
        return self.root.find(path)

    def to_bytes(self):
        strings = bytearray()
        string_offsets = {}

        def string_offset(name):
            if name not in string_offsets:
                string_offsets[name] = len(strings)
                strings.extend(name.encode() + b"\0")
            return string_offsets[name]

        struct_block = bytearray()

        def emit(node):
            struct_block.extend(struct.pack(">I", FDT_BEGIN_NODE))
            struct_block.extend(node.name.encode() + b"\0")
            while len(struct_block) % 4:
                struct_block.append(0)
            for name, value in node.props:
                struct_block.extend(struct.pack(">III", FDT_PROP, len(value),
                                                string_offset(name)))
                struct_block.extend(value)
                while len(struct_block) % 4:
                    struct_block.append(0)
            for child in node.children:
                emit(child)
            struct_block.extend(struct.pack(">I", FDT_END_NODE))

        emit(self.root)
        struct_block.extend(struct.pack(">I", FDT_END))

        header_size = 40
        rsv_offset = _align4(header_size)
        rsv = b"".join(struct.pack(">QQ", a, s) for a, s in self.reservemap) + bytes(16)
        struct_offset = _align4(rsv_offset + len(rsv))
        strings_offset = struct_offset + len(struct_block)
        total = strings_offset + len(strings)
        header = struct.pack(">10I", FDT_MAGIC, total, struct_offset, strings_offset,
                             rsv_offset, 17, 16, self.boot_cpuid, len(strings),
                             len(struct_block))
        blob = bytearray(header)
        blob.extend(bytes(rsv_offset - len(blob)))
        blob.extend(rsv)
        blob.extend(bytes(struct_offset - len(blob)))
        blob.extend(struct_block)
        blob.extend(strings)
        return bytes(blob)

    def to_dtb(self, destination):
        destination = Path(destination)
        destination.write_bytes(self.to_bytes())
        return destination


def parse_int(text):
    """Parse a cell value the way fdtput does (decimal, 0x hex, 0 octal)."""
    text = text.strip()
    if text.lower().startswith("0x"):
        return int(text, 16)
    if text.startswith("0") and len(text) > 1:
        return int(text, 8)
    return int(text)


def _cli(argv):
    """``fdtlib.py DTB [-r NODE ...] [-t s|x|i] NODE PROP [VALUE ...]`` (fdtput-like)."""
    import argparse
    parser = argparse.ArgumentParser(description="Edit a DTB in place without dtc.")
    parser.add_argument("dtb")
    parser.add_argument("-r", "--remove", nargs="+", default=[], metavar="NODE")
    parser.add_argument("-t", "--type", choices=("s", "x", "i"), default="x")
    parser.add_argument("node_prop", nargs="*", metavar="[NODE PROP [VALUE...]]")
    args = parser.parse_args(argv)
    tree = DeviceTree.from_dtb(args.dtb)
    for path in args.remove:
        node = tree.node(path)
        if node is None:
            parser.error(f"node not found: {path}")
        node.delete()
    if args.node_prop:
        node = tree.node(args.node_prop[0])
        if node is None:
            parser.error(f"node not found: {args.node_prop[0]}")
        if len(args.node_prop) < 2:
            parser.error("missing property name")
        name, values = args.node_prop[1], args.node_prop[2:]
        if args.type == "s":
            value = (values or [""]).pop().encode() + b"\0"
        else:
            value = Node.from_cells(parse_int(v) for v in values)
        node.set_prop(name, value)
    tree.to_dtb(args.dtb)
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_cli(sys.argv[1:]))
