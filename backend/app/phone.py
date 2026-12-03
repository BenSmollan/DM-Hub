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
import time
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

from .audio.pipeline import ChannelInfo
from .config import env

if TYPE_CHECKING:
    from .core import Copilot

log = logging.getLogger(__name__)


def _route_ip(target: str) -> str | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target, 1))          # no packets are sent; this just asks which interface would be used
        return s.getsockname()[0]
    except Exception:
        return None
    finally:
        s.close()


def _rank(ip: str) -> int:
    """Lower is better: home/office Wi-Fi addresses first; VPN, Tailscale and link-local last."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return 99
    if a.is_loopback or a.is_link_local:
        return 90
    if a in ipaddress.ip_network("100.64.0.0/10"):      # carrier-grade NAT / Tailscale
        return 80
    if a in ipaddress.ip_network("192.168.0.0/16"):
        return 0
    if a in ipaddress.ip_network("172.16.0.0/12"):
        return 1
    if a in ipaddress.ip_network("10.0.0.0/8"):
        return 2
    return 5


VPN_IFACES = ("utun", "ipsec", "ppp", "tun", "tap", "wg", "nordlynx", "tailscale", "zt", "gpd", "feth")


def _iface_addresses() -> dict[str, str]:
    """IPv4 address -> interface name, from `ifconfig` (macOS, most Linux)."""
    import re
    import shutil
    import subprocess
    out = {}
    tool = shutil.which("ifconfig") or ("/sbin/ifconfig" if shutil.os.path.exists("/sbin/ifconfig") else None)
    if not tool:
        return out
    try:
        text = subprocess.run([tool], capture_output=True, text=True, timeout=3).stdout
    except Exception:
        return out
    iface = ""
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z0-9_.-]+):? ", line)
        if m and not line.startswith(("\t", " ")):
            iface = m.group(1).rstrip(":")
        m = re.search(r"\binet (?:addr:)?(\d+\.\d+\.\d+\.\d+)", line)
        if m and iface:
            out[m.group(1)] = iface
    return out


def lan_candidates() -> list[str]:
    """Every address this computer has that a phone might reach, best first: the real Wi-Fi/Ethernet
    interface beats a VPN tunnel whatever the numbers look like (a VPN often owns the default route, and
    home networks can use 10.x addresses just like VPNs do)."""
    import shutil
    import subprocess
    ifaces = _iface_addresses()
    physical = []
    if shutil.which("ipconfig"):                        # macOS: en0 is usually Wi-Fi, en1.. Ethernet/Wi-Fi
        for iface in ("en0", "en1", "en2", "en3", "en4"):
            try:
                out = subprocess.run(["ipconfig", "getifaddr", iface], capture_output=True, text=True, timeout=2).stdout.strip()
            except Exception:
                out = ""
            if out:
                physical.append(out)
                ifaces.setdefault(out, iface)
    routed = [ip for ip in (_route_ip("8.8.8.8"), _route_ip("192.168.255.255"), _route_ip("10.255.255.255"),
                            _route_ip("172.31.255.255")) if ip]
    try:
        routed += [i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except Exception:
        pass
    cands = [ip for ip in dict.fromkeys(physical + list(ifaces) + routed) if _rank(ip) < 90]

    def key(ip: str) -> tuple:
        name = ifaces.get(ip, "")
        vpn = name.startswith(VPN_IFACES)
        return (vpn, ip not in physical, _rank(ip))
    return sorted(cands, key=key)


def address_kinds() -> dict[str, str]:
    """ip -> 'wifi' (a real Wi-Fi/Ethernet interface), 'vpn' or 'other', for labelling the choices."""
    ifaces = _iface_addresses()
    out = {}
    for ip in lan_candidates():
        name = ifaces.get(ip, "")
        out[ip] = "vpn" if name.startswith(VPN_IFACES) else "wifi" if name.startswith(("en", "eth", "wl")) else "other"
    return out


def lan_ip() -> str:
    """The address phones on the same Wi-Fi can reach. Asks the normal internet route first (a VPN often
    claims the 10.x route), then the Mac's Wi-Fi/Ethernet interfaces, and prefers home-network addresses."""
    cands = lan_candidates()
    return cands[0] if cands else "127.0.0.1"


