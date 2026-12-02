#!/usr/bin/env python3
"""Windows-only source patches for the bundled QEMU tree (called by build.cmd).

    patch-qemu-source.py <qemu-source>

1. scripts/symlink-install-tree.py builds a ``qemu-bundle`` tree of symbolic
   links in the build directory. Creating symlinks on Windows needs Developer
   Mode or an elevated prompt, so hard links (NTFS, no privilege) are used
   instead, with a plain copy as the last resort. Everything else in QEMU's
   configure/build path already works on Windows through MSYS2.

The patch is idempotent and only applied when the original text is present.
"""
import sys
from pathlib import Path


HELPER = (
    "def link_or_copy(source, dest):\n"
    "    import shutil\n"
    "    if not os.path.exists(source):\n"
    "        # configure runs before the binaries exist; a symlink would merely\n"
    "        # dangle on POSIX, so nothing has to be linked here.\n"
    "        return\n"
    "    try:\n"
    "        os.link(source, dest)\n"
    "    except OSError:\n"
    "        shutil.copy2(source, dest)\n"
    "\n"
    "\n")
HELPER_ANCHOR = "introspect = os.environ.get('MESONINTROSPECT')\n"


def patch_symlink_tree(source):
    script = source / "scripts" / "symlink-install-tree.py"
    text = script.read_text()
    if "link_or_copy" not in text:
        call = "        os.symlink(source, bundle_dest)\n"
        if call not in text or HELPER_ANCHOR not in text:
            sys.exit(f"patch-qemu-source.py: unexpected {script}; cannot patch")
        text = text.replace(call, (
            "        if os.name == 'nt':\n"
            "            link_or_copy(source, bundle_dest)\n"
            "            continue\n"
            "        os.symlink(source, bundle_dest)\n"))
        text = text.replace(HELPER_ANCHOR, HELPER + HELPER_ANCHOR)
        script.write_text(text)
        print("patched scripts/symlink-install-tree.py (hard links on Windows)")
        return
    # Already patched: refresh the helper with the current version.
    start = text.index("def link_or_copy(source, dest):")
    end = text.index(HELPER_ANCHOR)
    if text[start:end] != HELPER:
        script.write_text(text[:start] + HELPER + text[end:])
        print("updated link_or_copy in scripts/symlink-install-tree.py")
    else:
        print("symlink-install-tree.py already patched")


TEXTURE_CREATE = (
    "    scon->texture = SDL_CreateTexture(scon->real_renderer, format,\n"
    "                                      SDL_TEXTUREACCESS_STREAMING,\n"
    "                                      surface_width(new_surface),\n"
    "                                      surface_height(new_surface));\n"
    "    sdl2_2d_redraw(scon);\n")
TEXTURE_CREATE_PATCHED = (
    "    scon->texture = SDL_CreateTexture(scon->real_renderer, format,\n"
    "                                      SDL_TEXTUREACCESS_STREAMING,\n"
    "                                      surface_width(new_surface),\n"
    "                                      surface_height(new_surface));\n"
    "    {\n"
    "        /* s5m2: Windows DPI scaling stretches the 800x600 window and the\n"
    "         * default nearest filter leaves text jagged.  S5M2_SDL_SCALE=\n"
    "         * nearest|linear|best (default linear) picks the filter. */\n"
    "        const char *scale = getenv(\"S5M2_SDL_SCALE\");\n"
    "        SDL_ScaleMode mode = SDL_ScaleModeLinear;\n"
    "\n"
    "        if (scale && g_str_equal(scale, \"nearest\")) {\n"
    "            mode = SDL_ScaleModeNearest;\n"
    "        } else if (scale && g_str_equal(scale, \"best\")) {\n"
    "            mode = SDL_ScaleModeBest;\n"
    "        }\n"
    "        SDL_SetTextureScaleMode(scon->texture, mode);\n"
    "    }\n"
    "    sdl2_2d_redraw(scon);\n")


def patch_sdl_scale(source):
    """Let the board model choose the SDL texture filter (sharp vs. smooth)."""
    path = source / "ui" / "sdl2-2d.c"
    text = path.read_text()
    if "S5M2_SDL_SCALE" in text:
        return
    if TEXTURE_CREATE not in text:
        sys.exit(f"patch-qemu-source.py: unexpected {path}; cannot patch")
    path.write_text(text.replace(TEXTURE_CREATE, TEXTURE_CREATE_PATCHED))
    print("patched ui/sdl2-2d.c (S5M2_SDL_SCALE texture filter)")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    qemu = Path(sys.argv[1])
    if sys.platform == "win32":
        patch_symlink_tree(qemu)
        patch_sdl_scale(qemu)
    else:
        print("patch-qemu-source.py: nothing to do on this host")
