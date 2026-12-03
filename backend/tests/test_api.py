"""End-to-end through the HTTP API (the same calls the UI makes)."""
import time


def test_bootstrap_has_seed_campaign(client):
    b = client.get("/api/bootstrap").json()
    assert "demo" in b["state"]["campaign"]["name"]
    assert {"dm", "marcus", "priya", "sam"} <= set(b["state"]["people"])
    assert "strahd" not in b["state"]["vocab"] and "saltmere" in b["state"]["vocab"]
    assert b["status"]["stt_provider"] == "whisper" and b["status"]["stt_ready"]  # no Deepgram key → free local Whisper


def test_fix_a_name_and_it_sticks(client):
    line = client.post("/api/dev/say", json={"text": "We follow Strad into the crypt", "person": "Priya"}).json()
    assert line["speaker_id"] == "priya"
    r = client.post("/api/tools/edit_line_text", json={"line_id": line["id"], "text": "We follow Strahd into the crypt"})
    assert r.status_code == 200
    st = client.get("/api/state").json()
    assert "strahd" in st["vocab"] and st["replacements"]["strad"] == "Strahd"
    # the next time the STT mishears it, the line is fixed automatically
    line2 = client.post("/api/dev/say", json={"text": "Strad smiles"}).json()
    assert line2["text"] == "Strahd smiles" and line2["raw_text"] == "Strad smiles"
    # one undo reverts the whole correction (text + vocabulary + auto-fix)
    client.post("/api/tools/undo", json={})
    st = client.get("/api/state").json()
    assert "strahd" not in st["vocab"] and "strad" not in st["replacements"]
    lines = client.get("/api/transcript").json()
    assert next(x for x in lines if x["id"] == line["id"])["text"] == "We follow Strad into the crypt"


def test_relabel_voice_scope(client):
    ids = [client.post("/api/dev/say", json={"text": f"line {i}", "channel": "room:a", "diar_label": 2}).json()["id"]
           for i in range(3)]
    client.post("/api/tools/set_line_speaker", json={"line_id": ids[0], "person": "Marcus", "scope": "voice"})
    lines = {x["id"]: x for x in client.get("/api/transcript").json()}
    assert all(lines[i]["speaker_id"] == "marcus" for i in ids)


def test_command_offline_fallbacks(client):
    client.post("/api/tools/add_vocab", json={"terms": ["Grung"]})
    r = client.post("/api/command", json={"text": "undo that"}).json()
    assert r["ok"] and "grung" not in client.get("/api/state").json()["vocab"]
    r = client.post("/api/command", json={"text": "note: Vespera lied about the key"}).json()
    assert r["ok"] and client.get("/api/state").json()["notes"][-1]["text"] == "Vespera lied about the key"
    r = client.post("/api/command", json={"text": "summarise last session for me"}).json()
    assert not r["ok"] and "ANTHROPIC_API_KEY" in r["message"]


def test_tool_errors_are_400(client):
    r = client.post("/api/tools/set_line_speaker", json={"line_id": 99999, "person": "Marcus"})
    assert r.status_code == 400 and "not found" in r.json()["error"]


def test_settings_and_privacy(client):
    s = client.put("/api/settings", json={"stt_provider": "whisper"}).json()
    assert s["stt_provider"] == "whisper"
    assert client.put("/api/settings", json={"nope": 1}).status_code == 400
    p = client.get("/api/privacy").json()
    assert not p[0]["leaves_laptop"]  # whisper is local


def test_audio_websocket_with_mock_stt(client):
    import numpy as np

    from app.stt.mock import SCRIPT
    client.put("/api/settings", json={"stt_provider": "mock", "speech_hangover_s": 0.2})
    SCRIPT.clear()
    SCRIPT.append((0, "Roll for initiative"))
    tone = (np.sin(np.arange(1600) / 16000 * 2 * np.pi * 220) * 8000).astype(np.int16).tobytes()
    quiet = bytes(3200)
    with client.websocket_connect("/ws/audio?channel=laptop&label=Laptop") as ws:
        for _ in range(8):
            ws.send_bytes(tone)
        for _ in range(6):
            ws.send_bytes(quiet)
        deadline = time.time() + 3
        while time.time() < deadline:
            lines = client.get("/api/transcript").json()
            if any(x["text"] == "Roll for initiative" for x in lines):
                break
            time.sleep(0.05)
    line = next(x for x in client.get("/api/transcript").json() if x["text"] == "Roll for initiative")
    assert line["channel"] == "room:laptop" and line["diar_label"] == 0


def test_enroll_without_audio_is_graceful(client):
    r = client.post("/api/people/priya/enroll", content=bytes(3200)).json()
    assert r["ok"] is False


def test_export(client):
    client.post("/api/dev/say", json={"text": "hello"})
    data = client.get("/api/export").json()
    assert data["format"] == "dm-copilot-export/1" and data["transcript"] and data["events"]


