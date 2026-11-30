"""Zones with Sonos speakers (0.6.23): the delay relay and the Sonos stream."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import httpx

from freesounderd.sonos import SonosManager
from freesounderd.zone_relay import RATE, ZoneRelay
from freesounderd.zones import Zones

from .conftest import Lan, settle
from .fake_sonos import FakeSonos
from .test_daemon import setup_household
from .test_pause_prompt import SPOTIFY_PLAYING

PATIO = "RINCON_P1400"


def test_delay_line_releases_audio_after_the_delay() -> None:
    relay = ZoneRelay("/nonexistent", "/nonexistent", delay=1.0)
    second = bytes(RATE)
    assert relay.feed(second[: RATE // 2]) == b"", "half a second: still held"
    assert relay.feed(second[: RATE // 2]) == b"", "exactly the delay: still held"
    out = relay.feed(second[: RATE // 4])
    assert len(out) == RATE // 4, "what is older than 1 s comes out"
    assert relay.feed(b"") == b"", "paused: the rooms wait, nothing is lost"
    relay.set_delay(0.5)
    assert len(relay.feed(b"")) == RATE // 2, "a shorter delay releases the difference"


def test_zone_validation_with_sonos(tmp_path: Path) -> None:
    zones = Zones(tmp_path)
    known = {"a", "b", "sonos-X", "sonos-Y"}
    zone = zones.create("Out back", ["a", "sonos-X"], known)
    assert zone["delay_ms"] == 3000, "a typical Sonos buffer to start from"
    plain = zones.create("Inside", ["a", "b"], known)
    assert "delay_ms" not in plain
    try:
        zones.create("Only Sonos", ["sonos-X", "sonos-Y"], known)
    except ValueError as exc:
        assert "FreeSounder room" in str(exc)
    else:
        raise AssertionError("a zone of only Sonos speakers must be refused")
    tuned = zones.update(zone["id"], "Out back", ["a", "sonos-X"], known, delay_ms=4200)
    assert tuned["delay_ms"] == 4200
    kept = zones.update(zone["id"], "Patio", ["a", "sonos-X"], known)
    assert kept["delay_ms"] == 4200, "renaming keeps the tuned delay"


async def test_relay_feeds_sonos_now_and_rooms_later(tmp_path: Path) -> None:
    src, sink = tmp_path / "zone.fifo", tmp_path / "spotify.fifo"
    os.mkfifo(src)
    os.mkfifo(sink)
    sink_fd = os.open(sink, os.O_RDONLY | os.O_NONBLOCK)  # "snapserver"
    relay = ZoneRelay(str(src), str(sink), delay=0.2)
    relay.start()
    heard: list[bytes] = []

    async def sonos() -> None:
        async for chunk in relay.listen():
            heard.append(chunk)

    listener = asyncio.create_task(sonos())
    await asyncio.sleep(0.05)
    writer = os.open(src, os.O_WRONLY | os.O_NONBLOCK)  # "go-librespot"
    audio = bytes(range(256)) * (RATE // 10 // 256) * 4  # ~0.4 s
    os.write(writer, audio[:60000])
    await asyncio.sleep(0.15)
    assert sum(len(c) for c in heard) > 0, "Sonos hears it at once"
    early = b""
    try:
        early = os.read(sink_fd, 1 << 20)
    except BlockingIOError:
        pass
    assert early == b"", "the rooms are still waiting for the delay"
    await asyncio.sleep(0.4)
    late = os.read(sink_fd, 1 << 20)
    assert late and audio.startswith(late[:1000]), "then the same audio reaches the rooms"
    await relay.stop()
    await asyncio.wait_for(listener, 1)
    os.close(writer)
    os.close(sink_fd)


async def test_zone_with_sonos_streams_to_it(lan: Lan, make_player) -> None:
    lan.spotify_follows = True
    a, b = await setup_household(make_player, ("10.0.0.1", "Pi 5"), ("10.0.0.2", "Pi 4"))
    fake = FakeSonos({"10.0.0.50": (PATIO, "Patio")})

    async def discover() -> set[str]:
        return {"10.0.0.50"}

    for p in (a, b):
        mgr = SonosManager(
            httpx.AsyncClient(transport=httpx.MockTransport(fake.handle)), discover=discover
        )
        mgr.on_change = p.engine.broadcast_if_changed
        p.engine.sonos = mgr
        await mgr.refresh(force=True)
    await settle(lan, [a, b])
    sonos_id = f"sonos-{PATIO}"
    res = await a.client.post(
        "/api/v2/zones", json={"name": "Out back", "members": [b.id, a.id, sonos_id]}
    )
    assert res.status_code == 200, res.text
    zid = res.json()["id"]
    await settle(lan, [a, b])
    conf = (b.settings.state_dir / "spotify-zones" / zid / "config.yml").read_text()
    assert f"zone-{zid}.fifo" in conf, "the zone's device writes into the relay's pipe"
    assert (b.settings.run_dir / f"zone-{zid}.fifo").exists()
    # Played in Spotify.
    lan.spotify[f"{b.ip}:{b.engine._zone_ports[zid]}"] = dict(SPOTIFY_PLAYING)
    for _ in range(4):
        await settle(lan, [a, b])
        if b.engine._zone_task is not None:
            await b.engine._zone_task
    assert b.engine.active_zone == zid
    assert b.engine._relays[zid].running
    assert a.engine.leader_id == b.id
    uri = fake.transport[PATIO]["uri"]
    assert uri == f"x-rincon-mp3radio://{b.ip}:8080/api/v2/zones/{zid}/stream.mp3"
    assert fake.transport[PATIO]["state"] == "PLAYING"
    # The slider moves: the relay follows.
    await a.client.put(
        f"/api/v2/zones/{zid}",
        json={"name": "Out back", "members": [b.id, a.id, sonos_id], "delay_ms": 4500},
    )
    await settle(lan, [a, b])
    assert b.engine._relays[zid].delay == 4.5
    # Stopped in Spotify: the Sonos stops; the relay keeps reading the pipe
    # (0.6.28: the zone's device must never wait for a reader).
    lan.spotify[f"{b.ip}:{b.engine._zone_ports[zid]}"] = {"stopped": True}
    await settle(lan, [a, b])
    assert b.engine.active_zone is None
    assert b.engine._relays[zid].running
    assert fake.transport[PATIO]["state"] == "STOPPED"
    await b.engine.stop()


async def test_adding_a_sonos_keeps_the_same_pipe(lan: Lan, make_player) -> None:
    """0.6.28: every zone writes into its own pipe read by its relay, so a
    Sonos joining changes only the relay's delay (no device restart, no
    device left writing into a pipe nobody reads)."""

    a, b = await setup_household(make_player, ("10.0.0.1", "Pi 5"), ("10.0.0.2", "Pi 4"))
    fake = FakeSonos({"10.0.0.50": (PATIO, "Patio")})

    async def discover() -> set[str]:
        return {"10.0.0.50"}

    for p in (a, b):
        mgr = SonosManager(
            httpx.AsyncClient(transport=httpx.MockTransport(fake.handle)), discover=discover
        )
        p.engine.sonos = mgr
        await mgr.refresh(force=True)
    await settle(lan, [a, b])
    res = await a.client.post("/api/v2/zones", json={"name": "Out back", "members": [b.id, a.id]})
    zid = res.json()["id"]
    await settle(lan, [a, b])
    conf_path = b.settings.state_dir / "spotify-zones" / zid / "config.yml"
    before = conf_path.read_text()
    assert f"zone-{zid}.fifo" in before
    assert b.engine._relays[zid].delay == 0.0, "no Sonos: straight through"
    await a.client.put(
        f"/api/v2/zones/{zid}", json={"name": "Out back", "members": [b.id, a.id, f"sonos-{PATIO}"]}
    )
    await settle(lan, [a, b])
    assert conf_path.read_text() == before
    assert b.engine._relays[zid].delay == 3.0
    await b.engine.stop()


def test_relay_reports_how_long_since_audio() -> None:
    import time

    relay = ZoneRelay("/nonexistent", "/nonexistent", delay=1.0)
    assert relay.idle_for() == 0.0
    relay.started_at = time.monotonic() - 30
    assert relay.idle_for() >= 30
    relay.last_audio_at = time.monotonic()
    assert relay.idle_for() < 1


async def _sonos_zone(lan: Lan, make_player):
    lan.spotify_follows = True
    a, b = await setup_household(make_player, ("10.0.0.1", "Pi 5"), ("10.0.0.2", "Pi 4"))
    fake = FakeSonos({"10.0.0.50": (PATIO, "Patio")})

    async def discover() -> set[str]:
        return {"10.0.0.50"}

    for p in (a, b):
        mgr = SonosManager(
            httpx.AsyncClient(transport=httpx.MockTransport(fake.handle)), discover=discover
        )
        p.engine.sonos = mgr
        await mgr.refresh(force=True)
    await settle(lan, [a, b])
    res = await a.client.post(
        "/api/v2/zones", json={"name": "Out back", "members": [b.id, a.id, f"sonos-{PATIO}"]}
    )
    zid = res.json()["id"]
    await settle(lan, [a, b])
    dev = f"{b.ip}:{b.engine._zone_ports[zid]}"
    lan.spotify[dev] = dict(SPOTIFY_PLAYING)
    for _ in range(4):
        await settle(lan, [a, b])
        if b.engine._zone_task is not None:
            await b.engine._zone_task
    assert b.engine.active_zone == zid
    assert fake.transport[PATIO]["state"] == "PLAYING"
    return a, b, fake, zid, dev


async def test_long_pause_stops_the_sonos_and_play_restarts_it(
    lan: Lan, make_player, monkeypatch
) -> None:
    from freesounderd import engine as engine_mod

    a, b, fake, zid, dev = await _sonos_zone(lan, make_player)
    monkeypatch.setattr(engine_mod, "ZONE_SONOS_PAUSE_STOP", 0.0)
    lan.spotify[dev]["paused"] = True
    await settle(lan, [a, b])
    await settle(lan, [a, b])
    assert b.engine.active_zone == zid, "paused is not over"
    assert fake.transport[PATIO]["state"] == "STOPPED"
    lan.spotify[dev]["paused"] = False
    await settle(lan, [a, b])
    assert fake.transport[PATIO]["state"] == "PLAYING", "played again: the Sonos follows"
    for p in (a, b):
        await p.engine.stop()


async def test_another_source_on_the_group_ends_the_zone(lan: Lan, make_player) -> None:
    a, b, fake, zid, _dev = await _sonos_zone(lan, make_player)
    res = await a.client.post(
        f"/api/v2/groups/{b.id}/radio", json={"url": "http://r/s", "name": "R FM"}
    )
    assert res.status_code == 200
    await settle(lan, [a, b])
    await settle(lan, [a, b])
    assert b.engine.source == "radio"
    assert b.engine.active_zone is None
    assert fake.transport[PATIO]["state"] == "STOPPED"
    for p in (a, b):
        await p.engine.stop()


async def test_stream_answers_a_head_check(lan: Lan, make_player) -> None:
    a, b, _fake, zid, _dev = await _sonos_zone(lan, make_player)
    res = await b.client.head(f"/api/v2/zones/{zid}/stream.mp3")
    assert res.status_code == 200 and res.headers["content-type"] == "audio/mpeg"
    assert (await a.client.head(f"/api/v2/zones/{zid}/stream.mp3")).status_code == 404
    for p in (a, b):
        await p.engine.stop()


async def test_players_share_the_sonos_they_reach(lan: Lan, make_player) -> None:
    a, b = await setup_household(make_player, ("10.0.0.1", "Pi 5"), ("10.0.0.2", "Pi 4"))
    a.engine.sonos.known_ips.add("192.168.1.18")
    await settle(lan, [a, b])
    assert "192.168.1.18" in b.engine.sonos.known_ips, "b's own search may be blocked"


async def test_deleting_a_playing_zone_stops_its_sonos(lan: Lan, make_player) -> None:
    a, b, fake, zid, _dev = await _sonos_zone(lan, make_player)
    assert (await a.client.delete(f"/api/v2/zones/{zid}")).status_code == 200
    await settle(lan, [a, b])
    await settle(lan, [a, b])
    assert b.engine.active_zone is None
    assert zid not in b.engine._relays
    assert fake.transport[PATIO]["state"] == "STOPPED"
    for p in (a, b):
        await p.engine.stop()
