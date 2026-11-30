"""Buttons on a Bluetooth speaker control the room it plays for.

When a speaker connects, BlueZ turns its AVRCP button presses (play/pause,
next, previous, volume) into key events on an input device named after the
speaker (``/dev/input/event*``, bus 0005 = Bluetooth). We read those keys and
send them to the room's group, the same as the app's buttons.

Multi-press (2 presses = next, 3 = previous on IKEA SOLSKYDD and most other
speakers) is decoded by the speaker itself, which sends NEXT/PREVIOUS.

Every key is logged (``speaker key: ...``) so Diagnostics shows what a
speaker really sends.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import struct
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

EV_KEY = 1
_EVENT = struct.Struct("llHHi")  # struct input_event on 64-bit Linux
BUS_BLUETOOTH = 0x0005

# linux/input-event-codes.h -> what the room should do.
KEYS: dict[int, str] = {
    164: "toggle",  # KEY_PLAYPAUSE
    200: "toggle",  # KEY_PLAYCD (AVRCP PLAY)
    201: "toggle",  # KEY_PAUSECD (AVRCP PAUSE)
    207: "toggle",  # KEY_PLAY
    119: "toggle",  # KEY_PAUSE
    166: "pause",  # KEY_STOPCD
    163: "next",  # KEY_NEXTSONG (AVRCP FORWARD)
    165: "previous",  # KEY_PREVIOUSSONG (AVRCP BACKWARD)
    115: "volume_up",  # KEY_VOLUMEUP
    114: "volume_down",  # KEY_VOLUMEDOWN
    113: "mute",  # KEY_MUTE
}
WATCHED = set(KEYS)

VOLUME_STEP = 5
# Many speakers send PLAY by themselves when they connect: ignore keys for a
# moment after the input device appears.
SETTLE_AFTER_CONNECT = 3.0
# One physical press must not be counted twice (some speakers send both
# PLAY and PAUSE, or repeat a press within a few milliseconds).
DEBOUNCE = 0.35


@dataclass
class InputDevice:
    path: str
    name: str


def _key_bits(words: str) -> int:
    bits = 0
    for word in words.split():
        bits = (bits << 64) | int(word, 16)
    return bits


def speaker_devices(proc_devices: str) -> list[InputDevice]:
    """Bluetooth input devices that have media keys (/proc/bus/input/devices)."""

    found: list[InputDevice] = []
    for block in proc_devices.strip().split("\n\n"):
        ident = re.search(r"^I: Bus=([0-9a-fA-F]+)", block, re.M)
        name = re.search(r'^N: Name="(.*)"$', block, re.M)
        handlers = re.search(r"^H: Handlers=(.*)$", block, re.M)
        keys = re.search(r"^B: KEY=(.*)$", block, re.M)
        if not (ident and handlers and keys):
            continue
        label = name.group(1) if name else ""
        if int(ident.group(1), 16) != BUS_BLUETOOTH and "AVRCP" not in label:
            continue
        bits = _key_bits(keys.group(1))
        if not any(bits >> code & 1 for code in WATCHED):
            continue
        for handler in handlers.group(1).split():
            if handler.startswith("event"):
                found.append(InputDevice(f"/dev/input/{handler}", label))
    return found


@dataclass
class KeyFilter:
    """Turns raw key-down events into actions (settle time + debounce)."""

    settle: float = SETTLE_AFTER_CONNECT
    debounce: float = DEBOUNCE
    opened_at: dict[str, float] = field(default_factory=dict)
    last: dict[str, tuple[str, float]] = field(default_factory=dict)

    def opened(self, path: str, now: float) -> None:
        self.opened_at[path] = now

    def closed(self, path: str) -> None:
        self.opened_at.pop(path, None)
        self.last.pop(path, None)

    def key(self, path: str, code: int, now: float) -> str | None:
        action = KEYS.get(code)
        if action is None:
            return None
        if now - self.opened_at.get(path, 0.0) < self.settle:
            return None
        prev = self.last.get(path)
        # Volume keys repeat on purpose (hold to keep going): only play/pause
        # style keys are debounced.
        if prev and prev[0] == action and not action.startswith("volume"):
            if now - prev[1] < self.debounce:
                return None
        self.last[path] = (action, now)
        return action


Action = Callable[[str], Awaitable[None]]


class SpeakerKeys:
    """Watches Bluetooth speaker input devices and runs ``act(action)``."""

    def __init__(
        self,
        act: Action,
        *,
        proc_devices: Path = Path("/proc/bus/input/devices"),
        rescan: float = 2.0,
    ) -> None:
        self._act = act
        self._proc = proc_devices
        self._rescan = rescan
        self._fds: dict[str, int] = {}
        self._names: dict[str, str] = {}
        self._filter = KeyFilter()
        self._task: asyncio.Task[None] | None = None
        self._busy: set[asyncio.Task[None]] = set()
        self.recent: list[dict[str, object]] = []

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._watch())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        for path in list(self._fds):
            self._close(path)

    def _scan(self) -> None:
        try:
            text = self._proc.read_text()
        except OSError:
            return
        current = {d.path: d.name for d in speaker_devices(text)}
        for path in list(self._fds):
            if path not in current:
                self._close(path)
        for path, name in current.items():
            if path in self._fds:
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError as exc:
                logger.warning("speaker keys: cannot open %s (%s): %s", path, name, exc)
                continue
            self._fds[path] = fd
            self._names[path] = name
            self._filter.opened(path, time.monotonic())
            asyncio.get_running_loop().add_reader(fd, self._readable, path)
            logger.info("speaker keys: listening to %s on %s", name or "speaker", path)

    def _close(self, path: str) -> None:
        fd = self._fds.pop(path, None)
        name = self._names.pop(path, "")
        self._filter.closed(path)
        if fd is None:
            return
        with contextlib.suppress(RuntimeError, ValueError):
            asyncio.get_running_loop().remove_reader(fd)
        with contextlib.suppress(OSError):
            os.close(fd)
        logger.info("speaker keys: %s gone (%s)", name or "speaker", path)

    def _readable(self, path: str) -> None:
        fd = self._fds.get(path)
        if fd is None:
            return
        try:
            data = os.read(fd, _EVENT.size * 32)
        except BlockingIOError:
            return
        except OSError:
            self._close(path)
            return
        if not data:
            self._close(path)
            return
        for off in range(0, len(data) - _EVENT.size + 1, _EVENT.size):
            _s, _us, etype, code, value = _EVENT.unpack_from(data, off)
            if etype != EV_KEY or value == 0:
                continue  # key-up; value 2 = auto-repeat (held key)
            self.handle(path, code, value)

    def handle(self, path: str, code: int, value: int = 1) -> str | None:
        name = self._names.get(path, "")
        if value == 2 and not KEYS.get(code, "").startswith("volume"):
            return None
        action = self._filter.key(path, code, time.monotonic())
        logger.info("speaker key: %s code=%d -> %s", name or path, code, action or "ignored")
        self.recent = [*self.recent[-19:], {"at": time.time(), "code": code, "action": action}]
        if action is not None:
            task = asyncio.get_running_loop().create_task(self._run(action))
            self._busy.add(task)
            task.add_done_callback(self._busy.discard)
        return action

    async def _run(self, action: str) -> None:
        try:
            await self._act(action)
        except Exception as exc:  # noqa: BLE001 - a button must never crash the daemon
            logger.warning("speaker key %s failed: %s", action, exc)

    async def _watch(self) -> None:
        while True:
            self._scan()
            await asyncio.sleep(self._rescan)