def test_phone_page_and_socket(client):
    """The phone page renders valid JS and its socket only accepts the person's token."""
    import re

    from fastapi.testclient import TestClient

    from app.phone import PhoneTokens, build_phone_app
    cp = client.app_state.cp
    tokens = PhoneTokens(cp)
    tok = tokens.issue("sam")
    phone = TestClient(build_phone_app(cp, tokens))
    html = phone.get(f"/phone?t={tok}").text
    assert "Table mic for Sam (Brother Aldric)" in html
    m = re.search(r"const WORKLET = (\".*?\");  //", html, re.S)
    assert m and "registerProcessor" in m.group(1)   # embedded as a JSON string, not a template literal
    assert phone.get("/phone?t=wrong").status_code == 403
    with phone.websocket_connect(f"/ws?t={tok}") as ws:
        ws.send_bytes(bytes(3200))
    assert tokens.issue("sam") != tok and tokens.person(tok) is None  # new QR revokes the old link


def test_push_to_talk_command_and_room_mic_overlap(client):
    import time

    from app.stt.mock import SCRIPT
    client.put("/api/settings", json={"stt_provider": "mock"})
    SCRIPT.clear()
    SCRIPT.append((0, "note: the mayor is lying"))
    r = client.post("/api/command/voice", content=bytes(16000 * 2)).json()
    assert r["ok"] and r["heard"] == "note: the mayor is lying"
    assert client.get("/api/state").json()["notes"][-1]["text"] == "the mayor is lying"
    # the same words reaching the room mic while PTT was held must not be treated as table talk
    cp = client.app_state.cp
    client.post("/api/ptt", json={"paused": False})
    time.sleep(0.05)
    client.post("/api/ptt", json={"paused": True})
    assert cp.in_ptt(time.time(), 1.0) and not cp.in_ptt(time.time() + 60, 1.0)


def test_offline_command_bar_understands_table_phrasing(client):
    def cmd(t):
        return client.post("/api/command", json={"text": t}).json()
    assert cmd("Lia has 5 HP left")["ok"]
    assert cmd("give Lia inspiration")["ok"]
    assert cmd("move the party to the crypt")["ok"]
    st = client.get("/api/state").json()
    assert st["party"]["lia"]["hp"] == 5 and st["party"]["lia"]["inspiration"] and st["location"] == "Crypt"
    assert cmd("Thorin takes 7 fire damage")["message"].startswith("Thorin Ironfist takes 7 fire")
    r = cmd("make it rain frogs")
    assert not r["ok"] and "ANTHROPIC_API_KEY" in r["message"]


def test_bundled_srd_data_is_in_the_repository():
    """Regression: a too-broad .gitignore once excluded the SRD snapshot, so fresh clones couldn't start."""
    import subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    tracked = subprocess.run(["git", "ls-files", "backend/app/srd/data"], cwd=root, capture_output=True, text=True).stdout
    if not (root / ".git").exists():
        return
    assert "2014/monsters.json.gz" in tracked and "2024/spells.json.gz" in tracked


def test_phone_mic_sends_audio_over_plain_https_requests(client):
    """iPhone Safari won't open a WebSocket to a self-signed certificate, so phones post audio chunks."""
    import numpy as np
    from fastapi.testclient import TestClient

    from app.phone import PhoneTokens, build_phone_app
    cp = client.app_state.cp
    tokens = PhoneTokens(cp)
    tok = tokens.issue("marcus")
    with TestClient(build_phone_app(cp, tokens)) as phone:
        assert "Table mic for Marcus" in phone.get(f"/phone?t={tok}").text
        assert cp.status()["phones_seen"]["marcus"] <= 1          # the DM sees "the phone reached this computer"
        chunk = (np.sin(np.arange(4000) / 5) * 8000).astype(np.int16).tobytes()
        r = phone.post(f"/audio?t={tok}", content=chunk)
        assert r.status_code == 200 and r.json()["ok"]
        ch = cp.audio.channels.get("phone:marcus")
        assert ch is not None and ch.samples == 4000 and ch.info.person_id == "marcus"
        assert phone.post("/audio?t=wrong", content=chunk).status_code == 403
        assert tokens.issue("marcus") != tok and phone.post(f"/audio?t={tok}", content=chunk).status_code == 403  # old link expired


def test_a_plugged_in_mic_can_belong_to_one_player(client):
    """No network needed (works behind a VPN): a desk or clip-on mic assigned to Marcus is always Marcus."""
    import asyncio

    import numpy as np
    cp = client.app_state.cp
    with client.websocket_connect("/ws/audio?channel=micM&label=Marcus%20mic&person=marcus") as ws:
        ws.send_bytes((np.sin(np.arange(1600) / 4) * 6000).astype(np.int16).tobytes())
        import time
        for _ in range(50):
            if "room:micM" in cp.audio.channels:
                break
            time.sleep(0.05)
        ch = cp.audio.channels["room:micM"]
        assert ch.info.kind == "personal" and ch.info.person_id == "marcus"
        pid, src, *_ = asyncio.run(cp._resolve_speaker(ch, 1, None, 0.0, 0.1))
        assert (pid, src) == ("marcus", "channel")


