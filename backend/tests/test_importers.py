"""Character importers: native JSON, the fillable PDF sheet, and the best-effort D&D Beyond parser."""
import io
import json

import pytest

from app.importers import DDBImporter, ImportError_, PDFSheet, parse_file

# Synthetic character in D&D Beyond's character-service shape (no real data used).
DDB = {"data": {
    "name": "Mira Quickstep", "baseHitPoints": 13, "bonusHitPoints": None, "overrideHitPoints": None,
    "stats": [{"id": i, "value": v} for i, v in enumerate([8, 15, 14, 10, 12, 13], start=1)],
    "bonusStats": [{"id": i, "value": None} for i in range(1, 7)],
    "overrideStats": [{"id": i, "value": None} for i in range(1, 7)],
    "race": {"fullName": "Lightfoot Halfling", "weightSpeeds": {"normal": {"walk": 25}}},
    "classes": [{"level": 2, "definition": {"name": "Rogue"}, "subclassDefinition": None},
                {"level": 1, "definition": {"name": "Ranger"}, "subclassDefinition": None}],
    "modifiers": {"race": [{"type": "bonus", "subType": "dexterity-score", "value": 2},
                           {"type": "bonus", "subType": "charisma-score", "value": 1}],
                  "class": [{"type": "proficiency", "subType": "dexterity-saving-throws", "value": None},
                            {"type": "expertise", "subType": "stealth", "value": None},
                            {"type": "proficiency", "subType": "stealth", "value": None},
                            {"type": "proficiency", "subType": "perception", "value": None}],
                  "item": [], "feat": [{"type": "resistance", "subType": "poison", "value": None}]},
    "inventory": [{"equipped": True, "definition": {"name": "Studded Leather", "armorClass": 12, "armorTypeId": 1}},
                  {"equipped": False, "definition": {"name": "Shield", "armorClass": 2, "armorTypeId": 4}}],
    "spellSlots": [{"level": 1, "used": 0, "available": 2}, {"level": 2, "used": 0, "available": 0}],
    "pactMagic": [],
    "actions": {"class": [{"name": "Favored Foe", "limitedUse": {"maxUses": 2, "resetType": 2}}]},
}}


def test_ddb_parse():
    s = DDBImporter().parse(DDB)
    assert s["name"] == "Mira Quickstep" and s["abilities"]["dex"] == 17 and s["abilities"]["cha"] == 14
    assert [c["name"] for c in s["classes"]] == ["Rogue", "Ranger"]
    assert s["max_hp"] == 13 + 2 * 3                     # base + CON mod × level
    assert s["ac"] == 12 + 3                              # studded leather + DEX (shield not equipped)
    assert s["saves"] == {"dex": 3 + 2}
    assert s["skills"]["stealth"] == 3 + 2 * 2 and s["skills"]["perception"] == 1 + 2
    assert s["passive_perception"] == 13 and s["spell_slots"] == {"1": 2}
    assert s["resources"] == {"Favored Foe": {"max": 2, "recharge": "long"}} and s["resistances"] == ["poison"]
    assert s["speed"] == "25 ft."


def test_ddb_garbage_is_a_clear_error():
    with pytest.raises(ImportError_, match="wasn't recognised"):
        DDBImporter().parse({"data": {"stats": "nope", "classes": [{}]}})


async def test_ddb_bad_link():
    with pytest.raises(ImportError_, match="doesn't look like"):
        await DDBImporter().fetch("https://example.com/whatever")


def test_native_json_and_detection():
    s = parse_file("x.json", json.dumps({"name": "Bob", "max_hp": 12, "ac": 14}).encode())
    assert s["name"] == "Bob" and s["source"] == "json"
    assert parse_file("ddb.json", json.dumps(DDB).encode())["source"] == "dndbeyond"
    with pytest.raises(ImportError_):
        parse_file("notes.txt", b"hello")


def _fillable_pdf(fields: dict[str, str]) -> bytes:
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    y = 800
    for name, value in fields.items():
        c.acroForm.textfield(name=name, value=value, x=50, y=y, width=200, height=14)
        y -= 18
    c.showPage()
    c.save()
    return buf.getvalue()


def test_pdf_sheet():
    pdf = _fillable_pdf({"CharacterName": "Thorn", "ClassLevel": "Paladin 4", "Race ": "Dragonborn", "HPMax": "36",
                         "AC": "18", "STR": "16", "DEX": "10", "CON": "14", "INT": "8", "WIS": "12", "CHA": "15",
                         "ST Wisdom": "+3", "Perception ": "+1", "Passive": "11", "Initiative": "+0", "SlotsTotal 19": "3"})
    s = PDFSheet().parse(pdf)
    assert s["name"] == "Thorn" and s["classes"] == [{"name": "Paladin", "level": 4}]
    assert s["max_hp"] == 36 and s["ac"] == 18 and s["abilities"]["cha"] == 15 and s["saves"] == {"wis": 3}
    assert s["skills"]["perception"] == 1 and s["passive_perception"] == 11 and s["spell_slots"] == {"1": 3}
    with pytest.raises(ImportError_, match="No form fields"):
        PDFSheet().parse(_fillable_pdf({"Something": "else"}))


def test_import_endpoint_then_save(client):
    r = client.post("/api/characters/parse", content=json.dumps(DDB).encode(), headers={"x-filename": "mira.json",
                                                                                       "content-type": "application/octet-stream"})
    sheet = r.json()["sheet"]
    sheet["player"] = "Priya"
    assert client.post("/api/tools/upsert_character", json=sheet).status_code == 200
    st = client.get("/api/state").json()
    assert "mira" in st["characters"] and st["party"]["mira"]["hp"] == 19
    assert st["people"]["priya"]["character_name"] == "Mira Quickstep"
    bad = client.post("/api/characters/parse", json={"url": "not a link"})
    assert bad.status_code == 400 and "doesn't look like" in bad.json()["error"]
