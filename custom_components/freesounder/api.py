"""Small client for the FreeSounder player API (no Home Assistant imports).

Every player answers for the whole home, so the client talks to one player
and moves to another one it knows about if that player is switched off.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

import aiohttp

from .const import API

_LOGGER = logging.getLogger(__name__)

TIMEOUT = aiohttp.ClientTimeout(total=10)
try:
    WS_TIMEOUT: object = aiohttp.ClientWSTimeout(ws_close=10)
except AttributeError:  # older aiohttp
    WS_TIMEOUT = 10


class FreeSounderError(Exception):
    """The player could not be reached or refused the request."""


class FreeSounderClient:
    def __init__(self, session: aiohttp.ClientSession, host: str, port: int) -> None:
        self._session = session
        self._bases: list[str] = [f"http://{host}:{port}"]

    @property
    def base(self) -> str:
        return self._bases[0]

    def learn(self, rooms: list[dict[str, Any]]) -> None:
        """Remember the other players' addresses (for failover)."""

        for room in rooms:
            url = room.get("url")
            if url and room.get("available", True) and url not in self._bases:
                self._bases.append(url)

    async def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        last: Exception | None = None
        for base in list(self._bases):
            try:
                async with self._session.request(
                    method, f"{base}{API}{path}", json=body, timeout=TIMEOUT
                ) as res:
                    if res.status >= 400:
                        detail = await res.text()
                        try:
                            detail = json.loads(detail).get("detail", detail)
                        except (ValueError, AttributeError):
                            pass
                        raise FreeSounderError(f"{res.status}: {detail}")
                    data = await res.json(content_type=None)
            except (aiohttp.ClientError, TimeoutError) as exc:
                last = exc
                continue
            if base != self._bases[0]:
                self._bases.remove(base)
                self._bases.insert(0, base)
            return data
        raise FreeSounderError(f"No FreeSounder player answered ({last})")

    async def get(self, path: str) -> Any:
        return await self.request("GET", path)

    async def post(self, path: str, body: dict[str, Any] | None = None) -> Any:
        return await self.request("POST", path, body or {})

    async def info(self) -> dict[str, Any]:
        return await self.get("/info")

    async def snapshot(self) -> dict[str, Any]:
        rooms = await self.get("/rooms")
        self.learn(rooms)
        now_playing = {}
        for room in rooms:
            if room.get("is_group") or str(room["id"]).startswith("sonos-"):
                continue
            try:
                now_playing[room["id"]] = await self.get(f"/now-playing?player_id={room['id']}")
            except FreeSounderError:
                pass
        return {"rooms": {r["id"]: r for r in rooms}, "now_playing": now_playing}

    async def listen(self, on_event: Callable[[str, Any], None]) -> None:
        """Follow the live event stream until it closes (raises on errors)."""

        url = self.base.replace("http://", "ws://") + f"{API}/ws"
        async with self._session.ws_connect(
            url,
            heartbeat=30,
            timeout=WS_TIMEOUT,  # type: ignore[arg-type]
        ) as ws:
            _LOGGER.debug("Connected to %s", url)
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        event = json.loads(msg.data)
                    except ValueError:
                        continue
                    if event.get("type") == "event":
                        on_event(event.get("event", ""), event.get("data"))
                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    break


async def wait_backoff(attempt: int) -> None:
    await asyncio.sleep(min(60, 2 ** min(attempt, 6)))
