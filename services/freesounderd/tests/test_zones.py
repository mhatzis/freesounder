"""Zones: saved groups of rooms that show in Spotify as one speaker (0.6.22)."""

from __future__ import annotations

import asyncio

from .conftest import Lan, settle
from .test_daemon import setup_household
from .test_pause_prompt import SPOTIFY_PLAYING


async def three(lan: Lan, make_player):
    lan.spotify_follows = True
    players = await setup_household(
        make_player, ("10.0.0.1", "Pi 5"), ("10.0.0.2", "Pi 4"), ("10.0.0.3", "Pi 4")
    )
    await settle(lan, players)
    return players


async def test_create_validates_and_syncs_to_every_player(lan: Lan, make_player) -> None:
    a, b, c = await three(lan, make_player)
    bad = await a.client.post("/api/v2/zones", json={"name": "Solo", "members": [a.id, a.id]})
    assert bad.status_code in (400, 422)
    unknown = await a.client.post("/api/v2/zones", json={"name": "X", "members": [a.id, "nope"]})
    assert unknown.status_code == 400
    res = await a.client.post("/api/v2/zones", json={"name": "Downstairs", "members": [b.id, c.id]})
    assert res.status_code == 200, res.text
    zid = res.json()["id"]
    dup = await a.client.post("/api/v2/zones", json={"name": "downstairs", "members": [a.id, b.id]})
    assert dup.status_code == 400
    await settle(lan, [a, b, c])
    for p in (a, b, c):
        zones = (await p.client.get("/api/v2/zones")).json()
        assert [(z["id"], z["name"], z["host_id"]) for z in zones] == [(zid, "Downstairs", b.id)]
    # Renamed on another player: the newest list wins everywhere.
    res = await c.client.put(
        f"/api/v2/zones/{zid}", json={"name": "Ground floor", "members": [b.id, c.id, a.id]}
    )
    assert res.status_code == 200
    await settle(lan, [a, b, c])
    assert a.engine.zones.get(zid)["name"] == "Ground floor"
    assert (await a.client.delete(f"/api/v2/zones/{zid}")).status_code == 200
    await settle(lan, [a, b, c])
    assert b.engine.zones.list() == []


async def test_host_runs_a_spotify_device_named_after_the_zone(lan: Lan, make_player) -> None:
    a, b, c = await three(lan, make_player)
    res = await a.client.post("/api/v2/zones", json={"name": "Downstairs", "members": [b.id, c.id]})
    zid = res.json()["id"]
    await settle(lan, [a, b, c])
    unit = f"freesounder-spotify-zone@{zid}.service"
    assert ("systemctl", "start", unit) in b.engine.system.calls, "b is the first room: host"
    assert not any(unit in call for call in a.engine.system.calls)
    assert not any(unit in call for call in c.engine.system.calls)
    conf = (b.settings.state_dir / "spotify-zones" / zid / "config.yml").read_text()
    assert 'device_name: "Downstairs"' in conf
    assert "audio_output_pipe_wait_for_reader: true" in conf
    assert f"port: {b.engine._zone_ports[zid]}" in conf
    # b switched off: c takes the zone over.
    lan.down.add(b.ip)
    for _ in range(3):
        for p in (a, c):
            for rec in p.engine.peers.values():
                if rec["id"] == b.id:
                    rec["_seen"] = 0
        await settle(lan, [a, c])
    assert ("systemctl", "start", unit) in c.engine.system.calls
    zones = (await a.client.get("/api/v2/zones")).json()
    assert zones[0]["host_id"] == c.id


async def test_playing_to_the_zone_groups_its_rooms(lan: Lan, make_player) -> None:
    a, b, c = await three(lan, make_player)
    # c is playing radio in its own group; a is on its own.
    res = await a.client.post("/api/v2/zones", json={"name": "Downstairs", "members": [b.id, c.id]})
    zid = res.json()["id"]
    await settle(lan, [a, b, c])
    # Someone picks "Downstairs" in the Spotify app.
    lan.spotify[f"{b.ip}:{b.engine._zone_ports[zid]}"] = dict(SPOTIFY_PLAYING)
    for _ in range(4):
        await settle(lan, [a, b, c])
        if b.engine._zone_task is not None:
            await b.engine._zone_task
    await settle(lan, [a, b, c])
    assert b.engine.active_zone == zid
    assert b.engine.is_leader
    assert c.engine.leader_id == b.id, "c joined the zone's group"
    assert a.engine.leader_id == a.id, "a is not in the zone"
    assert b.engine.source == "spotify"
    assert b.engine.np.get("title") == "Song"
    zones = (await a.client.get("/api/v2/zones")).json()
    assert zones[0]["active"] is True
    # Controls go to the zone's device.
    await b.client.post(f"/api/v2/groups/{b.id}/pause")
    await asyncio.sleep(0)
    assert any(
        k == f"{b.ip}:{b.engine._zone_ports[zid]}" and path == "/player/pause"
        for k, path, _ in lan.spotify_calls
    )
    # Stopped in Spotify: the zone is no longer active, the group stays.
    lan.spotify[f"{b.ip}:{b.engine._zone_ports[zid]}"] = {"stopped": True}
    await settle(lan, [a, b, c])
    assert b.engine.active_zone is None
    assert c.engine.leader_id == b.id


