"""Keeps the home's rooms and now playing up to date (live push, polling fallback)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import FreeSounderClient, FreeSounderError, wait_backoff
from .const import DOMAIN, POLL_SECONDS

_LOGGER = logging.getLogger(__name__)


class FreeSounderCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """data = {"rooms": {id: room}, "now_playing": {id: np}, "np_at": {id: datetime}}"""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: FreeSounderClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=POLL_SECONDS),
        )
        self.client = client
        self._listener: asyncio.Task[None] | None = None

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            snap = await self.client.snapshot()
        except FreeSounderError as exc:
            raise UpdateFailed(str(exc)) from exc
        now = dt_util.utcnow()
        snap["np_at"] = dict.fromkeys(snap["now_playing"], now)
        return snap

    # ------------------------------------------------------------ live events
    def start_listening(self) -> None:
        if self._listener is None:
            self._listener = self.config_entry.async_create_background_task(
                self.hass, self._listen_forever(), f"{DOMAIN} events"
            )

    async def stop_listening(self) -> None:
        if self._listener is not None:
            self._listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listener
            self._listener = None

    async def _listen_forever(self) -> None:
        attempt = 0
        while True:
            try:
                await self.client.listen(self._on_event)
                attempt = 0
            except Exception as exc:  # noqa: BLE001 - keep trying whatever happened
                _LOGGER.debug("FreeSounder live connection lost: %s", exc)
            attempt += 1
            # A poll also moves the client to another player if this one is gone.
            await self.async_request_refresh()
            await wait_backoff(attempt)

    def _on_event(self, event: str, payload: Any) -> None:
        data = self.data or {"rooms": {}, "now_playing": {}, "np_at": {}}
        if event == "rooms" and isinstance(payload, list):
            self.client.learn(payload)
            data = {**data, "rooms": {r["id"]: r for r in payload}}
        elif event == "now_playing" and isinstance(payload, dict) and payload.get("player_id"):
            pid = payload["player_id"]
            data = {
                **data,
                "now_playing": {**data["now_playing"], pid: payload},
                "np_at": {**data.get("np_at", {}), pid: dt_util.utcnow()},
            }
        else:
            return
        self.async_set_updated_data(data)
