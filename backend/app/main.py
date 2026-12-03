"""HTTP/WebSocket API. Bound to localhost: only the DM's laptop can reach it."""
from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import segno
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError

from .audio.pipeline import ChannelInfo
from .command import run_command
from .config import env
from .core import Copilot
from .events.tools import ToolError
from .phone import PhoneTokens, handle_audio_socket, phone_url, serve_phone

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("dmcopilot")
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


class CommandIn(BaseModel):
    text: str


class SayIn(BaseModel):
    text: str
    person: str | None = None
    channel: str = "dev"
    diar_label: int | None = None


class AcceptIn(BaseModel):
    option: int | None = None


class ListeningIn(BaseModel):
    paused: bool


def create_app(db_url: str | None = None, *, phone: bool | None = None) -> FastAPI:
    cp = Copilot(db_url)
    tokens = PhoneTokens(cp)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await cp.start()
        phone_task = await serve_phone(cp, tokens) if (env.phone_enabled if phone is None else phone) else None
        yield
        if phone_task:
            phone_task.cancel()
        await cp.stop()

    app = FastAPI(title="DM Copilot", lifespan=lifespan)
    app.state.cp = cp

    @app.exception_handler(ToolError)
    async def _tool_error(_: Request, e: ToolError):
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    @app.exception_handler(ValidationError)
    async def _validation_error(_: Request, e: ValidationError):
        return JSONResponse({"ok": False, "error": e.errors(include_url=False, include_context=False)}, status_code=422)

    # ---------------------------------------------------------------- state & tools
    @app.get("/api/worklet.js", include_in_schema=False)
    async def worklet():  # single source for the audio worklet (DM browser + phone page)
        return FileResponse(Path(__file__).parent / "static" / "pcm-worklet.js", media_type="application/javascript")

    @app.get("/api/bootstrap")
    async def bootstrap():
        return cp.bootstrap()

    @app.get("/api/state")
    async def state(as_of: datetime | None = None):
        return cp.log.state_at(as_of) if as_of else cp.log.state

    @app.post("/api/tools/{name}")
    async def run_tool(name: str, params: dict | None = None):
        gid = await cp.execute(name, params or {}, actor="dm")
        return {"ok": True, "group_id": gid}

    @app.get("/api/actions")
    async def actions(limit: int = 100):
        return cp.log.groups()[-limit:]

    @app.post("/api/command")
    async def command(body: CommandIn):
        return await run_command(cp, body.text)

    @app.post("/api/ptt")
    async def ptt(body: ListeningIn):
        """Push-to-talk held (paused=False means 'held'): room-mic speech in this window is a command, not table talk."""
        cp.set_ptt(not body.paused)
        return {"ok": True}

    @app.post("/api/command/voice")
    async def command_voice(request: Request):
        from .stt import STTUnavailable
        from .stt.clip import transcribe_clip
        pcm = await request.body()
        if len(pcm) < 16000 * 2 * 0.3:
            return {"ok": False, "message": "Too short: hold the key while you speak."}
        try:
            text, provider = await transcribe_clip(pcm, cp.settings(), [v["term"] for v in cp.log.state["vocab"].values()])
        except STTUnavailable as e:
            return {"ok": False, "message": f"Voice commands need speech-to-text: {e}"}
        except Exception as e:
            return {"ok": False, "message": f"Couldn't transcribe ({type(e).__name__}). Type the command instead."}
        if provider == "deepgram":
            cp.bill_stt(len(pcm) / 2 / 16000)
        if not text:
            return {"ok": False, "message": "Didn't catch that."}
        result = await run_command(cp, text)
        return result | {"heard": text}

    # ---------------------------------------------------------------- listener: suggestions & cards
    @app.post("/api/suggestions/{sid}/accept")
    async def accept(sid: str, body: AcceptIn | None = None):
        return {"ok": True, "group_id": await cp.accept_suggestion(sid, body.option if body else None)}

    @app.post("/api/suggestions/{sid}/dismiss")
    async def dismiss(sid: str):
        return {"ok": True, "group_id": cp.dismiss_suggestion(sid)}

    @app.post("/api/cards/{card_id}/dismiss")
    async def dismiss_card(card_id: str):
        cp.listener.dismiss_card(card_id)
        return {"ok": True}

    @app.post("/api/listener/flush")
    async def listener_flush():
        """Process pending lines now (tests, replays)."""
        if cp.listener.task:
            cp.listener.task.cancel()
        await cp.listener.flush()
        return {"ok": True}

    @app.get("/api/listener/log")
    async def listener_log():
        return list(cp.listener.log)

    # ---------------------------------------------------------------- character import (review before saving)
    @app.post("/api/characters/parse")
    async def parse_character(request: Request):
        from .importers import DDBImporter, ImportError_, parse_file
        try:
            ctype = request.headers.get("content-type", "")
            if ctype.startswith("application/json"):
                body = await request.json()
                return {"ok": True, "sheet": await DDBImporter().fetch(body.get("url", ""), body.get("token") or None)}
            name = request.headers.get("x-filename", "upload")
            return {"ok": True, "sheet": parse_file(name, await request.body())}
        except ImportError_ as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    # ---------------------------------------------------------------- adventures (Phase 3)
    @app.post("/api/adventures")
    async def upload_adventure(request: Request):
        try:
            aid = cp.adventures.create(request.headers.get("x-filename", "adventure.pdf"), await request.body())
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True, "id": aid}

    @app.get("/api/adventures")
    async def list_adventures():
        return cp.adventures.list()

    @app.get("/api/adventures/{aid}")
    async def adventure_outline(aid: int):
        adv = next((a for a in cp.adventures.list() if a["id"] == aid), None)
        if not adv:
            raise HTTPException(404, "No such adventure")
        a = cp.log.state.get("adventure", {})
        return {"adventure": adv, "nodes": cp.adventures.nodes(aid), "scene": a.get("scene"),
                "visited": a.get("visited", []), "next": cp.adventures.next_scenes(aid, a.get("scene"))}

    @app.get("/api/scene")
    async def current_scene():
        """Where the party is (everything needed to run it) and where it's likely to go next."""
        a = cp.log.state.get("adventure", {})
        if not a.get("active"):
            return {"scene": None, "next": []}
        here = cp.adventures.brief(a["scene"], full=True) if a.get("scene") else None
        return {"scene": here, "next": cp.adventures.next_scenes(a["active"], a.get("scene"))}

    @app.get("/api/adventures/{aid}/next")
    async def adventure_next(aid: int, node: int | None = None):
        return cp.adventures.next_scenes(aid, node or cp.log.state.get("adventure", {}).get("scene"))

    @app.get("/api/adventures/{aid}/page/{page}.png")
    async def adventure_page(aid: int, page: int):
        try:
            return FileResponse(await asyncio.to_thread(cp.adventures.page_png, aid, page), media_type="image/png")
        except (ValueError, FileNotFoundError) as e:
            raise HTTPException(404, str(e))

    @app.get("/api/adventures/{aid}/images/{name}")
    async def adventure_image(aid: int, name: str):
        from .adventure.service import adv_dir
        if not re.fullmatch(r"[\w-]+\.png", name):
            raise HTTPException(404, "Not found")
        f = (adv_dir(aid) / "images" / name).resolve()
        if not f.is_file() or (adv_dir(aid) / "images").resolve() not in f.parents:
            raise HTTPException(404, "Not found")
        return FileResponse(f)

    # ---------------------------------------------------------------- memory, recaps, generators (Phase 6)
    @app.get("/api/recap")
    async def get_recap(session_id: int | None = None):
        from . import recap
        sid = session_id or cp.previous_session_id()
        if not sid:
            return {"none": True}
        return recap.stored(sid) or {"session_id": sid, "offline": recap.offline_recap(recap.facts(cp, sid)), "pending": True}

    @app.post("/api/recap/generate")
    async def gen_recap(session_id: int | None = None):
        from . import recap
        sid = session_id or cp.session_id
        return await recap.generate(cp, sid)

    @app.get("/api/prep")
    async def get_prep():
        from . import recap
        return recap.prep(cp)

    @app.post("/api/generate/{kind}")
    async def generate(kind: str, body: dict | None = None):
        from . import generators
        opts = body or {}
        try:
            base = generators.offline(kind, opts, cp.log.state["campaign"]["rules_version"])
        except ValueError as e:
            raise HTTPException(400, str(e))
        if opts.get("ai") and env.anthropic_api_key:
            try:
                return await generators.with_claude(cp, kind, opts, base)
            except Exception as e:
                return base | {"note": f"Claude unavailable ({type(e).__name__}); offline version shown"}
        return base

    @app.get("/api/export.md")
    async def export_md():
        from .export_md import to_markdown
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        return Response(to_markdown(cp), media_type="text/markdown",
                        headers={"Content-Disposition": f'attachment; filename="dm-copilot-{stamp}.md"'})

    # ---------------------------------------------------------------- maps (Phase 5)
    @app.get("/api/maps")
    async def list_maps():
        return cp.maps.list()

    @app.get("/api/maps/{mid}/image")
    async def map_image(mid: str):
        try:
            return FileResponse(cp.maps.image(mid), headers={"Cache-Control": "no-cache"})
        except FileNotFoundError:
            raise HTTPException(404, "No such map")

    @app.post("/api/maps")
    async def upload_map(request: Request):
        try:
            mid = await asyncio.to_thread(cp.maps.upload, await request.body(), request.headers.get("x-title", ""))
        except Exception as e:
            raise HTTPException(400, f"Not an image ({type(e).__name__})")
        return {"ok": True, "id": mid}

    @app.post("/api/maps/{mid}/edit")
    async def edit_map(mid: str, body: dict):
        try:
            name = await asyncio.to_thread(cp.maps.derive, mid, body.get("crop"), int(body.get("rotate", 0)))
        except (FileNotFoundError, ValueError) as e:
            raise HTTPException(400, str(e))
        from .events.log import NewEvent
        gid = cp.log_append([NewEvent("map_update", {"map_id": mid, "fields": {"image": name}},
                                      "Map image " + ("cropped" if body.get("crop") else "rotated"))], actor="dm", tool="edit_map")
        return {"ok": True, "group_id": gid}

    @app.post("/api/maps/{mid}/autopin")
    async def autopin(mid: str):
        """Re-create pins from Claude's reading of this map (or lay out unplaced room pins for dragging)."""
        from .events.log import NewEvent
        from .maps import pins_from_areas, room_keys
        info = next((m for m in cp.maps.list() if m["id"] == mid), None)
        if not info:
            raise HTTPException(404, "No such map")
        nodes = cp.adventures.nodes(info["adventure_id"]) if info["adventure_id"] else []
        if info["areas"]:
            pins = pins_from_areas(mid, info["areas"], room_keys(nodes))
        else:  # no reading: a tray of room pins down the left edge, to drag into place
            rooms = [n for n in nodes if n["kind"] == "room" and not n.get("hidden")]
            pins = [{"id": f"tray{n['id']}", "x": 3.0, "y": min(97.0, 4 + i * 6), "label": n["title"][:24], "kind": "room",
                     "node_id": n["id"], "revealed": False, "auto": True} for i, n in enumerate(rooms)]
        if not pins:
            raise HTTPException(400, "No labelled areas or rooms to pin")
        gid = cp.log_append([NewEvent("map_pin_upsert", {"map_id": mid, "pin": p}, "") for p in pins][:-1] +
                            [NewEvent("map_pin_upsert", {"map_id": mid, "pin": pins[-1]}, f"Placed {len(pins)} room pins")],
                            actor="dm", tool="autopin")
        return {"ok": True, "group_id": gid, "pins": len(pins)}

    @app.get("/api/encounters")
    async def encounters():
        return cp.adventures.encounters()

    @app.post("/api/encounters/evaluate")
    async def evaluate_encounter(body: dict):
        return cp.adventures.evaluate(body.get("monsters", []), body.get("method"))

    @app.get("/api/bestiary")
    async def bestiary():
        return cp.log.state.get("bestiary", {})

    @app.post("/api/adventures/{aid}/reprocess")
    async def reprocess_adventure(aid: int):
        try:
            cp.adventures.reprocess(aid)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.delete("/api/adventures/{aid}")
    async def delete_adventure(aid: int):
        cp.adventures.delete(aid)
        return {"ok": True}

    # ---------------------------------------------------------------- rules / SRD / encounters
    @app.get("/api/rules/search")
    async def rules_search(q: str, kind: str | None = None, limit: int = 10):
        from . import srd
        return srd.search(q, version=cp.log.state["campaign"]["rules_version"], kinds=[kind] if kind else None,
                          limit=min(limit, 50))

    @app.get("/api/srd/{kind}/{key}")
    async def srd_entry(kind: str, key: str):
        from . import srd
        e = srd.get_entry(kind, key, cp.log.state["campaign"]["rules_version"])
        if not e:
            raise HTTPException(404, "Not found")
        return e

    @app.get("/api/encounter")
    async def encounter(method: str | None = None):
        return cp.encounter_report(method)

    # ---------------------------------------------------------------- transcript
    @app.get("/api/transcript")
    async def transcript(limit: int = 300, before_id: int | None = None, q: str | None = None, session_id: int | None = None):
        return cp.recent_lines(min(limit, 2000), before_id=before_id, search=q, session_id=session_id)

    @app.post("/api/dev/say")
    async def dev_say(body: SayIn):
        """Inject a transcript line as if it were heard (demos, tests, typing when the mic is off)."""
        pid = cp._ctx().resolve_person(body.person) if body.person else None
        return await cp.ingest_line(text=body.text, channel=body.channel, diar_label=body.diar_label, person_id=pid,
                                    speaker_source="typed" if pid else "", provider="typed")

    # ---------------------------------------------------------------- session / listening / settings
    @app.post("/api/session/end")
    async def end_session():
        from . import recap
        ended = cp.session_id
        info = await cp.end_session()
        asyncio.create_task(recap.generate(cp, ended))   # "previously on…" ready for next time
        return info

    @app.post("/api/listening")
    async def listening(body: ListeningIn):
        await cp.set_paused(body.paused)
        return cp.status()

    @app.get("/api/settings")
    async def get_settings():
        return cp.public_settings()

    @app.put("/api/settings")
    async def put_settings(patch: dict):
        return await cp.update_settings(patch)

    @app.get("/api/status")
    async def status():
        return cp.status()

    @app.get("/api/costs")
    async def costs():
        return cp.cost_breakdown()

    @app.get("/api/privacy")
    async def privacy():
        return cp.privacy()

    @app.delete("/api/audio")
    async def delete_audio():
        return {"ok": True, "files_removed": cp.delete_session_audio()}

    @app.get("/api/export")
    async def export():
        data = cp.export()
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        return JSONResponse(data, headers={"Content-Disposition": f'attachment; filename="dm-copilot-{stamp}.json"'})

    # ---------------------------------------------------------------- voices & phones
    @app.post("/api/people/{person_id}/enroll")
    async def enroll(person_id: str, request: Request):
        return await cp.enroll(person_id, await request.body())

    @app.delete("/api/people/{person_id}/voice")
    async def clear_voice(person_id: str):
        await cp.clear_voice(person_id)
        return cp.voice_summary()

    @app.post("/api/people/{person_id}/phone")
    async def phone_link(person_id: str):
        if person_id not in cp.log.state["people"]:
            raise HTTPException(404, "Unknown person")
        if not env.phone_enabled:
            raise HTTPException(400, "Phone mics are disabled (DMC_PHONE_MIC=0)")
        from .phone import lan_candidates
        host = cp.settings().get("phone_host") or None
        if host and host not in lan_candidates():
            host = None            # picked on another network (e.g. before switching to a hotspot): choose afresh
        url = phone_url(tokens.issue(person_id), host)
        svg = segno.make(url, error="m").svg_inline(scale=6, dark="#000", light="#fff", border=3,
                                                     omitsize=True)   # viewBox only: scales to its box, never cropped
        from .phone import address_kinds, mac_firewall
        return {"url": url, "qr_svg": svg, "host": host or url.split("//")[1].split(":")[0],
                "addresses": lan_candidates(), "kinds": address_kinds(), "firewall": mac_firewall()}

    # ---------------------------------------------------------------- websockets
    @app.websocket("/ws/ui")
    async def ws_ui(ws: WebSocket):
        await ws.accept()
        await cp.hub.add(ws)
        try:
            while True:
                await ws.receive_text()  # client pings; all real traffic is server → client
        except WebSocketDisconnect:
            pass
        finally:
            cp.hub.remove(ws)

    @app.websocket("/ws/audio")
    async def ws_audio(ws: WebSocket, channel: str = "room", label: str = "Room mic", person: str = ""):
        await ws.accept()
        # a mic plugged into this computer can belong to one player (a clip-on or desk mic in front of them):
        # then everything it hears is theirs, exactly like a phone mic, with no network involved
        pid = person if person in cp.log.state["people"] else None
        await handle_audio_socket(cp, ws, ChannelInfo(id=f"room:{channel}", label=label, kind="personal" if pid else "room",
                                                      person_id=pid))

    # ---------------------------------------------------------------- built frontend (production mode)
    if FRONTEND_DIST.exists():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str):
            if path.startswith(("api/", "ws/")):
                raise HTTPException(404, "Not found")
            f = FRONTEND_DIST / path
            if path and f.is_file() and FRONTEND_DIST in f.resolve().parents:
                return FileResponse(f)
            # always check for a newer page (assets have hashed names, so they can be cached)
            return FileResponse(FRONTEND_DIST / "index.html", headers={"Cache-Control": "no-cache"})
    else:
        @app.get("/", include_in_schema=False)
        async def root():
            return Response("Backend running. Start the UI with ./dev.sh (or npm run dev in frontend/).", media_type="text/plain")

    return app


app = create_app()
