"""Builds a small, original test adventure PDF with the layout features real adventures use."""
from __future__ import annotations

import io

from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

W, H = letter


def _para(c, text, x, y, size=10, font="Helvetica", width=95, lead=13):
    import textwrap
    c.setFont(font, size)
    for line in textwrap.wrap(text, width):
        c.drawString(x, y, line)
        y -= lead
    return y - 6


def _box(c, text, y):
    import textwrap
    lines = textwrap.wrap(text, 88)
    h = 14 * len(lines) + 14
    c.setFillColorRGB(0.93, 0.9, 0.8)
    c.rect(60, y - h + 10, W - 120, h, fill=1, stroke=0)
    c.setFillColorRGB(0, 0, 0)
    c.setFont("Helvetica-Oblique", 10)
    for ln in lines:
        c.drawString(70, y - 4, ln)
        y -= 14
    return y - 20


def _map_png() -> bytes:
    im = Image.new("RGB", (900, 700), (235, 225, 200))
    d = ImageDraw.Draw(im)
    for i, (x, y) in enumerate([(100, 100), (450, 100), (450, 400)], start=1):
        d.rectangle([x, y, x + 250, y + 200], outline=(60, 40, 20), width=6)
        d.text((x + 115, y + 90), str(i), fill=(150, 20, 20))
    d.line([350, 200, 450, 200], fill=(60, 40, 20), width=10)
    d.line([575, 300, 575, 400], fill=(60, 40, 20), width=10)
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def build() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont("Helvetica-Bold", 30)
    c.drawString(72, H - 200, "The Sunken Chapel")
    _para(c, "A short adventure for three to five characters of 3rd level. The fishing town of Saltmere has lost its bell.", 72, H - 240, 11)
    c.showPage()

    c.setFont("Helvetica-Bold", 20)
    c.drawString(72, H - 72, "Chapter 1: Saltmere")
    y = _para(c, "Saltmere is a grey town of nets and gulls. Ever since the chapel bell fell silent, boats have not returned from the reef.", 72, H - 100)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, y, "Adventure Hooks")
    y = _para(c, "Lost Bell. The town council offers 50 gp to anyone who learns why the drowned chapel bell no longer rings.", 72, y - 20)
    y = _para(c, "A Debt Owed. Old Mag, a toothless fishwife who sells smoked eel, swears the Tidecallers took her son to the chapel.", 72, y)
    c.showPage()

    c.setFont("Helvetica-Bold", 20)
    c.drawString(72, H - 72, "Chapter 2: The Drowned Chapel")
    y = _para(c, "The chapel stands on a tidal island. At low tide a causeway connects it to the shore.", 72, H - 100)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, y, "1. Flooded Nave")
    y = _box(c, "Cold seawater laps at rotten pews. Somewhere in the dark, something drips in a slow, steady rhythm, and the smell of salt and rot is overwhelming.", y - 22)
    y = _para(c, "Two sahuagin lurk beneath the water and attack anyone who wades past the third pew. A narrow stair leads down to area 2.", 72, y)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, y, "2. Crypt")
    y = _para(c, "Stone coffins line the walls. A drowned acolyte guards the far door, which opens onto area 3.", 72, y - 20)
    y = _para(c, "Treasure. A silver chalice worth 25 gp rests on the central coffin.", 72, y)
    y = _para(c, "Secret door. A DC 15 Wisdom (Perception) check reveals a loose stone that opens a passage back to area 1.", 72, y)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, y, "3. Bell Tower")
    y = _para(c, "Vespera Thorne, a Tidecaller priestess, is ringing the cracked bell beneath the waves. She parleys if the party bows.", 72, y - 20)
    c.showPage()

    c.drawImage(ImageReader(io.BytesIO(_map_png())), 60, 150, width=W - 120, height=(W - 120) * 7 / 9)
    c.setFont("Helvetica", 9)
    c.drawString(72, 120, "Map 1: The Drowned Chapel")
    c.showPage()

    c.setFont("Helvetica-Bold", 20)
    c.drawString(72, H - 72, "Appendix: Creatures")
    c.setFont("Helvetica-Bold", 12)
    c.drawString(72, H - 110, "Drowned Acolyte")
    lines = ["Medium undead, neutral evil", "Armor Class 12", "Hit Points 22 (5d8)", "Speed 30 ft., swim 30 ft.",
             "STR DEX CON INT WIS CHA", "12 (+1) 14 (+2) 11 (+0) 8 (-1) 10 (+0) 6 (-2)", "Challenge 1 (200 XP)",
             "Grasping Hands. Melee Weapon Attack: +3 to hit, reach 5 ft. Hit: 6 (1d8 + 2) bludgeoning damage."]
    y = H - 128
    c.setFont("Helvetica", 10)
    for ln in lines:
        c.drawString(72, y, ln)
        y -= 14
    c.showPage()
    c.save()
    return buf.getvalue()


if __name__ == "__main__":
    import sys
    open(sys.argv[1] if len(sys.argv) > 1 else "sunken_chapel.pdf", "wb").write(build())
