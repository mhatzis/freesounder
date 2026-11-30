"""Buttons on a Bluetooth speaker (AVRCP -> input events) control the room."""

import asyncio
import os
from pathlib import Path

from freesounderd.speaker_keys import _EVENT, EV_KEY, KeyFilter, SpeakerKeys, speaker_devices

from .conftest import Lan, settle
from .test_daemon import setup_household

PROC = """I: Bus=0019 Vendor=0001 Product=0001 Version=0100
N: Name="pwr_button"
H: Handlers=kbd event0
B: KEY=10000000000000 0

I: Bus=0005 Vendor=0000 Product=0000 Version=0000
N: Name="SOLSKYDD (AVRCP)"
P: Phys=b8:27:eb:00:00:01
H: Handlers=kbd event3
B: EV=100007
B: KEY=300 7800000000 e000000000000 0

I: Bus=0003 Vendor=046d Product=c52b Version=0111
N: Name="USB Mouse"
H: Handlers=mouse0 event4
B: KEY=1f0000 0 0 0 0
"""


def test_finds_only_the_bluetooth_speaker() -> None:
    found = speaker_devices(PROC)
    assert [(d.path, d.name) for d in found] == [("/dev/input/event3", "SOLSKYDD (AVRCP)")]


def test_play_press_after_connect_is_ignored_then_works() -> None:
    f = KeyFilter()
    f.opened("ev", 100.0)
    assert f.key("ev", 200, 101.0) is None, "speakers send PLAY by themselves on connect"
    assert f.key("ev", 200, 104.0) == "toggle"
    assert f.key("ev", 201, 104.1) is None, "PLAY+PAUSE for one press counts once"
    assert f.key("ev", 201, 105.0) == "toggle"
    assert f.key("ev", 163, 105.1) == "next"
    assert f.key("ev", 165, 106.0) == "previous"
    assert f.key("ev", 115, 106.1) == "volume_up"
    assert f.key("ev", 115, 106.2) == "volume_up", "held volume keeps stepping"
    assert f.key("ev", 30, 107.0) is None, "letters etc. are not ours"


async def test_events_from_the_device_run_actions(tmp_path: Path) -> None:
    done: list[str] = []

    async def act(action: str) -> None:
        done.append(action)

    keys = SpeakerKeys(act, proc_devices=tmp_path / "missing")
    keys._filter.settle = 0
    r, w = os.pipe()
    os.set_blocking(r, False)
    keys._fds["ev"] = r
    keys._names["ev"] = "SOLSKYDD"
    asyncio.get_running_loop().add_reader(r, keys._readable, "ev")
    os.write(w, _EVENT.pack(0, 0, EV_KEY, 163, 1) + _EVENT.pack(0, 0, EV_KEY, 163, 0))
    for _ in range(20):
        await asyncio.sleep(0.01)
        if done:
            break
    await keys.stop()
    os.close(w)
    assert done == ["next"]
    assert keys.recent[-1]["action"] == "next"


async def test_speaker_volume_and_play_keys_drive_the_room(lan: Lan, make_player) -> None:
    (a,) = await setup_household(make_player, ("10.0.0.1", "Pi 5"))
    await settle(lan, [a])
    a.engine.group["volume"] = 40
    await a.engine.speaker_key("volume_up")
    assert a.engine.group["volume"] == 45
    await a.engine.speaker_key("volume_down")
    await a.engine.speaker_key("volume_down")
    assert a.engine.group["volume"] == 35
    await a.engine.speaker_key("mute")
    assert a.engine.group["muted"] is True

    sent: list[tuple[str, str]] = []

    async def control(gid: str, action: str) -> None:
        sent.append((gid, action))

    a.engine.control = control  # type: ignore[method-assign]
    await a.engine.speaker_key("toggle")
    await a.engine.speaker_key("next")
    assert sent == [(a.id, "toggle"), (a.id, "next")], "goes to the room's group leader"
