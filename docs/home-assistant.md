# Home Assistant

FreeSounder comes with a Home Assistant integration
(`custom_components/freesounder`). Every room in your FreeSounder home
shows up as a media player.

## Install

**With HACS:** HACS → ⋮ → Custom repositories → add
`https://github.com/mhatzis/freesounder` with type **Integration** → install
**FreeSounder** → restart Home Assistant.

**By hand:** copy `custom_components/freesounder` into the
`custom_components` folder of your Home Assistant configuration, then restart.

Home Assistant then finds the players by itself (Settings → Devices &
services → *Discovered*). Or add it yourself: **Add integration →
FreeSounder** and type the address of any player. One entry covers the whole
home: any player answers for all rooms, and if that player is switched off the
integration moves to another one.

Players must be on the same network as Home Assistant and set up in the
FreeSounder app first.

## What you get

| In Home Assistant | On FreeSounder |
|---|---|
| Play, pause, stop, next, previous, seek | The room's group (like the app) |
| Volume, mute, volume up/down | That room only |
| Now playing, artwork, source (Spotify, AirPlay, radio, ...) | Live (pushed from the player) |
| `media_player.join` / `unjoin` | Grouping rooms |
| Media browser: **Radio favourites** | Your favourites from the app |
| `play_media` with Home Assistant media, text-to-speech or an http(s) URL | Played once on the room's group |

Sonos rooms that FreeSounder controls are left out here: use Home
Assistant's own Sonos integration for them.

### Examples

Play a radio favourite in the kitchen in the morning:

```yaml
action: media_player.play_media
target:
  entity_id: media_player.kitchen
data:
  media_content_id: radio:<stationuuid>   # pick it in the media browser
  media_content_type: channel
```

Announce something:

```yaml
action: tts.speak
target:
  entity_id: tts.home_assistant_cloud
data:
  media_player_entity_id: media_player.lounge
  message: Dinner is ready
```

An announcement replaces what was playing; it does not resume the music
afterwards.

## Player side

The integration uses the player's local API (`/api/v2`) and its live event
socket (`/api/v2/ws`). It needs player 0.6.21 or later for one-off URLs
(`POST /api/v2/groups/{id}/url/play`). Radio, controls and grouping work on
older players too.

The local API has no password yet. Anyone on your network can control the
players, with or without Home Assistant.

## Tests

```sh
pip install pytest-homeassistant-custom-component
python -m pytest -c tests_ha/pytest.ini --rootdir . tests_ha
```