async def test_room_own_spotify_wins_over_the_zone(lan: Lan, make_player) -> None:
    a, b, c = await three(lan, make_player)
    res = await a.client.post("/api/v2/zones", json={"name": "Downstairs", "members": [b.id, c.id]})
    zid = res.json()["id"]
    await settle(lan, [a, b, c])
    lan.spotify[f"{b.ip}:{b.engine._zone_ports[zid]}"] = dict(SPOTIFY_PLAYING)
    for _ in range(4):
        await settle(lan, [a, b, c])
        if b.engine._zone_task is not None:
            await b.engine._zone_task
    assert b.engine.active_zone == zid
    lan.spotify[b.ip] = dict(SPOTIFY_PLAYING, device_id="dev-room")
    await settle(lan, [a, b, c])
    assert b.engine.active_zone is None
    assert any(
        k == f"{b.ip}:{b.engine._zone_ports[zid]}" and path == "/player/pause"
        for k, path, _ in lan.spotify_calls
    )


async def test_deleted_zone_stops_its_device(lan: Lan, make_player) -> None:
    a, b, c = await three(lan, make_player)
    res = await a.client.post("/api/v2/zones", json={"name": "Downstairs", "members": [b.id, c.id]})
    zid = res.json()["id"]
    await settle(lan, [a, b, c])
    await a.client.delete(f"/api/v2/zones/{zid}")
    await settle(lan, [a, b, c])
    assert ("systemctl", "stop", f"freesounder-spotify-zone@{zid}.service") in b.engine.system.calls
    assert not (b.settings.state_dir / "spotify-zones" / zid).exists()


async def test_picking_a_zone_does_not_restart_snapserver(lan: Lan, make_player) -> None:
    """0.6.24: grouping for a zone renamed the group and restarted snapserver
    before the music was read as playing; the zone's Spotify went silent."""

    a, b, c = await three(lan, make_player)
    res = await a.client.post("/api/v2/zones", json={"name": "Downstairs", "members": [b.id, c.id]})
    zid = res.json()["id"]
    await settle(lan, [a, b, c])
    assert b.engine._restart_state() == "idle"
    lan.spotify[f"{b.ip}:{b.engine._zone_ports[zid]}"] = dict(SPOTIFY_PLAYING)
    await b.engine._zone_rules()  # picked in Spotify: grouping starts
    assert b.engine._zone_task is not None and not b.engine._zone_task.done()
    assert b.engine._restart_state() == "playing", "guarded from the very first moment"
    await b.engine._zone_task
    assert b.engine.active_zone == zid
    assert b.engine._restart_state() == "playing"
    # The tick after the grouping (new group name -> new snapserver.conf)
    # must leave a running snapserver alone while the zone plays...
    assert await _snapserver_restarted(b) is False
    # ...and rename it once the zone has stopped.
    b.engine.active_zone = None
    b.engine.source = "none"
    lan.spotify[f"{b.ip}:{b.engine._zone_ports[zid]}"] = None
    assert await _snapserver_restarted(b) is True


async def _snapserver_restarted(p) -> bool:
    eng = p.engine
    eng.settings.snapserver_conf.write_text("# old name\n")
    eng.system.active["snapserver.service"] = True
    eng.settings.manage_system = True
    eng._refresh_net = _noop  # type: ignore[method-assign]
    before = len(eng.system.calls)
    try:
        async with eng._lock:
            await eng._lead()
    except Exception:  # noqa: BLE001 - later system steps are not faked here
        pass
    finally:
        eng.settings.manage_system = False
    return ("systemctl", "restart", "snapserver.service") in eng.system.calls[before:]


async def _noop() -> None:
    return None


