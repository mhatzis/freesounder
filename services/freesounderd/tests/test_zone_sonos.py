"""Zones with Sonos speakers (0.6.23): the delay relay and the Sonos stream."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import httpx

from freesounderd.sonos import SonosManager
from freesounderd.zone_relay import RATE, ZoneRelay
from freesounderd.zones import PORT_BASE, Zones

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
    lan.spotify[f"{b.ip}:{PORT_BASE}"] = dict(SPOTIFY_PLAYING)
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
    # Stopped in Spotify: relay and Sonos stop.
    lan.spotify[f"{b.ip}:{PORT_BASE}"] = None
    await settle(lan, [a, b])
    assert zid not in b.engine._relays
    assert fake.transport[PATIO]["state"] == "STOPPED"


async def test_adding_a_sonos_restarts_the_zone_device(lan: Lan, make_player) -> None:
    """0.6.27: adding a Sonos changed the device's pipe, but only the name
    was applied live; the device kept writing to snapserver's pipe and the
    Sonos relay got nothing (Sonos 'playing', no sound)."""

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
    unit = f"freesounder-spotify-zone@{zid}.service"
    assert b.engine.system.active.get(unit)
    lan.spotify[f"{b.ip}:{PORT_BASE}"] = {}  # the device answers
    # Renamed only: applied live, no restart.
    await a.client.put(f"/api/v2/zones/{zid}", json={"name": "Back", "members": [b.id, a.id]})
    await settle(lan, [a, b])
    assert ("systemctl", "restart", unit) not in b.engine.system.calls
    # The Sonos joins: new pipe, so the device must restart.
    await a.client.put(
        f"/api/v2/zones/{zid}", json={"name": "Back", "members": [b.id, a.id, f"sonos-{PATIO}"]}
    )
    await settle(lan, [a, b])
    assert ("systemctl", "restart", unit) in b.engine.system.calls
    conf = (b.settings.state_dir / "spotify-zones" / zid / "config.yml").read_text()
    assert f"zone-{zid}.fifo" in conf


def test_relay_reports_silence() -> None:
    relay = ZoneRelay("/nonexistent", "/nonexistent", delay=1.0)
    assert relay.silent_for() == 0.0
    relay.started_at = 0.0
    assert relay.silent_for() > 0
    relay.bytes_in = 10
    assert relay.silent_for() == 0.0
