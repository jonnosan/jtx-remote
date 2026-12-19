"""The `jtx-remote e6400 draw` verb: draw to the live LCD over PEPtalk graphics command 0x30 — filled/outlined
rectangles, text in the default font, and inline 1-bpp bitmaps. Wired in through `E6400.cli_verbs()`.

A draw is transient screen state: it stays until the OS repaints the LCD (a mode change, or `e6400 press master`).
Only canvas 1 (the live 240x64 LCD) is shown; canvases 0 and 2-4 draw nothing visible. The byte forms are in
`protocol.py` (`gfx_*`), confirmed on a unit (EOS 4.63) and documented at
https://github.com/jonnosan/jtx-undocumented-midi-details/tree/main/e6400 (the 0x30 "Graphics Command")."""

from . import protocol as p

USAGE = (
    "usage: jtx-remote --port NAME e6400 draw <shape> [--canvas N] [--lock]\n"
    "  rect X0 Y0 X1 Y1 [--outline]   a filled (or --outline) rectangle; the LCD is 240x64\n"
    "  text X Y WORDS...              a string in the default font\n"
    "  bitmap X Y HEX                 an inline bitmap: 64 hex digits (16x16) or 256 (32x32), bits MSB-first by row\n"
    "  clear                          erase the whole LCD\n"
    "Options: --canvas N (default 1, the live LCD), --lock (bracket the draw in a screen lock/unlock).\n"
    "A draw is transient: it stays until the LCD repaints (change mode, or `e6400 press master`)."
)


def _opts(rest):
    """Split `rest` into (positionals, canvas, lock, outline)."""
    pos, canvas, lock, outline, i = [], p.LIVE_CANVAS, False, False, 0
    while i < len(rest):
        a = rest[i]
        if a == "--canvas" and i + 1 < len(rest):
            canvas = int(rest[i + 1], 0)
            i += 2
        elif a == "--lock":
            lock = True
            i += 1
        elif a == "--outline":
            outline = True
            i += 1
        else:
            pos.append(a)
            i += 1
    return pos, canvas, lock, outline


def draw(dev, rest, out):
    if not rest:
        out(USAGE)
        return
    shape = rest[0]
    pos, canvas, lock, outline = _opts(rest[1:])
    if shape == "rect":
        if len(pos) < 4:
            raise SystemExit(USAGE)
        x0, y0, x1, y1 = (int(v, 0) for v in pos[:4])
        dev.draw_rect(x0, y0, x1, y1, fill=not outline, canvas=canvas, lock=lock)
        out(f"drew a {'outlined' if outline else 'filled'} rectangle ({x0},{y0})-({x1},{y1}) on canvas {canvas}")
    elif shape == "text":
        if len(pos) < 3:
            raise SystemExit(USAGE)
        x, y = int(pos[0], 0), int(pos[1], 0)
        text = " ".join(pos[2:])
        dev.draw_text(x, y, text, canvas=canvas, lock=lock)
        out(f"drew {text!r} at ({x},{y}) on canvas {canvas}")
    elif shape == "bitmap":
        if len(pos) < 3:
            raise SystemExit(USAGE)
        x, y = int(pos[0], 0), int(pos[1], 0)
        try:
            data = bytes.fromhex(pos[2])
        except ValueError:
            raise SystemExit("bitmap HEX must be hex digits: 64 of them (16x16) or 256 (32x32)")
        if len(data) not in (32, 128):
            raise SystemExit(f"a bitmap is 64 hex digits (16x16) or 256 (32x32), not {len(data) * 2}")
        dev.draw_bitmap(x, y, data, canvas=canvas, lock=lock)
        out(f"drew a {16 if len(data) == 32 else 32}x{16 if len(data) == 32 else 32} bitmap at ({x},{y}) "
            f"on canvas {canvas}")
    elif shape == "clear":
        dev.clear_screen(canvas=canvas, lock=lock)
        out(f"cleared canvas {canvas}")
    else:
        raise SystemExit(USAGE)
    if canvas != p.LIVE_CANVAS:
        out(f"note: only canvas {p.LIVE_CANVAS} (the live LCD) is shown; canvas {canvas} draws nothing visible")


def verbs():
    """name -> (needs_port, handler). `draw` sends to the unit, so it needs a port."""
    return {"draw": (True, draw)}