async def test_a_zone_pipe_has_a_reader_before_anyone_plays(lan: Lan, make_player) -> None:
    """0.6.28: go-librespot waits for a reader on its pipe and answers no
    status meanwhile. The relay opened only once the zone played, so the zone
    was never seen playing and nothing ever played (zones with Sonos, and any
    zone whose host was not leading)."""

    import errno
    import os

    a, b, c = await three(lan, make_player)
    res = await a.client.post("/api/v2/zones", json={"name": "Downstairs", "members": [c.id, b.id]})
    zid = res.json()["id"]
    await settle(lan, [a, b, c])
    pipe = c.settings.run_dir / f"zone-{zid}.fifo"
    conf = (c.settings.state_dir / "spotify-zones" / zid / "config.yml").read_text()
    assert str(pipe) in conf
    await asyncio.sleep(0.05)  # the relay's first read opens the pipe
    try:
        fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK)  # ENXIO if nobody reads
    except OSError as exc:
        raise AssertionError(f"no reader on the zone pipe: {errno.errorcode[exc.errno]}") from exc
    os.close(fd)
    for p in (a, b, c):
        await p.engine.stop()


async def test_one_slow_status_answer_does_not_end_the_zone(
    lan: Lan, make_player, monkeypatch
) -> None:
    from freesounderd import engine as engine_mod

    a, b, c = await three(lan, make_player)
    res = await a.client.post("/api/v2/zones", json={"name": "Downstairs", "members": [b.id, c.id]})
    zid = res.json()["id"]
    await settle(lan, [a, b, c])
    dev = f"{b.ip}:{b.engine._zone_ports[zid]}"
    lan.spotify[dev] = dict(SPOTIFY_PLAYING)
    for _ in range(4):
        await settle(lan, [a, b, c])
        if b.engine._zone_task is not None:
            await b.engine._zone_task
    assert b.engine.active_zone == zid
    lan.spotify[dev] = None  # 204: no answer this time
    await settle(lan, [a, b, c])
    assert b.engine.active_zone == zid, "a missed answer is not a stop"
    lan.spotify[dev] = dict(SPOTIFY_PLAYING)
    await settle(lan, [a, b, c])
    assert b.engine.active_zone == zid and b.engine._zone_miss_since is None
    # Gone for good: the zone ends after ZONE_LOST_AFTER.
    monkeypatch.setattr(engine_mod, "ZONE_LOST_AFTER", 0.0)
    lan.spotify[dev] = None
    await settle(lan, [a, b, c])
    await settle(lan, [a, b, c])
    assert b.engine.active_zone is None
    for p in (a, b, c):
        await p.engine.stop()


async def test_silent_spotify_reloads_the_track(lan: Lan, make_player, monkeypatch) -> None:
    """0.6.28: go-librespot lost its output (pipe broke) and stayed silent
    while Spotify showed playing; resume did not reopen it. Reloading the
    track at its position does."""

    from freesounderd import engine as engine_mod

    monkeypatch.setattr(engine_mod, "SILENT_HEAL_AFTER", 0.0)
    (a,) = await setup_household(make_player, ("10.0.0.1", "Pi 5"))
    await settle(lan, [a])
    stream = next(s for s in lan.snapservers[a.ip].streams if s["id"] == "Spotify")
    stream["status"] = "playing"  # audio flows at first
    lan.spotify[a.ip] = dict(
        SPOTIFY_PLAYING,
        context_uri="spotify:playlist:p1",
        track={**SPOTIFY_PLAYING["track"], "position": 61000},
    )
    await settle(lan, [a])
    assert a.engine.source == "spotify"
    assert not [p for _, p, _ in lan.spotify_calls if p == "/player/play"], "flowing: no reload"
    stream["status"] = "idle"  # output lost: no audio reaches snapserver
    lan.spotify_calls.clear()
    await settle(lan, [a], rounds=3)
    plays = [body for k, path, body in lan.spotify_calls if path == "/player/play"]
    assert plays == [
        {"uri": "spotify:playlist:p1", "skip_to_uri": "spotify:track:t1", "position": 61000}
    ]
    # Audio flows: nothing more happens.
    stream["status"] = "playing"
    lan.spotify_calls.clear()
    await settle(lan, [a], rounds=3)
    assert not [p for _, p, _ in lan.spotify_calls if p == "/player/play"]


def test_zone_ports_do_not_move_when_zones_come_and_go() -> None:
    from freesounderd.zones import ports

    a, b, c = {"id": "z0000000a"}, {"id": "z00000005"}, {"id": "zffffff00"}
    before = ports([a, c])
    after = ports([a, b, c])
    assert after[a["id"]] == before[a["id"]] and after[c["id"]] == before[c["id"]]
    assert len(set(after.values())) == 3
