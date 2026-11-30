"""JSON models for the freesounderd v2 API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

# Audio boards selectable in room settings. "auto" covers HATs with an ID
# EEPROM (most HiFiBerry, Raspberry Pi / IQaudio boards): the firmware loads
# their overlay itself. The rest need an overlay (see apply-dac-overlay).
DacChoice = Literal[
    "auto",
    "none",
    "dacplus",
    "digiampplus",
    "iqaudio-dacplus",
    "iqaudio-digiampplus",
    "hifiberry-dacplus",
    "pifi-dacplus",
    "hifiberry-amp2",
    "hifiberry-amp3",
    "hifiberry-amp4",
    "hifiberry-amp4pro",
    "hifiberry-amp100",
    "hifiberry-dac",
    "pcm5122-amp",
    "max98357a",
    "justboom-dac",
    "wm8960",
]
DAC_CHOICES: tuple[str, ...] = DacChoice.__args__  # type: ignore[attr-defined]
# Boards that drive speakers directly (power amplifiers).
AMP_CHOICES: frozenset[str] = frozenset(
    {
        "digiampplus",
        "iqaudio-digiampplus",
        "hifiberry-amp2",
        "hifiberry-amp3",
        "hifiberry-amp4",
        "hifiberry-amp4pro",
        "hifiberry-amp100",
        "pcm5122-amp",
        "max98357a",
    }
)
# Default room volume limit with an amplifier board (passive speakers).
AMP_VOLUME_LIMIT = 80


def is_amp(dac: str | None, hat: str | None = None) -> bool:
    """True for an amplifier board, chosen in settings or detected by its EEPROM."""

    if dac in AMP_CHOICES:
        return True
    product = (hat or "").lower()
    return dac in (None, "auto") and "amp" in product


PlayerState = Literal["unclaimed", "ready"]
SourceName = Literal["none", "radio", "spotify", "airplay"]


class PlayerSettings(BaseModel):
    """Per-room playback and hardware settings (applied on this player only)."""

    name: str = "FreeSounder"
    volume_limit: int = Field(default=100, ge=1, le=100)
    bass: float = Field(default=0, ge=-10, le=10)
    treble: float = Field(default=0, ge=-10, le=10)
    balance: float = Field(default=0, ge=-10, le=10)
    loudness: bool = False
    dac: DacChoice = "auto"
    dac_reboot_required: bool = False
    # Set once the amplifier default volume limit has been applied, so a
    # limit the user chooses afterwards is never overwritten.
    amp_limit_applied: bool = False


class PlayerSettingsPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    volume_limit: int | None = Field(default=None, ge=1, le=100)
    bass: float | None = Field(default=None, ge=-10, le=10)
    treble: float | None = Field(default=None, ge=-10, le=10)
    balance: float | None = Field(default=None, ge=-10, le=10)
    loudness: bool | None = None
    dac: DacChoice | None = None


class HouseholdSecret(BaseModel):
    """Household identity. The key never leaves players (peer-to-peer only)."""

    id: str
    key: str
    name: str = "Home"


class PeerHint(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    ip: str = Field(min_length=1, max_length=64)
    port: int = Field(default=8080, ge=1, le=65535)


class SetupBody(BaseModel):
    """First setup of an unclaimed player: the room name, optionally a household.

    With no household the player creates a new one. A player that is already
    part of a household passes it when it adopts a new player.
    """

    room: str = Field(min_length=1, max_length=40)
    household: HouseholdSecret | None = None
    # Addresses of existing household members, from the adopting player, so the
    # new player can reach them without mDNS. Verified before use.
    peers: list[PeerHint] = Field(default_factory=list)


class AdoptBody(BaseModel):
    """Ask this (set up) player to set up a new player into its household."""

    url: str | None = None
    ip: str | None = None
    id: str | None = Field(default=None, max_length=64)
    room: str = Field(min_length=1, max_length=40)


class VolumeBody(BaseModel):
    volume: int | None = Field(default=None, ge=0, le=100)
    muted: bool | None = None


class GroupMembersBody(BaseModel):
    members: list[str]


class JoinCodeBody(BaseModel):
    code: str = Field(min_length=1, max_length=20)


class LeaveBody(BaseModel):
    """Leave a group. [keep]: the room that should lead what remains."""

    keep: str | None = None


class JoinBody(BaseModel):
    """Join a group: the target is a group id or any room id in that group."""

    group: str | None = None
    room: str | None = None


class RadioPlayBody(BaseModel):
    stationuuid: str | None = None
    url: str | None = None
    name: str | None = None
    favicon: str | None = None


class SpotifyLoginBody(BaseModel):
    """The app's Spotify Web API token, used once so go-librespot signs in."""

    username: str = Field(min_length=1, max_length=200)
    access_token: str = Field(min_length=10, max_length=4096, repr=False)


class SpotifyPlayBody(BaseModel):
    uri: str = Field(min_length=8, max_length=200)
    skip_to_uri: str | None = Field(default=None, max_length=200)
    position_ms: int | None = Field(default=None, ge=0)


