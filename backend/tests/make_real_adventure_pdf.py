"""A test adventure laid out like real published books (all text original):
two columns, a parchment background image on every page, running header/footer, a cover illustration,
a map nested inside a Form XObject, a map split into two tiles, and a vector (line-drawn) map.
"""
from __future__ import annotations

import io
import textwrap

import numpy as np
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

W, H = letter
COL_W = 250
LEFT_X, RIGHT_X = 50, 312


def _png(im: Image.Image) -> ImageReader:
    b = io.BytesIO()
    im.save(b, "PNG")
    b.seek(0)
    return ImageReader(b)


def parchment() -> ImageReader:
    rng = np.random.default_rng(1)
    a = (np.array([236, 226, 200]) + rng.normal(0, 6, (330, 255, 3))).clip(0, 255).astype(np.uint8)
    return _png(Image.fromarray(a))


def art(seed: int, w=600, h=800) -> Image.Image:
    rng = np.random.default_rng(seed)
    im = Image.new("RGB", (w, h), (40, 60, 90))
    d = ImageDraw.Draw(im)
    for _ in range(60):
        x, y = rng.integers(0, w), rng.integers(0, h)
        d.ellipse([x, y, x + rng.integers(20, 120), y + rng.integers(20, 120)], fill=tuple(int(v) for v in rng.integers(0, 255, 3)))
    return im


def map_image(w=900, h=700, rooms=((100, 100), (450, 100), (450, 400))) -> Image.Image:
    im = Image.new("RGB", (w, h), (225, 215, 190))
    d = ImageDraw.Draw(im)
    for i, (x, y) in enumerate(rooms, start=1):
        d.rectangle([x, y, x + 250, y + 200], outline=(60, 40, 20), width=6)
        d.text((x + 115, y + 90), str(i), fill=(150, 20, 20))
    return im


class Book:
    def __init__(self):
        self.buf = io.BytesIO()
        self.c = canvas.Canvas(self.buf, pagesize=letter)
        self.bg = parchment()
        self.page = 1
        self.col = 0
        self.y = H - 110

    def furniture(self, title="THE DROWNED BELL"):
        c = self.c
        c.drawImage(self.bg, 0, 0, width=W, height=H)
        c.setFillColorRGB(0.35, 0.2, 0.1)
        c.setFont("Times-Roman", 8)
        c.drawString(50, H - 30, title)
        c.drawRightString(W - 50, 30, str(self.page))
        c.setFillColorRGB(0, 0, 0)

    def new_page(self, furniture=True):
        if self.page > 1 or furniture is False:
            pass
        self.c.showPage()
        self.page += 1
        if furniture:
            self.furniture()
        self.col, self.y = 0, H - 110

    def x(self):
        return LEFT_X if self.col == 0 else RIGHT_X

    def _need(self, h):
        if self.y - h < 60:
            if self.col == 0:
                self.col, self.y = 1, self.top
            else:
                self.new_page()
                self.top = H - 110

    def heading_full(self, text, size=22):
        self.c.setFont("Times-Bold", size)
        self.c.drawString(LEFT_X, self.y, text)
        self.y -= size + 14
        self.top = self.y

    def heading(self, text, size=13, font="Times-Bold"):
        self._need(size + 30)
        self.c.setFont(font, size)
        self.c.drawString(self.x(), self.y, text)
        self.y -= size + 6

    def para(self, text, size=9.5):
        lines = textwrap.wrap(text, 58)
        for ln in lines:
            self._need(12)
            self.c.setFont("Times-Roman", size)
            self.c.drawString(self.x(), self.y, ln)
            self.y -= 12
        self.y -= 6

    def boxed(self, text):
        lines = textwrap.wrap(text, 54)
        h = 12 * len(lines) + 10
        self._need(h + 10)
        self.c.setFillColorRGB(0.85, 0.8, 0.68)
        self.c.rect(self.x() - 4, self.y - h + 12, COL_W, h, fill=1, stroke=0)
        self.c.setFillColorRGB(0, 0, 0)
        self.c.setFont("Times-Italic", 9.5)
        for ln in lines:
            self.c.drawString(self.x() + 4, self.y, ln)
            self.y -= 12
        self.y -= 14


