"""Zones with Sonos speakers (0.6.23): one feed, two timings.

The zone's Spotify device writes into its own pipe. This relay reads it in
real time and

* sends the audio at once to the Sonos speakers, as an MP3 live stream
  (``GET /api/v2/zones/{id}/stream.mp3``); Sonos then plays it a few
  seconds later (its own buffer), and
* sends the same audio ``delay`` seconds later into snapserver's Spotify
  pipe, so the FreeSounder rooms play at about the same moment as the Sonos.

The delay is the zone's slider in the app. While Spotify is paused, the
Sonos stream gets silence so Sonos keeps the stream open.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import os
import time
from collections import deque
from collections.abc import AsyncIterator

logger = logging.getLogger(__name__)

RATE = 44100 * 2 * 2  # s16le stereo bytes per second
FRAME = 4
TICK = 0.02
IDLE_TICK = 0.1  # nothing playing: wake less often (several zones on a Pi Zero)
SILENCE_AFTER = 0.25  # no audio for this long: Sonos gets silence
MAX_DELAY = 8.0
LISTENER_QUEUE = 250  # ~5 s of 20 ms chunks per Sonos listener


def _frames(n: float) -> int:
    return max(0, int(n)) // FRAME * FRAME


class ZoneRelay:
    def __init__(self, source: str, sink: str, delay: float) -> None:
        self.source = source
        self.sink = sink
        self.delay = max(0.0, min(MAX_DELAY, delay))
        self._buf: deque[bytes] = deque()
        self._buffered = 0
        self._listeners: set[asyncio.Queue[bytes]] = set()
        self._task: asyncio.Task[None] | None = None
        self._src_fd: int | None = None
        self._sink_fd: int | None = None
        self.bytes_in = 0
        self.bytes_out = 0
        self.started_at: float | None = None
        self.last_audio_at: float | None = None

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self._task is None:
            self.started_at = time.monotonic()
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        for fd in (self._src_fd, self._sink_fd):
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
        self._src_fd = self._sink_fd = None
        for q in list(self._listeners):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(b"")  # end of stream
        self._listeners.clear()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def idle_for(self) -> float:
        """Seconds since audio last came from the zone's Spotify device."""

        since = self.last_audio_at or self.started_at
        return 0.0 if since is None else time.monotonic() - since

    def set_delay(self, seconds: float) -> None:
        self.delay = max(0.0, min(MAX_DELAY, seconds))

    # ------------------------------------------------------------ listeners
    async def listen(self) -> AsyncIterator[bytes]:
        """PCM chunks for one Sonos stream (ends when the relay stops)."""

        q: asyncio.Queue[bytes] = asyncio.Queue(LISTENER_QUEUE)
        self._listeners.add(q)
        try:
            while True:
                chunk = await q.get()
                if not chunk:
                    return
                yield chunk
        finally:
            self._listeners.discard(q)

    def _to_listeners(self, chunk: bytes) -> None:
        for q in list(self._listeners):
            if q.full():  # a stalled speaker: drop its oldest audio
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
            q.put_nowait(chunk)

    # ------------------------------------------------------------ pipes
    def _open_source(self) -> int | None:
        if self._src_fd is None:
            with contextlib.suppress(OSError):
                self._src_fd = os.open(self.source, os.O_RDONLY | os.O_NONBLOCK)
        return self._src_fd

    def _read(self, want: int) -> bytes:
        fd = self._open_source()
        if fd is None or want <= 0:
            return b""
        try:
            return os.read(fd, want)
        except BlockingIOError:
            return b""
        except OSError:
            with contextlib.suppress(OSError):
                os.close(fd)
            self._src_fd = None
            return b""

    def _write_sink(self, data: bytes) -> None:
        if self._sink_fd is None:
            try:
                # Non-blocking: fails (ENXIO) while snapserver is not reading.
                self._sink_fd = os.open(self.sink, os.O_WRONLY | os.O_NONBLOCK)
            except OSError:
                return
        try:
            os.write(self._sink_fd, data)
        except BlockingIOError:
            pass  # snapserver fell behind: drop rather than block
        except OSError as exc:
            if exc.errno in (errno.EPIPE, errno.EBADF):
                with contextlib.suppress(OSError):
                    os.close(self._sink_fd)
                self._sink_fd = None

    # ------------------------------------------------------------ delay line
    def feed(self, chunk: bytes) -> bytes:
        """Add new audio; return what is now older than the delay."""

        if chunk:
            self._buf.append(chunk)
            self._buffered += len(chunk)
        out = bytearray()
        keep = _frames(self.delay * RATE)
        while self._buffered > keep and self._buf:
            excess = self._buffered - keep
            head = self._buf[0]
            if len(head) <= excess:
                out += self._buf.popleft()
                self._buffered -= len(head)
            else:
                cut = _frames(excess)
                if cut == 0:
                    break
                out += head[:cut]
                self._buf[0] = head[cut:]
                self._buffered -= cut
        return bytes(out)

    async def _run(self) -> None:
        start = time.monotonic()
        taken = 0
        last_audio = time.monotonic() - 60
        last_loop = time.monotonic()
        # Be the pipe's reader at once: the zone's Spotify device waits for
        # one (and answers nothing meanwhile) before it plays.
        self._open_source()
        while True:
            await asyncio.sleep(TICK if time.monotonic() - last_audio < 1.0 else IDLE_TICK)
            now = time.monotonic()
            elapsed, last_loop = now - last_loop, now
            # Read in real time (go-librespot is paced by its pipe filling up).
            want = _frames((now - start) * RATE - taken)
            chunk = self._read(min(want, RATE))
            if chunk:
                chunk = chunk[: _frames(len(chunk))]
                taken += len(chunk)
                self.bytes_in += len(chunk)
                last_audio = now
                self.last_audio_at = now
                self._to_listeners(chunk)
            else:
                # Paused or between tracks: restart the clock on the next audio,
                # and keep the Sonos stream alive with silence.
                start, taken = now, 0
                if self._listeners and now - last_audio > SILENCE_AFTER:
                    self._to_listeners(bytes(_frames(RATE * min(elapsed, 0.5))))
            out = self.feed(chunk)
            if out:
                self.bytes_out += len(out)
                self._write_sink(out)


MP3_ARGS = ["-f", "s16le", "-ar", "44100", "-ac", "2", "-i", "pipe:0"]


async def mp3_stream(relay: ZoneRelay, ffmpeg: str) -> AsyncIterator[bytes]:
    """The relay's audio as MP3 (ffmpeg), for one Sonos speaker."""

    proc = await asyncio.create_subprocess_exec(
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        *MP3_ARGS,
        "-f",
        "mp3",
        "-b:a",
        "320k",
        "-id3v2_version",
        "0",
        "-write_xing",
        "0",
        "-flush_packets",
        "1",
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert proc.stdin is not None and proc.stdout is not None

    async def pump() -> None:
        assert proc.stdin is not None
        try:
            async for pcm in relay.listen():
                proc.stdin.write(pcm)
                await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with contextlib.suppress(OSError):
                proc.stdin.close()

    feeder = asyncio.create_task(pump())
    try:
        while True:
            data = await proc.stdout.read(8192)
            if not data:
                break
            yield data
    finally:
        feeder.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await feeder
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
