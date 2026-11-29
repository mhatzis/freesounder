"""Each FreeSounder room as a media player.

Play/pause/next/seek act on the room's group (as in the FreeSounder app);
volume and mute are the room's own. Grouping uses Home Assistant's
join/unjoin. play_media plays radio favourites, Home Assistant media
(including text-to-speech) and any http(s) audio URL.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    BrowseError,
    BrowseMedia,
    MediaClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    async_process_play_media_url,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import FreeSounderConfigEntry
from .api import FreeSounderError
from .const import DOMAIN, SONOS_PREFIX
from .coordinator import FreeSounderCoordinator

RADIO_PREFIX = "radio:"
RADIO_ROOT = "radio_favourites"
VOLUME_STEP = 5

FEATURES = (
    MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.SEEK
    | MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.GROUPING
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.BROWSE_MEDIA
)

STATES = {
    "playing": MediaPlayerState.PLAYING,
    "paused": MediaPlayerState.PAUSED,
    "idle": MediaPlayerState.IDLE,
}

SOURCES = {
    "spotify": "Spotify",
    "airplay": "AirPlay",
    "radio": "Radio",
    "library": "Music library",
    "podcast": "Podcasts",
    "upnp": "UPnP / DLNA",
}


def _ours(room: dict[str, Any]) -> bool:
    return not room.get("is_group") and not str(room["id"]).startswith(SONOS_PREFIX)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FreeSounderConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def add_new() -> None:
        rooms = (coordinator.data or {}).get("rooms", {})
        new = [rid for rid, room in rooms.items() if _ours(room) and rid not in known]
        if new:
            known.update(new)
            async_add_entities(FreeSounderRoom(coordinator, rid) for rid in new)

    add_new()
    entry.async_on_unload(coordinator.async_add_listener(add_new))


class FreeSounderRoom(CoordinatorEntity[FreeSounderCoordinator], MediaPlayerEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = FEATURES
    _attr_media_image_remotely_accessible = False

    def __init__(self, coordinator: FreeSounderCoordinator, room_id: str) -> None:
        super().__init__(coordinator)
        self.room_id = room_id
        self._attr_unique_id = room_id
        room = self._room
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, room_id)},
            name=room.get("name") or room_id,
            manufacturer="FreeSounder",
            model=room.get("model"),
            sw_version=room.get("version"),
            configuration_url=room.get("url"),
        )

    # ------------------------------------------------------------ state
    @property
    def _room(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("rooms", {}).get(self.room_id, {})

    @property
    def _np(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("now_playing", {}).get(self.room_id, {})

    @property
    def _group(self) -> str:
        return str(self._room.get("group_id") or self.room_id)

    @property
    def available(self) -> bool:
        room = self._room
        return super().available and bool(room) and bool(room.get("available", True))

    @property
    def state(self) -> MediaPlayerState:
        state = self._np.get("state") or self._room.get("state") or "idle"
        return STATES.get(state, MediaPlayerState.IDLE)

    @property
    def volume_level(self) -> float | None:
        vol = self._room.get("volume")
        return None if vol is None else int(vol) / 100

    @property
    def is_volume_muted(self) -> bool | None:
        return bool(self._room.get("muted"))

    @property
    def source(self) -> str | None:
        src = self._np.get("source") or self._room.get("source")
        return SOURCES.get(src) if src and src != "none" else None

    @property
    def media_content_type(self) -> MediaType | None:
        if self._np.get("source") == "radio":
            return MediaType.CHANNEL
        if self._np.get("source") == "podcast":
            return MediaType.PODCAST
        return MediaType.MUSIC if self._np.get("title") else None

    @property
    def media_content_id(self) -> str | None:
        return self._np.get("uri") or self._np.get("station_name")

    @property
    def media_title(self) -> str | None:
        return self._np.get("title")

    @property
    def media_artist(self) -> str | None:
        return self._np.get("artist")

    @property
    def media_album_name(self) -> str | None:
        return self._np.get("album")

    @property
    def media_channel(self) -> str | None:
        return self._np.get("station_name")

    @property
    def media_image_url(self) -> str | None:
        return self._np.get("image_url") or self._np.get("station_image_url")

    @property
    def media_duration(self) -> int | None:
        dur = self._np.get("duration")
        return int(dur) if isinstance(dur, int | float) and dur > 0 else None

    @property
    def media_position(self) -> int | None:
        pos = self._np.get("position")
        return int(pos) if isinstance(pos, int | float) else None

    @property
    def media_position_updated_at(self) -> datetime | None:
        if self.media_position is None:
            return None
        return (self.coordinator.data or {}).get("np_at", {}).get(self.room_id)

    @property
    def group_members(self) -> list[str] | None:
        ids = self._room.get("member_ids") or [self.room_id]
        registry = er.async_get(self.hass)
        found = [registry.async_get_entity_id("media_player", DOMAIN, rid) for rid in ids]
        members = [eid for eid in found if eid]
        return members or None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        room = self._room
        return {
            "group_name": room.get("group_name"),
            "group_leader": room.get("leader_id") == self.room_id,
            "power_warning": room.get("power_warning"),
        }

    # ------------------------------------------------------------ commands
    async def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        try:
            result = await self.coordinator.client.request(method, path, body)
        except FreeSounderError as exc:
            raise HomeAssistantError(f"FreeSounder: {exc}") from exc
        return result

    async def _control(self, action: str) -> None:
        await self._call("POST", f"/groups/{self._group}/{action}", {})

    async def async_media_play(self) -> None:
        await self._control("play")

    async def async_media_pause(self) -> None:
        await self._control("pause")

    async def async_media_stop(self) -> None:
        await self._control("stop")

    async def async_media_next_track(self) -> None:
        await self._control("next")

    async def async_media_previous_track(self) -> None:
        await self._control("previous")

    async def async_media_seek(self, position: float) -> None:
        await self._call(
            "POST", f"/groups/{self._group}/seek", {"position_ms": int(position * 1000)}
        )

    async def _set_volume(self, volume: int | None = None, muted: bool | None = None) -> None:
        body: dict[str, Any] = {}
        if volume is not None:
            body["volume"] = max(0, min(100, volume))
        if muted is not None:
            body["muted"] = muted
        await self._call("POST", f"/rooms/{self.room_id}/volume", body)
        # Show it at once (the player's event follows a moment later).
        data = self.coordinator.data
        if data and self.room_id in data.get("rooms", {}):
            room = {**data["rooms"][self.room_id], **body}
            self.coordinator.async_set_updated_data(
                {**data, "rooms": {**data["rooms"], self.room_id: room}}
            )

    async def async_set_volume_level(self, volume: float) -> None:
        await self._set_volume(volume=round(volume * 100))

    async def async_volume_up(self) -> None:
        await self._set_volume(volume=int(self._room.get("volume", 0)) + VOLUME_STEP)

    async def async_volume_down(self) -> None:
        await self._set_volume(volume=int(self._room.get("volume", 0)) - VOLUME_STEP)

    async def async_mute_volume(self, mute: bool) -> None:
        await self._set_volume(muted=mute)

    def _room_ids(self, entity_ids: list[str]) -> list[str]:
        registry = er.async_get(self.hass)
        out = []
        for eid in entity_ids:
            entry = registry.async_get(eid)
            if entry is None or entry.platform != DOMAIN:
                raise HomeAssistantError(f"{eid} is not a FreeSounder room")
            out.append(entry.unique_id)
        return out

    async def async_join_players(self, group_members: list[str]) -> None:
        for rid in self._room_ids(group_members):
            if rid != self.room_id:
                await self._call("POST", f"/rooms/{rid}/join", {"room": self.room_id})
        await self.coordinator.async_request_refresh()

    async def async_unjoin_player(self) -> None:
        await self._call("POST", f"/rooms/{self.room_id}/leave", {})
        await self.coordinator.async_request_refresh()

    # ------------------------------------------------------------ media
    async def _favourites(self) -> list[dict[str, Any]]:
        favs = await self._call("GET", "/radio/favourites")
        return favs if isinstance(favs, list) else []

    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        gid = self._group
        if media_id.startswith(RADIO_PREFIX):
            uuid = media_id.removeprefix(RADIO_PREFIX)
            station = next(
                (f for f in await self._favourites() if f.get("stationuuid") == uuid),
                {"stationuuid": uuid},
            )
            await self._call("POST", f"/groups/{gid}/radio", station)
            return
        if media_source.is_media_source_id(media_id):
            item = await media_source.async_resolve_media(self.hass, media_id, self.entity_id)
            media_id = item.url
            media_type = item.mime_type
        url = async_process_play_media_url(self.hass, media_id)
        if not url.startswith(("http://", "https://")):
            raise HomeAssistantError(f"FreeSounder cannot play {media_id}")
        if media_type in (MediaType.CHANNEL, "radio"):
            await self._call("POST", f"/groups/{gid}/radio", {"url": url, "name": url})
        else:
            await self._call("POST", f"/groups/{gid}/url/play", {"url": url})

    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        if media_content_id == RADIO_ROOT:
            return await self._browse_radio()
        if media_content_id and media_source.is_media_source_id(media_content_id):
            return await media_source.async_browse_media(
                self.hass,
                media_content_id,
                content_filter=lambda item: item.media_content_type.startswith("audio/"),
            )
        if media_content_id not in (None, ""):
            raise BrowseError(f"Unknown item {media_content_id}")
        children = [
            BrowseMedia(
                title="Radio favourites",
                media_class=MediaClass.DIRECTORY,
                media_content_id=RADIO_ROOT,
                media_content_type=MediaType.CHANNELS,
                children_media_class=MediaClass.CHANNEL,
                can_play=False,
                can_expand=True,
            )
        ]
        sources = await media_source.async_browse_media(
            self.hass,
            None,
            content_filter=lambda item: item.media_content_type.startswith("audio/"),
        )
        children.extend(sources.children or [])
        return BrowseMedia(
            title="FreeSounder",
            media_class=MediaClass.DIRECTORY,
            media_content_id="",
            media_content_type="",
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _browse_radio(self) -> BrowseMedia:
        stations = [
            BrowseMedia(
                title=fav.get("name") or "Station",
                media_class=MediaClass.CHANNEL,
                media_content_id=f"{RADIO_PREFIX}{fav['stationuuid']}",
                media_content_type=MediaType.CHANNEL,
                can_play=True,
                can_expand=False,
                thumbnail=fav.get("favicon") or None,
            )
            for fav in await self._favourites()
            if fav.get("stationuuid")
        ]
        return BrowseMedia(
            title="Radio favourites",
            media_class=MediaClass.DIRECTORY,
            media_content_id=RADIO_ROOT,
            media_content_type=MediaType.CHANNELS,
            children_media_class=MediaClass.CHANNEL,
            can_play=False,
            can_expand=True,
            children=stations,
        )