def build() -> bytes:
    b = Book()
    c = b.c
    # page 1: cover (full-bleed illustration + title)
    c.drawImage(_png(art(7)), 0, 0, width=W, height=H)
    c.setFillColorRGB(1, 1, 1)
    c.setFont("Times-Bold", 40)
    c.drawString(60, H - 120, "The Drowned Bell")
    c.setFont("Times-Roman", 14)
    c.drawString(60, H - 150, "An adventure for characters of 3rd level")
    # page 2: introduction, two columns
    b.new_page()
    b.heading_full("Chapter 1: Saltmere")
    b.para("Saltmere is a grey fishing town of nets and gulls on the edge of the Tidewater Reef. Ever since the chapel "
           "bell fell silent, boats have not come home, and the townsfolk whisper that the drowned god is waking.")
    b.heading("Background", 12)
    for k in range(4):
        b.para(["A century ago the Tidecallers drowned their own chapel to hide the bell that sings to the god below. "
                "The town forgot; the cult did not, and every generation a priestess returns to ring it.",
                "The bell is cracked. Each time it rings the tide rises a little higher, and the reef grows teeth. "
                "Fishermen speak of shapes moving under the boats and of nets that come up cut.",
                "Nobody in Saltmere connects the silence of the bell with the missing boats, except the oldest "
                "netmakers, who remember their grandmothers' warnings and keep them to themselves.",
                "The council would rather pay strangers than admit that the chapel was ever theirs."][k])
    b.heading("Adventure Hooks", 12)
    b.para("Lost Bell. The town council offers 50 gp to anyone who learns why the bell of the Drowned Chapel no longer "
           "rings at low tide.")
    b.para("A Mother's Plea. Old Mag, a toothless fishwife who sells smoked eel by the harbour, swears that robed "
           "Tidecallers carried her daughter out to the chapel three nights ago.")
    b.heading("The Harbourmaster", 12)
    b.para("Captain Ilsa Varn, a one-eyed former smuggler, runs the harbour. She knows the causeway is only safe for "
           "two hours either side of low tide, and she lends her rowing boat to anyone who pays 5 gp.")
    b.para("If the characters ask about the chapel, Ilsa tells them that lights have been seen in the bell tower at "
           "night, though nobody has climbed it in years. She does not mention that she sold the Tidecallers their rope.")
    # page 3: the chapel, rooms with read-aloud
    b.new_page()
    b.heading_full("Chapter 2: The Drowned Chapel")
    b.para("The chapel stands on a tidal island a mile offshore. At low tide a slick causeway of black stone connects "
           "it to the beach. The following locations are keyed to map 2.1.")
    b.heading("1. Flooded Nave")
    b.boxed("Cold seawater laps at rotten pews. Somewhere in the dark something drips in a slow, steady rhythm, and the "
            "smell of salt and rot is overwhelming.")
    b.para("Two sahuagin lurk beneath the water and attack anyone who wades past the third pew. A narrow stair in the "
           "south wall leads down to area 2.")
    b.heading("2. Crypt")
    b.para("Stone coffins line the walls. A drowned acolyte guards the far door, which opens onto area 3.")
    b.para("Treasure. A silver chalice worth 25 gp rests on the central coffin.")
    b.para("Secret Door. A successful DC 15 Wisdom (Perception) check reveals a loose stone that opens a passage back "
           "to area 1.")
    b.heading("3. Bell Tower")
    b.para("Vespera Thorne, a Tidecaller priestess, rings the cracked bell beneath the waves to call her god. She "
           "parleys if the party bows to the bell, and flees into the sea when reduced to half her hit points.")
    # page 4: map inside a Form XObject, with caption
    b.new_page()
    c.beginForm("chapelmap")
    c.drawImage(_png(map_image()), 60, 160, width=W - 120, height=(W - 120) * 7 / 9)
    c.endForm()
    c.doForm("chapelmap")
    c.setFont("Times-Italic", 9)
    c.drawString(60, 140, "Map 2.1: The Drowned Chapel")
    # page 5: map in two tiles
    b.new_page()
    full = map_image(w=1200, h=700, rooms=((80, 120), (430, 120), (780, 120), (430, 420)))
    c.drawImage(_png(full.crop((0, 0, 600, 700))), 60, 200, width=(W - 120) / 2, height=440)
    c.drawImage(_png(full.crop((600, 0, 1200, 700))), 60 + (W - 120) / 2, 200, width=(W - 120) / 2, height=440)
    c.setFont("Times-Italic", 9)
    c.drawString(60, 180, "Map 2.2: The Reef Caves")
    # page 6: vector map (lines only)
    b.new_page()
    c.setStrokeColorRGB(0.25, 0.15, 0.05)
    c.setLineWidth(3)
    for i, (x, y) in enumerate([(100, 450), (300, 450), (300, 250), (100, 250)], start=1):
        c.rect(x, y, 170, 150)
        c.setFont("Times-Bold", 14)
        c.drawString(x + 80, y + 70, str(i))
    for k in range(40):
        c.line(80 + k * 11, 200, 80 + k * 11, 210)
    c.setFont("Times-Italic", 9)
    c.drawString(60, 170, "Map 3.1: The Bell Tower Levels")
    # page 7: appendix stat block in a column
    b.new_page()
    b.heading_full("Appendix A: Creatures")
    b.heading("Drowned Acolyte", 12)
    for ln in ["Medium undead, neutral evil", "Armor Class 12", "Hit Points 22 (5d8)", "Speed 30 ft., swim 30 ft.",
               "STR DEX CON INT WIS CHA", "12 (+1) 14 (+2) 11 (+0) 8 (-1) 10 (+0) 6 (-2)", "Challenge 1 (200 XP)",
               "Grasping Hands. Melee Weapon Attack: +3 to hit, reach 5 ft. Hit: 6 (1d8 + 2) bludgeoning damage."]:
        b.c.setFont("Times-Roman", 9.5)
        b.c.drawString(b.x(), b.y, ln[:60])
        b.y -= 12
    c.showPage()
    c.save()
    return b.buf.getvalue()


if __name__ == "__main__":
    import sys
    open(sys.argv[1] if len(sys.argv) > 1 else "drowned_bell.pdf", "wb").write(build())
