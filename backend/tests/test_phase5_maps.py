"""Phase 5: maps — listing, pins, party marker, grid, crop/rotate, uploads, room-pin tray."""
import io
import time

import pytest
from PIL import Image
from make_adventure_pdf import build


@pytest.fixture
def adv(client):
    aid = client.post("/api/adventures", content=build(), headers={"x-filename": "sunken_chapel.pdf"}).json()["id"]
    for _ in range(300):
        if next(a for a in client.get("/api/adventures").json() if a["id"] == aid)["status"] == "ready":
            return aid
        time.sleep(0.1)
    raise AssertionError("not ready")


def tool(client, tool_name, **p):
    r = client.post(f"/api/tools/{tool_name}", json=p)
    assert r.status_code == 200, r.text
    return r.json()["group_id"]


def mstate(client, mid):
    return client.get("/api/state").json()["maps"].get(mid, {})


def test_pins_party_grid_and_undo(client, adv):
    maps = client.get("/api/maps").json()
    assert len(maps) == 1 and maps[0]["page"] == 4
    mid = maps[0]["id"]
    img = client.get(f"/api/maps/{mid}/image")
    assert img.status_code == 200 and img.content[:4] == b"\x89PNG"
    # no Claude reading → a tray of the 3 keyed rooms, linked, to drag into place
    assert client.post(f"/api/maps/{mid}/autopin").json()["pins"] == 3
    pins = mstate(client, mid)["pins"]
    nave = next(p for p in pins.values() if p["label"].startswith("1."))
    assert nave["node_id"] and nave["x"] == 3.0
    tool(client, "pin_map", map_id=mid, pin_id=nave["id"], x=22.5, y=31)            # drag into place
    tool(client, "pin_map", map_id=mid, x=60, y=70, label="Pit trap", kind="trap", color="#e4572e")
    pins = mstate(client, mid)["pins"]
    assert pins[nave["id"]]["x"] == 22.5 and any(p["kind"] == "trap" for p in pins.values())
    tool(client, "undo")                                                             # the trap
    assert not any(p["kind"] == "trap" for p in mstate(client, mid)["pins"].values())
    tool(client, "update_map", map_id=mid, grid_on=True, grid_size=4.5, grid_feet=5, party_x=50, party_y=50)
    m = mstate(client, mid)
    assert m["grid"]["on"] and m["grid"]["size"] == 4.5 and m["party"] == {"x": 50, "y": 50}
    tool(client, "remove_pin", map_id=mid, pin_id=nave["id"])
    assert nave["id"] not in mstate(client, mid)["pins"]


def test_crop_rotate_keeps_original(client, adv):
    mid = client.get("/api/maps").json()[0]["id"]
    w0, h0 = Image.open(io.BytesIO(client.get(f"/api/maps/{mid}/image").content)).size
    assert client.post(f"/api/maps/{mid}/edit", json={"crop": [0, 0, 50, 50]}).json()["ok"]
    w1, h1 = Image.open(io.BytesIO(client.get(f"/api/maps/{mid}/image").content)).size
    assert abs(w1 - w0 / 2) <= 2 and abs(h1 - h0 / 2) <= 2
    client.post(f"/api/maps/{mid}/edit", json={"rotate": 90})
    w2, h2 = Image.open(io.BytesIO(client.get(f"/api/maps/{mid}/image").content)).size
    assert (w2, h2) == (h1, w1)
    client.post("/api/tools/undo", json={})
    client.post("/api/tools/undo", json={})
    assert Image.open(io.BytesIO(client.get(f"/api/maps/{mid}/image").content)).size == (w0, h0)


def test_upload_custom_map(client):
    b = io.BytesIO()
    Image.new("RGB", (400, 300), (200, 180, 150)).save(b, "PNG")
    r = client.post("/api/maps", content=b.getvalue(), headers={"x-title": "Saltmere Town"}).json()
    assert r["ok"]
    m = next(x for x in client.get("/api/maps").json() if x["id"] == r["id"])
    assert m["title"] == "Saltmere Town" and client.get(f"/api/maps/{r['id']}/image").status_code == 200
    assert client.post("/api/maps", content=b"not an image").status_code == 400


def test_named_map_labels_link_to_places():
    from app.maps import pins_from_areas
    places = [(10, "The Tavern"), (11, "The Residential Area"), (12, "The Northern Farm"), (13, "Inside of the Chapel")]
    pins = pins_from_areas("m", [{"label": "The Tavern", "name": "", "x": 50, "y": 40},
                                 {"label": "The Residential Area", "name": "", "x": 20, "y": 60},
                                 {"label": "The Northern Barn", "name": "", "x": 80, "y": 10}], {}, places)
    assert [p["node_id"] for p in pins] == [10, 11, None]        # a barn isn't the farm: no guess


def test_player_screen_choice_is_undoable(client):
    t = lambda n, **p: client.post(f"/api/tools/{n}", json=p)  # noqa: E731
    t("player_screen", map_id="u1")
    st = client.get("/api/state").json()["player_screen"]
    assert st["map"] == "u1" and st["follow"] is False
    t("player_screen", blank=True)
    assert client.get("/api/state").json()["player_screen"]["blank"] is True
    t("undo")
    assert client.get("/api/state").json()["player_screen"]["blank"] is False
    t("player_screen", follow=True)
    assert client.get("/api/state").json()["player_screen"]["follow"] is True
