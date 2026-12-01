"""Snapshot the 5e SRD (CC-BY-4.0, via the open dnd5eapi.co API) into app/srd/data/<version>/<kind>.json.gz.

Run once by maintainers; the snapshot is committed so the app works offline.

    python scripts/fetch_srd.py            # both rules versions
"""
from __future__ import annotations

import asyncio
import gzip
import json
import sys
from pathlib import Path

import httpx

BASE = "https://www.dnd5eapi.co"
OUT = Path(__file__).resolve().parents[1] / "app" / "srd" / "data"
KINDS = ["conditions", "damage-types", "rules", "spells", "monsters", "magic-items", "equipment"]


async def fetch_kind(client: httpx.AsyncClient, version: str, kind: str, sem: asyncio.Semaphore) -> list[dict]:
    r = await client.get(f"{BASE}/api/{version}/{kind}")
    if r.status_code != 200:
        return []
    refs = r.json().get("results", [])

    async def one(ref):
        async with sem:
            for attempt in range(4):
                try:
                    rr = await client.get(BASE + ref["url"])
                    if rr.status_code == 200:
                        return rr.json()
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(1 + attempt)
            print("  failed", ref["url"], file=sys.stderr)
            return None

    items = await asyncio.gather(*(one(x) for x in refs))
    return [i for i in items if i]


async def main(versions: list[str]) -> None:
    sem = asyncio.Semaphore(12)
    async with httpx.AsyncClient(timeout=30) as client:
        for v in versions:
            (OUT / v).mkdir(parents=True, exist_ok=True)
            for kind in KINDS:
                items = await fetch_kind(client, v, kind, sem)
                if not items:
                    print(f"{v}/{kind}: none")
                    continue
                items.sort(key=lambda x: x.get("index", ""))
                data = json.dumps(items, separators=(",", ":"), ensure_ascii=False).encode()
                (OUT / v / f"{kind}.json.gz").write_bytes(gzip.compress(data, 9, mtime=0))
                print(f"{v}/{kind}: {len(items)} items, {len(data) // 1024} KB")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or ["2014", "2024"]))