class SpotifyContextBody(BaseModel):
    uri: str = Field(min_length=8, max_length=200)


class AirplayVolumeBody(BaseModel):
    airplay_db: float = Field(ge=-144, le=0)


class ZoneBody(BaseModel):
    """A zone: rooms that show in Spotify as one speaker (0.6.22)."""

    name: str = Field(min_length=1, max_length=40)
    members: list[str] = Field(min_length=2, max_length=32)
    # Zones with Sonos speakers (0.6.23): how much later the FreeSounder rooms
    # play, to line up with Sonos' own stream buffer.
    delay_ms: int | None = Field(default=None, ge=0, le=8000)


class SeekBody(BaseModel):
    position_ms: int = Field(ge=0)


class RadioStation(BaseModel):
    stationuuid: str
    name: str
    url: str | None = None
    url_resolved: str | None = None
    favicon: str | None = None
    country: str | None = None
    countrycode: str | None = None
    tags: str | None = None
    codec: str | None = None
    bitrate: int | None = None
    votes: int | None = None


class NowPlaying(BaseModel):
    """Matches the app's NowPlaying model (plus source fields)."""

    player_id: str
    group_id: str
    source: SourceName = "none"
    state: Literal["idle", "playing", "paused"] = "idle"
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    image_url: str | None = None
    position: float | None = None
    duration: float | None = None
    station: dict[str, Any] | None = None


class Room(BaseModel):
    """One player as seen by the app (matches the app's Room model)."""

    id: str
    name: str
    available: bool = True
    volume: int = 50
    muted: bool = False
    group_id: str
    is_group: bool = False
    member_ids: list[str] = []
    state: str = "idle"
    leader_id: str
    model: str | None = None
    ip: str | None = None
    port: int = 8080
    url: str | None = None
    hostname: str | None = None
    version: str | None = None
    source: SourceName = "none"


class Group(BaseModel):
    id: str
    name: str
    leader_id: str
    member_ids: list[str]
    volume: int
    muted: bool = False
    source: SourceName = "none"
    state: str = "idle"


class Health(BaseModel):
    status: Literal["ok"] = "ok"
    version: str
    state: PlayerState
    id: str
    api: str = "v2"


class SshDeveloperBody(BaseModel):
    enabled: bool
    confirm: bool = False
    public_key: str | None = None


SSH_API_WARNING = (
    "The player API has no authentication on the LAN in this alpha. Anyone on "
    "this network can call this endpoint with confirm=true."
)


class SshDeveloperStatus(BaseModel):
    enabled: bool
    username: str = "developer"
    hostname: str
    port: int = 22
    command: str | None = None
    password: str | None = None
    # True when the image has a fixed developer password (set from a build
    # secret); the password is then not sent, the app says so instead.
    password_fixed: bool = False
    expires: str = "reboot"
    warning: str = SSH_API_WARNING


# Bluetooth speaker output (experimental feature).
class BtScanBody(BaseModel):
    seconds: float = Field(default=8.0, ge=2, le=20)


class BtConnectBody(BaseModel):
    mac: str = Field(min_length=17, max_length=17)
    name: str | None = Field(default=None, max_length=80)


class BtOutputBody(BaseModel):
    enabled: bool


class BtLatencyBody(BaseModel):
    latency_ms: int = Field(ge=0, le=1000)


class BtKeepaliveBody(BaseModel):
    enabled: bool


class BtQualityBody(BaseModel):
    quality: Literal["high", "robust"]


class LibraryShareBody(BaseModel):
    kind: str = Field(max_length=8)
    host: str | None = Field(default=None, max_length=253)
    share: str | None = Field(default=None, max_length=255)
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=256)
    domain: str | None = Field(default=None, max_length=128)
    name: str | None = Field(default=None, max_length=60)
    uuid: str | None = Field(default=None, max_length=64)
    player_id: str | None = Field(default=None, max_length=64)

    def __repr__(self) -> str:  # never show the password in logs or tracebacks
        return f"LibraryShareBody(kind={self.kind!r}, host={self.host!r}, share={self.share!r})"

    __str__ = __repr__


class LibraryTrack(BaseModel):
    uri: str = Field(min_length=1, max_length=2048)
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration: float | None = None


class LibraryPlayBody(BaseModel):
    host: str | None = Field(default=None, max_length=64)
    tracks: list[LibraryTrack] = Field(min_length=1, max_length=500)
    start: int = Field(default=0, ge=0)
    context_name: str | None = Field(default=None, max_length=200)


class PodcastEpisodeBody(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    url: str = Field(min_length=8, max_length=4096)
    title: str | None = None
    image: str | None = None
    duration: float | None = None


class PodcastInfoBody(BaseModel):
    feed: str | None = Field(default=None, max_length=4096)
    title: str | None = Field(default=None, max_length=300)
    author: str | None = Field(default=None, max_length=300)
    image: str | None = Field(default=None, max_length=4096)


class PodcastPlayBody(BaseModel):
    episode: PodcastEpisodeBody
    podcast: PodcastInfoBody = Field(default_factory=PodcastInfoBody)
    position: float | None = Field(default=None, ge=0)
