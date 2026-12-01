"""Instant generators: names, taverns, shops, loot, rumours, NPCs, weather. Offline tables (SRD items for
shops and loot), optionally rewritten by Claude to fit where the party is."""
from __future__ import annotations

import json
import random
from typing import TYPE_CHECKING

from . import srd

if TYPE_CHECKING:
    from .core import Copilot

NAMES = {
    "human": (["Aldous", "Bryn", "Cass", "Doran", "Edda", "Fenn", "Garrick", "Hale", "Ines", "Jory", "Kestrel", "Lisbet",
               "Marten", "Nell", "Osric", "Perrin", "Quill", "Rosalind", "Silas", "Tamsin", "Ulric", "Vera", "Wynn", "Yara"],
              ["Ashdown", "Blackwood", "Coldwater", "Dunmore", "Fairweather", "Greaves", "Hollis", "Marsh", "Penrose",
               "Redfern", "Stroud", "Thorne", "Underhill", "Westbrook"]),
    "dwarf": (["Bardin", "Dagna", "Eldrin", "Gunnora", "Hilda", "Korrin", "Morgran", "Rurik", "Thora", "Vondal"],
              ["Anvilbrow", "Coppervein", "Deepdelver", "Flintfist", "Ironhelm", "Stonemantle"]),
    "elf": (["Aelar", "Caelynn", "Erevan", "Faelyn", "Ilyana", "Lucan", "Mialee", "Naivara", "Soveliss", "Thia"],
            ["Amakiir", "Galanodel", "Holimion", "Liadon", "Meliamne", "Nailo", "Siannodel"]),
    "halfling": (["Andry", "Bree", "Callie", "Eldon", "Kithri", "Lyle", "Merric", "Pip", "Seraphina", "Wellby"],
                 ["Brushgather", "Goodbarrel", "Greenbottle", "Tealeaf", "Thorngage", "Underbough"]),
    "orc": (["Dench", "Gell", "Holg", "Imsh", "Krusk", "Mhurren", "Ront", "Shautha", "Thokk", "Yevelda"], ["", ""]),
    "gnome": (["Alston", "Bimpnottin", "Carlin", "Ellyjobell", "Nissa", "Orryn", "Roywyn", "Zook"],
              ["Beren", "Daergel", "Folkor", "Garrick", "Nackle", "Scheppen", "Turen"]),
    "tiefling": (["Akmenos", "Criella", "Damakos", "Kallista", "Leucis", "Mordai", "Orianna", "Skamos", "Hope", "Torment"], ["", ""]),
}
QUIRKS = ["hums tunelessly when nervous", "never makes eye contact", "collects teeth", "speaks in the third person",
          "laughs at their own jokes before the punchline", "always eating something", "constantly polishes a ring",
          "quotes an obscure poet", "flinches at loud noises", "keeps a pet rat in a pocket", "whispers everything",
          "overly formal manners", "taps the table to count", "distrusts anyone wearing blue", "smells strongly of fish"]
WANTS = ["to pay off a gambling debt", "revenge on a former partner", "to get out of this town", "a missing sibling found",
         "respect from the town council", "to protect a secret lover", "an heirloom stolen back", "a quiet life"]
VOICES = ["gravelly and slow", "quick and breathless", "sing-song", "nasal and precise", "booming", "soft, with a lisp"]
TAVERN_A = ["Drowned", "Salty", "Gilded", "Rusty", "Wandering", "Prancing", "Sleeping", "Crooked", "Laughing", "Silver"]
TAVERN_B = ["Gull", "Anchor", "Lantern", "Kraken", "Stag", "Barrel", "Mermaid", "Tankard", "Wyrm", "Bell"]
TAVERN_FEEL = ["smoky and cramped, with fishing nets hung from the beams", "bright and loud, a bard murdering a ballad",
               "half-empty and suspicious of strangers", "warm, with a fire and a sleeping dog", "sticky floors and a card game going bad"]
RUMORS = ["someone has been buying all the lamp oil in town", "the old well whispers at night", "a ship came in with no crew",
          "the mayor's daughter has been seen at the docks after dark", "wolves won't go near the north road any more",
          "a stranger paid for drinks with very old coins", "the temple bell rang by itself last week"]
WEATHER = ["clear and cold", "thick sea fog until noon", "steady drizzle", "gusting wind and rain squalls", "muggy and still",
           "a thunderstorm rolling in by evening", "light snow"]
SHOP_KINDS = {"general": ["Adventuring Gear", "Tools"], "blacksmith": ["Weapon", "Armor"], "alchemist": ["Adventuring Gear"],
              "magic": []}


def _name(rng: random.Random, culture: str | None = None) -> str:
    c = culture if culture in NAMES else rng.choice(list(NAMES))
    first, last = NAMES[c]
    return (rng.choice(first) + " " + rng.choice(last)).strip()


