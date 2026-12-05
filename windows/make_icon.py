"""Build windows/theline.ico (16, 32, 48, 256 px). Build-time only; needs Pillow.

Design: black #0A0A0A rounded square, a lime #C8FF00 horizontal line with a small lime dot.
Run: py -3 windows\\make_icon.py
"""
import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "theline.ico")
BLACK = (10, 10, 10, 255)
LIME = (200, 255, 0, 255)
SIZES = (16, 32, 48, 256)


def draw(size):
    s = 4                                   # draw large, scale down for smooth edges
    n = size * s
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, n - 1, n - 1), radius=int(n * 0.22), fill=BLACK)
    thick = max(int(n * 0.09), 2 * s)       # never thinner than 2 px at the final size
    cy = n // 2
    x0, x1 = int(n * 0.18), int(n * 0.66)
    d.rounded_rectangle((x0, cy - thick // 2, x1, cy + thick // 2), radius=thick // 2, fill=LIME)
    r = int(thick * 0.95)
    cx = int(n * 0.80)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=LIME)
    return img.resize((size, size), Image.LANCZOS)


def main():
    images = [draw(sz) for sz in SIZES]
    images[-1].save(OUT, format="ICO", sizes=[(sz, sz) for sz in SIZES], append_images=images[:-1])
    print("wrote %s (%s)" % (OUT, ", ".join(str(sz) for sz in SIZES)))


if __name__ == "__main__":
    main()
