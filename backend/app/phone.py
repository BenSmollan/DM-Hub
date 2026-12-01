"""Phone-as-mic: a tiny, separate HTTPS server for players' phones on the same Wi-Fi.

* Browsers only allow microphone access on HTTPS (or localhost), so this
  server uses a self-signed certificate generated on first run. Players tap
  "Advanced → Proceed" once.
* It exposes ONLY the phone page and an audio WebSocket, authenticated by a
  per-person token. The DM's main app stays bound to localhost.
* Each phone is one channel = one known person (ground truth for speaker ID).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import ipaddress
import json
import logging
import secrets
import socket
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

from .audio.pipeline import ChannelInfo
from .config import env

if TYPE_CHECKING:
    from .core import Copilot

log = logging.getLogger(__name__)


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packets sent; picks the outbound interface
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def ensure_cert(cert_dir: Path, ip: str) -> tuple[Path, Path]:
    cert_dir.mkdir(parents=True, exist_ok=True)
    crt, key = cert_dir / "phone.crt", cert_dir / "phone.key"
    if crt.exists() and key.exists():
        return crt, key
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    pk = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "DM Copilot phone mic")])
    now = dt.datetime.now(dt.timezone.utc)
    sans = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    try:
        sans.append(x509.IPAddress(ipaddress.ip_address(ip)))
    except ValueError:
        pass
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(pk.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=825))
            .add_extension(x509.SubjectAlternativeName(sans), critical=False).sign(pk, hashes.SHA256()))
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key.write_bytes(pk.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                     serialization.NoEncryption()))
    key.chmod(0o600)
    return crt, key


class PhoneTokens:
    """token -> person_id, persisted in settings so phones can reconnect after a restart."""

    def __init__(self, cp: "Copilot"):
        self.cp = cp

    def all(self) -> dict[str, str]:
        return dict(self.cp.settings().get("_phone_tokens") or {})

    def issue(self, person_id: str) -> str:
        tokens = {t: p for t, p in self.all().items() if p != person_id}  # one live link per person
        tok = secrets.token_urlsafe(12)
        tokens[tok] = person_id
        self.cp._store_setting("_phone_tokens", tokens)
        return tok

    def person(self, token: str) -> str | None:
        return self.all().get(token)


def phone_url(token: str) -> str:
    return f"https://{lan_ip()}:{env.phone_port}/phone?t={token}"


def build_phone_app(cp: "Copilot", tokens: PhoneTokens) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    static = Path(__file__).parent / "static"
    worklet = json.dumps((static / "pcm-worklet.js").read_text()).replace("</", "<\\/")
    page = (static / "phone.html").read_text().replace("__WORKLET__", worklet)

    @app.get("/phone", response_class=HTMLResponse)
    async def phone_page(t: str = ""):
        pid = tokens.person(t)
        if not pid or pid not in cp.log.state["people"]:
            return HTMLResponse("<h2>This link has expired. Ask the DM for a new QR code.</h2>", status_code=403)
        p = cp.log.state["people"][pid]
        label = p["name"] + (f" ({p['character_name']})" if p.get("character_name") else "")
        return HTMLResponse(page.replace("{{NAME}}", label))

    @app.websocket("/ws")
    async def phone_ws(ws: WebSocket, t: str = ""):
        pid = tokens.person(t)
        if not pid or pid not in cp.log.state["people"]:
            await ws.close(code=4403)
            return
        await ws.accept()
        await handle_audio_socket(cp, ws, ChannelInfo(id=f"phone:{pid}", label=f"{cp.person_name(pid)}'s phone",
                                                      kind="phone", person_id=pid))

    return app


async def handle_audio_socket(cp: "Copilot", ws: WebSocket, info: ChannelInfo) -> None:
    ch = cp.audio.channel(info)
    ch.connected_clients += 1
    cp.status_changed()
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes"):
                ch.feed(msg["bytes"])
    except WebSocketDisconnect:
        pass
    finally:
        ch.connected_clients -= 1
        if ch.connected_clients <= 0:
            await cp.audio.remove(info.id)
        cp.status_changed()


async def serve_phone(cp: "Copilot", tokens: PhoneTokens) -> asyncio.Task | None:
    import uvicorn

    crt, key = ensure_cert(env.cert_dir, lan_ip())
    config = uvicorn.Config(build_phone_app(cp, tokens), host="0.0.0.0", port=env.phone_port,
                            ssl_certfile=str(crt), ssl_keyfile=str(key), log_level="warning", lifespan="off")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # the main server owns signals

    async def run():
        try:
            await server.serve()
        except (SystemExit, OSError) as e:
            log.error("phone mic server could not start on port %s: %s", env.phone_port, e)
    return asyncio.create_task(run())