def _items(kind: str, version: str) -> list[dict]:
    from sqlalchemy import text

    from .db import engine
    with engine().connect() as c:
        rows = c.execute(text("SELECT name, data, body FROM srd_entries WHERE kind=:k AND version=:v"), {"k": kind, "v": version}).all()
    return [{"name": r.name, "data": json.loads(r.data), "body": r.body} for r in rows]


def offline(kind: str, opts: dict, version: str, seed: int | None = None) -> dict:
    rng = random.Random(seed)
    if kind == "name":
        return {"title": "Names", "items": [_name(rng, opts.get("culture")) for _ in range(6)]}
    if kind == "npc":
        return {"title": _name(rng, opts.get("culture")), "items": [f"Quirk: {rng.choice(QUIRKS)}", f"Wants: {rng.choice(WANTS)}",
                                                                   f"Voice: {rng.choice(VOICES)}"]}
    if kind == "tavern":
        return {"title": f"The {rng.choice(TAVERN_A)} {rng.choice(TAVERN_B)}",
                "items": [rng.choice(TAVERN_FEEL).capitalize() + ".", f"Keeper: {_name(rng)}, who {rng.choice(QUIRKS)}.",
                          f"Rumour on the air: {rng.choice(RUMORS)}.", f"Ale 4 cp, a hot meal 3 sp, a room 5 sp."]}
    if kind == "shop":
        sk = opts.get("shop", "general")
        if sk == "magic":
            pool = [i for i in _items("magic_item", version) if i["data"].get("rarity", "").lower() in ("common", "uncommon")]
            stock = rng.sample(pool, min(6, len(pool)))
            price = {"common": "50–100 gp", "uncommon": "101–500 gp"}
            lines = [f"{i['name']} ({i['data'].get('rarity', '').lower()}, {price.get(i['data'].get('rarity', '').lower(), 'ask')})" for i in stock]
        else:
            cats = SHOP_KINDS.get(sk, [])
            pool = [i for i in _items("equipment", version) if not cats or i["data"].get("category") in cats]
            stock = rng.sample(pool, min(8, len(pool)))
            lines = [f"{i['name']}: {i['body'].split('Cost ')[1].split('.')[0] if 'Cost ' in i['body'] else 'ask'}" for i in stock]
        owner = _name(rng).split()
        return {"title": f"{owner[-1]}'s {sk.title()} Shop", "items": lines,
                "source": "Prices from SRD (CC-BY-4.0)"}
    if kind == "loot":
        tier = int(opts.get("cr", 2))
        coins = {0: (2, 6, "sp"), 1: (3, 12, "gp"), 2: (10, 40, "gp"), 3: (40, 150, "gp")}[min(3, tier // 4)]
        lines = [f"{rng.randint(coins[0], coins[1])} {coins[2]}"]
        rar = ["common"] if tier < 5 else ["common", "uncommon"] if tier < 11 else ["uncommon", "rare"]
        pool = [i for i in _items("magic_item", version) if i["data"].get("rarity", "").lower() in rar]
        if pool and rng.random() < 0.6:
            lines.append(rng.choice(pool)["name"])
        lines.append(rng.choice(["a silver locket (25 gp)", "a bag of pearls (3 × 10 gp)", "an ivory comb (15 gp)",
                                 "a jade frog figurine (40 gp)", "a map scrap with an X", "a letter sealed with black wax"]))
        return {"title": f"Treasure (CR {tier})", "items": lines, "source": "Magic items from SRD (CC-BY-4.0)"}
    if kind == "rumor":
        return {"title": "Rumours", "items": rng.sample(RUMORS, 3)}
    if kind == "weather":
        return {"title": "Weather", "items": [rng.choice(WEATHER).capitalize()]}
    raise ValueError(f"Unknown generator {kind}")


async def with_claude(cp: "Copilot", kind: str, opts: dict, base: dict, client=None) -> dict:
    import anthropic

    from .config import env
    client = client or anthropic.AsyncAnthropic(api_key=env.anthropic_api_key, timeout=30, max_retries=1)
    model = cp.settings()["llm_live_model"]
    st = cp.log.state
    ctx = {"campaign": st["campaign"]["name"], "where": st.get("adventure", {}).get("scene_title") or st.get("location"),
           "recent_table_talk": [ln["text"] for ln in cp.recent_lines(8)], "request": kind, "options": opts, "draft": base}
    msg = await client.messages.create(
        model=model, max_tokens=1500, output_config={"effort": "low", "format": {"type": "json_schema", "schema": {
            "type": "object", "additionalProperties": False, "required": ["title", "items"],
            "properties": {"title": {"type": "string"}, "items": {"type": "array", "items": {"type": "string"}}}}}},
        system="You help a Dungeon Master improvise at the table. Rewrite the draft so it fits the place and the "
               "campaign: same kind of content, concise, flavourful, no more than 8 items, each under 30 words. Keep "
               "SRD prices as given.",
        messages=[{"role": "user", "content": json.dumps(ctx, default=str)}])
    cp.record_llm_usage(model, msg.usage, f"generate {kind}")
    out = json.loads(next(b.text for b in msg.content if b.type == "text"))
    return {**out, "source": "Claude, from the offline draft"}
