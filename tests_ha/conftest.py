"""Home Assistant tests for custom_components/freesounder (a fake player on localhost)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

pytest_plugins = ["pytest_homeassistant_custom_component"]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


class FakePlayer:
    """Enough of the FreeSounder v2 API: rooms, now playing, controls, events."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.sockets: list[web.WebSocketResponse] = []
        self.port = 0
        self.rooms = [self.room("lounge", "Lounge", 40), self.room("kitchen", "Kitchen", 25)]
        self.rooms.append(
            {"id": "sonos-RINCON1", "name": "Sonos Bedroom", "is_group": False, "available": True}
        )
        self.np = {
            "lounge": {
                "player_id": "lounge",
                "group_id": "lounge",
                "source": "radio",
                "state": "playing",
                "title": "Song A",
                "artist": "Artist A",
                "station_name": "Triple J",
                "image_url": "http://img/a.jpg",
                "position": None,
                "duration": None,
            },
            "kitchen": {"player_id": "kitchen", "group_id": "kitchen", "state": "idle"},
        }
        self.favourites = [{"stationuuid": "u-1", "name": "Triple J", "favicon": "http://f"}]

    def room(self, rid: str, name: str, volume: int) -> dict[str, Any]:
        return {
            "id": rid,
            "name": name,
            "available": True,
            "volume": volume,
            "muted": False,
            "group_id": rid,
            "group_name": name,
            "is_group": False,
            "member_ids": [rid],
            "state": "idle",
            "leader_id": rid,
            "model": "Raspberry Pi 5",
            "version": "0.6.21",
            "url": None,
            "source": "none",
        }

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/api/v2/info", self.info)
        app.router.add_get("/api/v2/rooms", lambda r: web.json_response(self.rooms))
        app.router.add_get("/api/v2/now-playing", self.now_playing)
        app.router.add_get("/api/v2/radio/favourites", lambda r: web.json_response(self.favourites))
        app.router.add_get("/api/v2/ws", self.ws)
        app.router.add_post("/api/v2/{path:.*}", self.post)
        return app

    async def info(self, request: web.Request) -> web.Response:
        return web.json_response(
            {"id": "lounge", "household": {"id": "hh-1", "name": "Hatzis Home"}}
        )

    async def now_playing(self, request: web.Request) -> web.Response:
        return web.json_response(self.np.get(request.query["player_id"], {}))

    async def post(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else None
        path = request.match_info["path"]
        self.calls.append(("POST", path, body))
        if path.endswith("/volume"):
            rid = path.split("/")[1]
            for room in self.rooms:
                if room["id"] == rid:
                    room.update(body)
        return web.json_response({"ok": True})

    async def ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.append(ws)
        await self.push_rooms()
        async for _msg in ws:
            pass
        return ws

    async def push(self, event: str, data: Any) -> None:
        for ws in list(self.sockets):
            if not ws.closed:
                await ws.send_str(json.dumps({"type": "event", "event": event, "data": data}))

    async def push_rooms(self) -> None:
        await self.push("rooms", self.rooms)


@pytest.fixture
async def player(socket_enabled):
    fake = FakePlayer()
    server = TestServer(fake.app(), host="127.0.0.1")
    await server.start_server()
    fake.port = server.port
    yield fake
    for ws in fake.sockets:
        await ws.close()
    await server.close()
    await asyncio.sleep(0)