def ensure_cert(cert_dir: Path, ip: str) -> tuple[Path, Path]:
    cert_dir.mkdir(parents=True, exist_ok=True)
    crt, key, made_for = cert_dir / "phone.crt", cert_dir / "phone.key", cert_dir / "phone.ip"
    want = f"{ip}|v2"                                   # v2: certificate that iPhones accept
    if crt.exists() and key.exists() and made_for.exists() and made_for.read_text().strip() == want:
        try:
            from cryptography import x509 as _x
            c = _x.load_pem_x509_certificate(crt.read_bytes())
            if c.not_valid_after_utc - dt.datetime.now(dt.timezone.utc) > dt.timedelta(days=14):
                return crt, key
        except Exception:
            pass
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
    # iPhones refuse (with no "visit anyway" option) certificates that break Apple's rules: valid for at most
    # 825 days, marked for server authentication, names in subjectAltName. 397 days keeps inside every limit.
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(pk.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(hours=1))
            .not_valid_after(now + dt.timedelta(days=397))
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=False, content_commitment=False,
                                         data_encipherment=False, key_agreement=True, key_cert_sign=False,
                                         crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(pk, hashes.SHA256()))
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key.write_bytes(pk.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                     serialization.NoEncryption()))
    key.chmod(0o600)
    made_for.write_text(f"{ip}|v2")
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


def phone_url(token: str, host: str | None = None) -> str:
    return f"https://{host or lan_ip()}:{env.phone_port}/phone?t={token}"


def build_phone_app(cp: "Copilot", tokens: PhoneTokens) -> FastAPI:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(reaper())                 # drops phones that stopped sending
        try:
            yield
        finally:
            task.cancel()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    static = Path(__file__).parent / "static"
    worklet = json.dumps((static / "pcm-worklet.js").read_text()).replace("</", "<\\/")
    page = (static / "phone.html").read_text().replace("__WORKLET__", worklet)

    @app.get("/phone", response_class=HTMLResponse)
    async def phone_page(t: str = ""):
        pid = tokens.person(t)
        if not pid or pid not in cp.log.state["people"]:
            return HTMLResponse("<h2>This link has expired. Ask the DM for a new QR code.</h2>", status_code=403)
        if not hasattr(cp, "phone_seen"):
            cp.phone_seen = {}
        cp.phone_seen[pid] = time.time()            # the DM's screen shows "the phone reached this computer"
        cp.status_changed()
        p = cp.log.state["people"][pid]
        label = p["name"] + (f" ({p['character_name']})" if p.get("character_name") else "")
        return HTMLResponse(page.replace("{{NAME}}", label))

    # Audio arrives as small HTTPS posts rather than a WebSocket: iPhone Safari refuses secure WebSockets to a
    # self-signed certificate even after the player taps "visit this website", while ordinary requests to the
    # page's own address are allowed. A phone that stops posting for a few seconds is treated as gone.
    live: dict[str, dict] = {}

    async def reaper():
        while True:
            await asyncio.sleep(2)
            now = time.monotonic()
            for pid, st in list(live.items()):
                if now - st["seen"] > 6:
                    live.pop(pid, None)
                    await cp.audio.remove(f"phone:{pid}")
                    cp.status_changed()

    @app.post("/audio")
    async def phone_audio(request: Request, t: str = ""):
        pid = tokens.person(t)
        if not pid or pid not in cp.log.state["people"]:
            return JSONResponse({"ok": False, "error": "expired"}, status_code=403)
        body = await request.body()
        info = ChannelInfo(id=f"phone:{pid}", label=f"{cp.person_name(pid)}'s phone", kind="phone", person_id=pid)
        st = live.get(pid)
        if st is None:
            st = live[pid] = {"seen": 0.0}
            ch = cp.audio.channel(info)
            ch.connected_clients = max(ch.connected_clients, 1)
            cp.status_changed()
        st["seen"] = time.monotonic()
        ch = cp.audio.channel(info)
        if body:
            ch.feed(body)
        return {"ok": True, "listening": not cp.audio.paused}

    @app.get("/ping")
    async def phone_ping(t: str = ""):
        pid = tokens.person(t)
        return {"ok": bool(pid and pid in cp.log.state["people"])}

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
                            ssl_certfile=str(crt), ssl_keyfile=str(key), log_level="warning", lifespan="on")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # the main server owns signals

    async def run():
        try:
            await server.serve()
        except (SystemExit, OSError) as e:
            log.error("phone mic server could not start on port %s: %s", env.phone_port, e)
    return asyncio.create_task(run())


_FW: dict = {}


def mac_firewall() -> dict:
    """On a Mac: is the application firewall on, and in stealth mode? (Either can silently block phones.)"""
    import shutil
    import subprocess
    tool = "/usr/libexec/ApplicationFirewall/socketfilterfw"
    if _FW or not shutil.os.path.exists(tool):
        return _FW
    def ask(flag: str) -> str:
        try:
            return subprocess.run([tool, flag], capture_output=True, text=True, timeout=3).stdout.lower()
        except Exception:
            return ""
    g, st = ask("--getglobalstate"), ask("--getstealthmode")
    _FW.update({"on": "enabled" in g and "disabled" not in g, "stealth": "on" in st and "off" not in st})
    return _FW
