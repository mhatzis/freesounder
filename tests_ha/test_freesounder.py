"""The FreeSounder integration inside Home Assistant."""

from __future__ import annotations

import asyncio
from ipaddress import ip_address

from custom_components.freesounder.const import DOMAIN
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry


async def _setup(hass: HomeAssistant, player) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="hh-1",
        data={"host": "127.0.0.1", "port": player.port, "household": "hh-1"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _settle(hass: HomeAssistant) -> None:
    for _ in range(10):
        await asyncio.sleep(0.02)
        await hass.async_block_till_done()


async def test_user_flow_adds_the_home(hass: HomeAssistant, player) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "port": player.port}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Hatzis Home"
    assert result["result"].unique_id == "hh-1"


async def test_user_flow_bad_address(hass: HomeAssistant, socket_enabled) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "port": 1}
    )
    assert result["errors"] == {"base": "cannot_connect"}


def _zc(port: int, state: str = "ready") -> ZeroconfServiceInfo:
    return ZeroconfServiceInfo(
        ip_address=ip_address("127.0.0.1"),
        ip_addresses=[ip_address("127.0.0.1")],
        hostname="lounge.local.",
        name="Lounge._freesounder._tcp.local.",
        port=port,
        type="_freesounder._tcp.local.",
        properties={"hh": "hh-1", "state": state, "id": "lounge"},
    )


async def test_discovered_player_asks_then_adds(hass: HomeAssistant, player) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=_zc(player.port)
    )
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # A second player of the same home is not offered again.
    again = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=_zc(player.port)
    )
    assert again["reason"] == "already_configured"


async def test_unclaimed_player_is_ignored(hass: HomeAssistant, socket_enabled) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=_zc(1, "unclaimed")
    )
    assert result["reason"] == "not_set_up"


async def test_rooms_become_media_players(hass: HomeAssistant, player) -> None:
    await _setup(hass, player)
    lounge = hass.states.get("media_player.lounge")
    assert lounge is not None
    assert lounge.state == "playing"
    assert lounge.attributes["media_title"] == "Song A"
    assert lounge.attributes["media_artist"] == "Artist A"
    assert lounge.attributes["volume_level"] == 0.4
    assert lounge.attributes["source"] == "Radio"
    assert hass.states.get("media_player.kitchen").state == "idle"
    assert hass.states.get("media_player.sonos_bedroom") is None, "left to the Sonos integration"


async def test_controls_go_to_the_group_and_volume_to_the_room(hass: HomeAssistant, player) -> None:
    await _setup(hass, player)
    await hass.services.async_call(
        "media_player", "media_pause", {"entity_id": "media_player.lounge"}, blocking=True
    )
    await hass.services.async_call(
        "media_player",
        "volume_set",
        {"entity_id": "media_player.kitchen", "volume_level": 0.6},
        blocking=True,
    )
    assert ("POST", "groups/lounge/pause", {}) in player.calls
    assert ("POST", "rooms/kitchen/volume", {"volume": 60}) in player.calls
    assert hass.states.get("media_player.kitchen").attributes["volume_level"] == 0.6


async def test_live_events_update_now_playing_and_grouping(hass: HomeAssistant, player) -> None:
    await _setup(hass, player)
    await _settle(hass)
    await player.push(
        "now_playing",
        {"player_id": "kitchen", "group_id": "lounge", "state": "playing", "title": "Song B"},
    )
    for room in player.rooms[:2]:
        room["member_ids"] = ["lounge", "kitchen"]
        room["group_id"] = "lounge"
    await player.push_rooms()
    await _settle(hass)
    kitchen = hass.states.get("media_player.kitchen")
    assert kitchen.state == "playing" and kitchen.attributes["media_title"] == "Song B"
    assert kitchen.attributes["group_members"] == ["media_player.lounge", "media_player.kitchen"]


async def test_join_and_unjoin(hass: HomeAssistant, player) -> None:
    await _setup(hass, player)
    await hass.services.async_call(
        "media_player",
        "join",
        {"entity_id": "media_player.lounge", "group_members": ["media_player.kitchen"]},
        blocking=True,
    )
    assert ("POST", "rooms/kitchen/join", {"room": "lounge"}) in player.calls
    await hass.services.async_call(
        "media_player", "unjoin", {"entity_id": "media_player.kitchen"}, blocking=True
    )
    assert ("POST", "rooms/kitchen/leave", {}) in player.calls


async def test_play_radio_favourite_and_url(hass: HomeAssistant, player) -> None:
    await _setup(hass, player)
    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": "media_player.kitchen",
            "media_content_id": "radio:u-1",
            "media_content_type": "channel",
        },
        blocking=True,
    )
    assert ("POST", "groups/kitchen/radio", player.favourites[0]) in player.calls
    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": "media_player.kitchen",
            "media_content_id": "http://example.com/doorbell.mp3",
            "media_content_type": "music",
        },
        blocking=True,
    )
    assert (
        "POST",
        "groups/kitchen/url/play",
        {"url": "http://example.com/doorbell.mp3"},
    ) in player.calls


async def test_browse_shows_radio_favourites(hass: HomeAssistant, player, hass_ws_client) -> None:
    assert await async_setup_component(hass, "media_source", {})
    await _setup(hass, player)
    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.lounge",
            "media_content_id": "radio_favourites",
            "media_content_type": "channels",
        }
    )
    msg = await client.receive_json()
    assert msg["success"], msg
    assert [c["title"] for c in msg["result"]["children"]] == ["Triple J"]
    assert msg["result"]["children"][0]["media_content_id"] == "radio:u-1"


async def test_unload(hass: HomeAssistant, player) -> None:
    entry = await _setup(hass, player)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
