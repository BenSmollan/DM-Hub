"""A test adventure laid out the way design tools like Canva export it (all text original):
small A4 type whose size changes from page to page, a different full-page photo behind every page, pictures
nested in groups with their own coordinate system and cropped by clipping masks (so an image's own size says
nothing about what is visible), dark text panels drawn as images, see-through character cut-outs, a page-wide
panel rectangle behind several boxes, GM notes in boxes, and two maps sharing a page with art.
"""
from __future__ import annotations

import io

import numpy as np
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

W, H = A4
SCALE = 4.0          # the groups draw in a 4x coordinate system, as Canva's do


def _reader(im: Image.Image) -> ImageReader:
    b = io.BytesIO()
    im.save(b, "PNG")
    b.seek(0)
    return ImageReader(b)


def photo(seed: int, size=(300, 420)) -> ImageReader:
    rng = np.random.default_rng(seed)
    base = np.linspace(30, 90, size[1])[:, None, None] * np.array([0.6, 0.8, 1.0])
    a = (base + rng.normal(0, 12, (size[1], size[0], 3))).clip(0, 255).astype(np.uint8)
    return _reader(Image.fromarray(a, "RGB"))


def battle_map(seed: int, cells=(14, 10)) -> ImageReader:
    w, h = cells[0] * 40, cells[1] * 40
    im = Image.new("RGB", (w, h), (98, 120, 70))
    d = ImageDraw.Draw(im)
    rng = np.random.default_rng(seed)
    d.rectangle([80, 80, w - 120, h - 80], fill=(120, 80, 50), outline=(60, 30, 20), width=6)
    for _ in range(25):
        x, y = rng.integers(90, w - 130), rng.integers(90, h - 90)
        d.ellipse([x, y, x + 18, y + 18], fill=(200, 170, 80))
    for x in range(0, w, 40):
        d.line([x, 0, x, h], fill=(70, 90, 50))
    for y in range(0, h, 40):
        d.line([0, y, w, y], fill=(70, 90, 50))
    # rounded corners via alpha, like Canva's map frames (still a solid rectangle)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius=24, fill=255)
    im.putalpha(mask)
    return _reader(im)


def portrait() -> ImageReader:
    im = Image.new("RGBA", (300, 420), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse([90, 40, 210, 170], fill=(230, 200, 170, 255))
    d.polygon([(60, 420), (150, 170), (240, 420)], fill=(60, 110, 140, 255))
    return _reader(im)


def panel() -> ImageReader:
    return _reader(Image.new("RGBA", (900, 300), (40, 48, 56, 215)))


def group(c: canvas.Canvas, name: str, draw) -> None:
    """Draw inside a Form XObject whose own coordinates are 4x the page's."""
    c.beginForm(name, 0, 0, W * SCALE, H * SCALE)
    draw(c)
    c.endForm()
    c.saveState()
    c.scale(1 / SCALE, 1 / SCALE)
    c.doForm(name)
    c.restoreState()


def clipped_image(c: canvas.Canvas, img: ImageReader, visible, overscan: float = 1.4, mask=None) -> None:
    """Place an image larger than its visible frame and crop it with a clipping path (group coordinates)."""
    x, y, w, h = (v * SCALE for v in visible)
    c.saveState()
    p = c.beginPath()
    p.rect(x, y, w, h)
    c.clipPath(p, stroke=0, fill=0)
    ow, oh = w * overscan, h * overscan
    c.drawImage(img, x - (ow - w) / 2, y - (oh - h) / 2, ow, oh, mask=mask)
    c.restoreState()


def text(c: canvas.Canvas, x: float, y: float, lines: list[str], size: float, font: str = "Times-Roman", lead=1.45):
    c.setFont(font, size)
    for i, ln in enumerate(lines):
        c.drawString(x, y - i * size * lead, ln)


def build() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)

    # page 1: a background photo, a framed village map with printed labels, an NPC cut-out, a text panel
    group(c, "p1bg", lambda c: clipped_image(c, photo(1, (360, 300)), (0, 0, W, H), overscan=1.8))
    group(c, "p1art", lambda c: (clipped_image(c, battle_map(2, (16, 11)), (290, 520, 250, 175), overscan=1.0, mask="auto"),
                                  clipped_image(c, portrait(), (380, 60, 150, 210), overscan=1.0, mask="auto"),
                                  clipped_image(c, panel(), (60, 120, 300, 130), overscan=1.0, mask="auto")))
    c.setFillColorRGB(1, 1, 1)
    text(c, 60, 790, ["The Haunting of Gorse End"], 16, "Times-Bold")
    text(c, 300, 600, ["Mill"], 5, "Times-Bold")
    text(c, 420, 640, ["Old Well"], 5, "Times-Bold")
    text(c, 60, 760, [
        "You are monster hunters summoned by the reeve of Gorse End, a hamlet of",
        "fourteen houses at the edge of the fen. Lights move on the water at night",
        "and two shepherds have not come home. The reeve meets you at the mill.",
    ], 6.3)
    text(c, 70, 230, ["Reeve Aldous: Thank the stars you came. Something walks the", "fen after dark and I fear for the children."], 6.3, "Times-Italic")
    text(c, 60, 470, ["Meeting the Reeve"], 9.5, "Times-Bold")
    text(c, 60, 450, [
        "GM Note: Aldous knows more than he says. A Medium DC Insight check shows he",
        "is hiding something about the old well.",
    ], 5.6, "Times-Bold")
    c.showPage()

    # page 2: different background, a page-wide panel rectangle holding two read-aloud boxes and a GM note,
    # a second map, and a dark text panel
    group(c, "p2bg", lambda c: clipped_image(c, photo(3, (280, 400)), (0, 0, W, H), overscan=1.6))
    c.setFillColorRGB(0.12, 0.14, 0.16)
    c.rect(40, 300, W - 80, 500, stroke=0, fill=1)               # the page-wide panel behind everything
    c.setFillColorRGB(0.25, 0.28, 0.3)
    c.rect(55, 690, W - 110, 70, stroke=0, fill=1)               # read-aloud box
    c.rect(55, 560, W - 110, 40, stroke=0, fill=1)               # GM note box
    c.setFillColorRGB(1, 1, 1)
    text(c, 60, 812, ["The Sunken Well"], 15.5, "Times-Bold")
    text(c, 62, 745, [
        "The well is older than the village. Moss chokes its stones and the rope has",
        "been cut clean through. From far below comes the slow drip of water and a",
        "sound like someone breathing.",
    ], 6.6)
    text(c, 62, 588, ["GM Note: If the players climb down, continue below."], 5.6, "Times-Bold")
    text(c, 60, 530, ["Down the Well"], 9.4, "Times-Bold")
    text(c, 60, 510, [
        "At the bottom, 3 giant rats nest among the bones of lost sheep. They attack",
        "anyone who lands in the water.",
    ], 6.3)
    group(c, "p2art", lambda c: (clipped_image(c, battle_map(4, (10, 14)), (330, 60, 200, 230), overscan=1.0, mask="auto"),
                                  clipped_image(c, panel(), (50, 80, 250, 90), overscan=1.0, mask="auto")))
    c.setFillColorRGB(1, 1, 1)
    text(c, 60, 150, ["Minimum Player Knowledge: the players should understand that the", "lights are not ghosts."], 6.3)
    c.showPage()
    c.save()
    return buf.getvalue()


if __name__ == "__main__":
    import sys
    open(sys.argv[1] if len(sys.argv) > 1 else "canva_like.pdf", "wb").write(build())
