#!/usr/bin/env python3
"""Turn the captures into the files the READMEs link to.

    python3 tools/screenshots/prepare.py <captures> <output> [width in pixels]

Only the pixels are carried over. Each picture is decoded, scaled to the
width given (540 by default, half of the emulator's screen) and written as a
new PNG, so the file holds the picture and nothing else: no text chunks, no
time of capture, no colour profile. The check at the end fails the run if a
file comes out with anything but the chunks a bare PNG needs.

A picture cannot be taken back out of a repository's history. Look at every
one before committing it.

Needs Pillow.
"""
import struct
import sys
from pathlib import Path

from PIL import Image

# The captures the READMEs use. The others are there to debug a run.
NAMES = ("terminal", "image", "document", "page", "windows", "answered")
BARE = {b"IHDR", b"PLTE", b"IDAT", b"IEND"}


def chunks(path: Path) -> list[bytes]:
    data = path.read_bytes()
    found, at = [], 8
    while at < len(data):
        (length,) = struct.unpack(">I", data[at : at + 4])
        found.append(data[at + 4 : at + 8])
        at += 12 + length
    return found


def main() -> int:
    if len(sys.argv) not in (3, 4):
        print(__doc__)
        return 2
    source, target = Path(sys.argv[1]), Path(sys.argv[2])
    width = int(sys.argv[3]) if len(sys.argv) == 4 else 540
    target.mkdir(parents=True, exist_ok=True)
    status = 0
    for name in NAMES:
        path = source / f"{name}.png"
        if not path.exists():
            print(f"{name}: no capture")
            continue
        with Image.open(path) as opened:
            picture = opened.convert("RGB")
        height = round(picture.height * width / picture.width)
        small = picture.resize((width, height), Image.LANCZOS)
        clean = Image.new("RGB", small.size)
        clean.putdata(list(small.getdata()))
        out = target / f"{name}.png"
        clean.save(out, format="PNG", optimize=True)
        extra = [c.decode("ascii", "replace") for c in chunks(out) if c not in BARE]
        if extra:
            print(f"{name}: unexpected chunks {extra}")
            status = 1
        print(f"{name}: {small.width}x{small.height}, {out.stat().st_size // 1024} KB")
    return status


if __name__ == "__main__":
    sys.exit(main())