def test_phone_certificate_meets_apples_rules(tmp_path):
    """iOS refuses, with no way past, TLS certificates valid > 825 days or without serverAuth: the phone page
    then never loads (a black screen)."""
    import datetime as dt

    from cryptography import x509
    from cryptography.x509.oid import ExtendedKeyUsageOID

    from app.phone import ensure_cert
    crt, _ = ensure_cert(tmp_path, "192.168.1.20")
    c = x509.load_pem_x509_certificate(crt.read_bytes())
    assert (c.not_valid_after_utc - c.not_valid_before_utc) <= dt.timedelta(days=825)
    assert ExtendedKeyUsageOID.SERVER_AUTH in c.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    ips = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.IPAddress)
    assert "192.168.1.20" in [str(i) for i in ips]
    # an old-style certificate on disk is replaced
    (tmp_path / "phone.ip").write_text("192.168.1.20")
    crt2, _ = ensure_cert(tmp_path, "192.168.1.20")
    assert x509.load_pem_x509_certificate(crt2.read_bytes()).serial_number != c.serial_number


def test_phone_address_prefers_wifi_over_a_vpn_tunnel(monkeypatch):
    """Real case: NordVPN on utun6 = 10.100.0.2 owned the default route, Wi-Fi en0 = 10.11.185.121."""
    import app.phone as ph
    monkeypatch.setattr(ph, "_iface_addresses", lambda: {"10.100.0.2": "utun6", "10.11.185.121": "en0", "127.0.0.1": "lo0"})
    monkeypatch.setattr(ph, "_route_ip", lambda t: "10.100.0.2")
    monkeypatch.setattr(ph.shutil if hasattr(ph, "shutil") else __import__("shutil"), "which", lambda n: None)
    assert ph.lan_candidates()[:2] == ["10.11.185.121", "10.100.0.2"]
    assert ph.lan_ip() == "10.11.185.121"


def _fake_mic(cid, kind, noise, level, person=None):
    from types import SimpleNamespace as NS

    import numpy as np
    return NS(info=NS(id=cid, kind=kind, person_id=person), noise=noise, wall_time=lambda t: 1000.0 + t,
              slice=lambda a, b: (np.ones(max(0, b - a)) * level * 32768).astype(np.int16))


def test_one_sentence_heard_by_two_mics_becomes_one_line(client):
    """Laptop + phone both hear Marcus: keep the copy from the mic nearest the speaker. And when the DM speaks,
    Marcus's phone overhears: keep the laptop's copy, not a line credited to Marcus."""
    import asyncio
    cp = client.app_state.cp
    cp.DUP_HOLD_S = 0.0
    got = []

    async def record(item):
        got.append((item["ch"].info.id, item["text"]))
    cp._ingest_heard = record
    laptop = _fake_mic("room:laptop", "room", noise=0.004, level=0.02)
    phone = _fake_mic("phone:marcus", "phone", noise=0.003, level=0.12, person="marcus")

    async def run(items):
        got.clear()
        for it in items:
            cp._hold_for_duplicates(it)
        while cp._held:
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.5)
    base = {"epoch": 1, "label": None, "command": False, "confidence": None}
    # Marcus speaks into his phone; the laptop hears him faintly
    asyncio.run(run([{**base, "ch": laptop, "t0": 10.0, "t1": 13.0, "text": "I search the chest for traps."},
                     {**base, "ch": phone, "t0": 10.2, "t1": 13.1, "text": "I search the chest for traps!"}]))
    assert got == [("phone:marcus", "I search the chest for traps!")]
    # the DM speaks by the laptop; Marcus's phone overhears quietly
    laptop2 = _fake_mic("room:laptop", "room", noise=0.004, level=0.08)
    phone2 = _fake_mic("phone:marcus", "phone", noise=0.003, level=0.006, person="marcus")
    asyncio.run(run([{**base, "ch": laptop2, "t0": 20.0, "t1": 23.0, "text": "The door creaks open onto a dark hall."},
                     {**base, "ch": phone2, "t0": 20.1, "t1": 23.0, "text": "the door creaks open onto a dark hall"}]))
    assert got == [("room:laptop", "The door creaks open onto a dark hall.")]
    # the laptop also caught someone else in the same stretch: those words survive as their own line
    asyncio.run(run([{**base, "ch": laptop, "t0": 30.0, "t1": 36.0,
                      "text": "I search the chest for traps. Careful, it might be cursed you know."},
                     {**base, "ch": phone, "t0": 30.1, "t1": 32.5, "text": "I search the chest for traps."}]))
    assert ("phone:marcus", "I search the chest for traps.") in got
    assert ("room:laptop", "Careful, it might be cursed you know.") in got
