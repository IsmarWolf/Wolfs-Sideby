"""Draws the Sideby icon (two linked rings + a note) into web/icon.png and sideby.ico.
Run with any Python that has Pillow: py -3 tools/make_icon.py"""
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
S = 1024  # drawn big, then scaled down smoothly
CYAN, WHITE, BG = (74, 228, 236, 255), (240, 240, 240, 255), (8, 10, 11, 255)


def ring(d, cx, cy, r, w, color, start=0, end=360):
    d.arc([cx - r, cy - r, cx + r, cy + r], start, end, fill=color, width=w)


img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle([0, 0, S - 1, S - 1], radius=220, fill=BG)
r, w, cy = 215, 50, 512
lx, rx = 512 - 92, 512 + 92
ring(d, rx, cy, r, w, WHITE)
ring(d, lx, cy, r, w, CYAN)
ring(d, rx, cy, r, w, WHITE, 228, 262)  # white passes over cyan up top: linked rings
# the note, inside where the rings overlap
k, nx, ny = 0.62, 512, 515


def P(x, y):
    return (nx + x * k, ny + y * k)


def box(x0, y0, x1, y1):
    return [*P(x0, y0), *P(x1, y1)]


d.ellipse(box(-92, 40, -32, 100), fill=WHITE)
d.ellipse(box(22, 10, 82, 70), fill=WHITE)
d.rectangle(box(-50, -85, -32, 72), fill=WHITE)
d.rectangle(box(64, -115, 82, 42), fill=WHITE)
d.polygon([P(-50, -85), P(82, -133), P(82, -95), P(-50, -47)], fill=WHITE)

big = img.resize((256, 256), Image.LANCZOS)
(ROOT / "web").mkdir(exist_ok=True)
big.save(ROOT / "web" / "icon.png")
big.save(ROOT / "sideby.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("ok")
