"""Grouped rooms report every member (the app's group volume needs it)."""

from .conftest import Lan, settle
from .test_daemon import setup_household
from .test_pause_prompt import SPOTIFY_PLAYING
from .test_zones import three


async def _members(p) -> dict[str, list[str]]:
    return {r["id"]: r["member_ids"] for r in (await p.client.get("/api/v2/rooms")).json()}


async def test_joined_rooms_list_each_other(lan: Lan, make_player) -> None:
    a, b = await setup_household(make_player, ("10.0.0.1", "Pi 5"), ("10.0.0.2", "Pi 4"))
    await settle(lan, [a, b])
    assert (
        await a.client.post(f"/api/v2/rooms/{b.id}/join", json={"room": a.id})
    ).status_code == 200
    await settle(lan, [a, b])
    for p in (a, b):
        got = await _members(p)
        assert sorted(got[a.id]) == sorted([a.id, b.id]), (p.ip, got)
        assert sorted(got[b.id]) == sorted([a.id, b.id]), (p.ip, got)


async def test_zone_group_lists_its_rooms(lan: Lan, make_player) -> None:
    a, b, c = await three(lan, make_player)
    res = await a.client.post("/api/v2/zones", json={"name": "Down", "members": [b.id, c.id]})
    assert res.status_code == 200
    zid = res.json()["id"]
    await settle(lan, [a, b, c])
    lan.spotify[f"{b.ip}:{b.engine._zone_ports[zid]}"] = dict(SPOTIFY_PLAYING)
    for _ in range(4):
        await settle(lan, [a, b, c])
        if b.engine._zone_task is not None:
            await b.engine._zone_task
    await settle(lan, [a, b, c])
    for p in (a, b, c):
        got = await _members(p)
        assert sorted(got[b.id]) == sorted([b.id, c.id]), (p.ip, got)
        assert sorted(got[c.id]) == sorted([b.id, c.id]), (p.ip, got)
    for p in (a, b, c):
        await p.engine.stop()
