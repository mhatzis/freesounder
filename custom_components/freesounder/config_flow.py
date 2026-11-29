"""Set up FreeSounder: found automatically on the network, or by a player's address.

One entry per FreeSounder home (the household id): any player gives the
whole home, so the other players found later are not added again.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.helpers.aiohttp_client import async_get_clientsession

try:
    from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
except ImportError:  # Home Assistant before 2025.1
    from homeassistant.components.zeroconf import ZeroconfServiceInfo  # type: ignore[no-redef]

from .api import FreeSounderClient, FreeSounderError
from .const import CONF_HOUSEHOLD, DEFAULT_PORT, DOMAIN


class FreeSounderConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._host: str | None = None
        self._port: int = DEFAULT_PORT
        self._name: str = "FreeSounder"
        self._household: str | None = None

    async def _read_home(self, host: str, port: int) -> dict[str, Any]:
        client = FreeSounderClient(async_get_clientsession(self.hass), host, port)
        return await client.info()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            port = user_input.get(CONF_PORT, DEFAULT_PORT)
            try:
                info = await self._read_home(host, port)
            except FreeSounderError:
                errors["base"] = "cannot_connect"
            else:
                home = info.get("household") or {}
                if not home.get("id"):
                    errors["base"] = "not_set_up"
                else:
                    await self.async_set_unique_id(home["id"])
                    self._abort_if_unique_id_configured()
                    return self._create(host, port, home)
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=(user_input or {}).get(CONF_HOST, "")): str,
                vol.Optional(CONF_PORT, default=DEFAULT_PORT): int,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> ConfigFlowResult:
        props = discovery_info.properties or {}
        household = props.get("hh") or ""
        if props.get("state") != "ready" or not household:
            return self.async_abort(reason="not_set_up")
        await self.async_set_unique_id(household)
        self._abort_if_unique_id_configured()
        self._host = str(discovery_info.ip_address)
        self._port = discovery_info.port or DEFAULT_PORT
        self._household = household
        try:
            info = await self._read_home(self._host, self._port)
        except FreeSounderError:
            return self.async_abort(reason="cannot_connect")
        self._name = (info.get("household") or {}).get("name") or "FreeSounder"
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._host is not None and self._household is not None
        if user_input is not None:
            return self._create(self._host, self._port, {"id": self._household, "name": self._name})
        return self.async_show_form(
            step_id="confirm", description_placeholders={"name": self._name}
        )

    def _create(self, host: str, port: int, home: dict[str, Any]) -> ConfigFlowResult:
        return self.async_create_entry(
            title=home.get("name") or "FreeSounder",
            data={CONF_HOST: host, CONF_PORT: port, CONF_HOUSEHOLD: home["id"]},
        )
