"""Builds the platform evolution animation (a GIF) from the per-module PNG frames.

Usage: python scripts/diagram_animation.py <output.gif> <frame.png> [<frame.png> ...]
Called by scripts/render_diagrams; needs Pillow.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

WIDTH = 1600
FRAME_MS = 3000
LAST_FRAME_MS = 6000


def build_animation(output: Path, frames: list[Path]) -> None:
    images = []
    for frame in frames:
        image = Image.open(frame).convert("RGB")
        height = round(image.height * WIDTH / image.width)
        image = image.resize((WIDTH, height), Image.Resampling.LANCZOS)
        images.append(image.quantize(colors=128, method=Image.Quantize.MEDIANCUT))
    durations = [FRAME_MS] * (len(images) - 1) + [LAST_FRAME_MS]
    images[0].save(output, save_all=True, append_images=images[1:], duration=durations, loop=0, optimize=True)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    build_animation(Path(argv[0]), [Path(frame) for frame in argv[1:]])
    print(f"wrote {argv[0]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
