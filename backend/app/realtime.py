from __future__ import annotations

import asyncio
import json
import logging

from fastapi import WebSocket

log = logging.getLogger(__name__)


class Hub:
    """Fan-out of server → UI messages. Slow or dead clients are dropped, never awaited forever."""

    def __init__(self):
        self.clients: set[WebSocket] = set()

    async def add(self, ws: WebSocket) -> None:
        self.clients.add(ws)

    def remove(self, ws: WebSocket) -> None:
        self.clients.discard(ws)

    def send(self, type_: str, data) -> None:
        if not self.clients:
            return
        msg = json.dumps({"type": type_, "data": data}, default=str)
        for ws in list(self.clients):
            asyncio.create_task(self._send_one(ws, msg))

    async def _send_one(self, ws: WebSocket, msg: str) -> None:
        try:
            await asyncio.wait_for(ws.send_text(msg), timeout=5)
        except Exception:
            self.clients.discard(ws)
