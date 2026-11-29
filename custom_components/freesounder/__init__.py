"""FreeSounder: every room of a FreeSounder home as a Home Assistant media player."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import FreeSounderClient
from .const import DEFAULT_PORT
from .coordinator import FreeSounderCoordinator

PLATFORMS = [Platform.MEDIA_PLAYER]

type FreeSounderConfigEntry = ConfigEntry[FreeSounderCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: FreeSounderConfigEntry) -> bool:
    client = FreeSounderClient(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        entry.data.get(CONF_PORT, DEFAULT_PORT),
    )
    coordinator = FreeSounderCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.start_listening()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FreeSounderConfigEntry) -> bool:
    await entry.runtime_data.stop_listening()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
