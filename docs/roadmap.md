# FreeSounder roadmap

Decisions agreed on 23 November 2026 (Australia/Melbourne). Order within a
release is priority order.

## 0.6.19 (built)

Done: 1 (pairing code), 2 (Robust quality; the Diagnostics-based suggestion
is still to do), 3, 4, 5, 6, 7, 9, 10, 11. Moved to 0.6.20: 8.

1. **Spotify sign-in with a pairing code.** Spotify no longer accepts a
   speaker sign-in with a token from the app's own Spotify client id
   (go-librespot `login5: INVALID_CREDENTIALS`, go-librespot issue #364).
   Use go-librespot's `device_auth` credentials: the player starts it, the
   app shows the code from go-librespot's `GET /auth/code` with an "Open
   spotify.com/pair" button, and the stored credentials are kept
   (`persist_credentials`). Picking the room in the official Spotify app
   (zeroconf) keeps working as the other way in.
2. **Bluetooth dropouts follow-up.** A "Robust" Bluetooth quality (lower SBC
   bitpool, about a third less airtime (237 vs 345 kbps)), suggested by the app when Diagnostics
   shows Bluetooth-side gaps. Needs the Diagnostics text from the lounge.
3. **Players reappear by themselves** after a power cycle (no app restart).
4. **Group volume as smooth as room volume:** the app sets each room's level
   while the "All rooms" slider moves, instead of group commands.
5. **Developer mode** is off each time the app starts; seven taps on the
   version toggle it on and off. The home-screen metadata line stays
   developer-only.
6. **Settings:** the "connected to" address moves to developer mode.
7. **Join this home:** a second phone on the same Wi-Fi is offered "Join the
   <name> home" with a code shown in Settings (a UX gate; the LAN API has no
   authentication yet).
8. **Now playing outside the app:** Android media notification; iOS Live
   Activity (may move to 0.6.20: needs a native extension).
9. **Bluetooth keep-alive:** while Bluetooth is a room's output and nothing
   plays, keep the stream open with a near-inaudible signal (adjustable; an
   audible soft chime as a fallback). The IKEA SOLSKYDD's auto standby is
   1 minute.
10. **Low-voltage warning** on the room when the player reports under-voltage.
11. **Image:** apt lists dropped after pi-gen's export `apt-get update` (done).

## 0.6.20

- **Sonos speakers as rooms** (done): found on the LAN (SSDP + the Sonos
  topology), volume/mute, play/pause/next/seek, now playing, radio, library
  and podcasts played on them by URL, Sonos-with-Sonos grouping. Sonos rooms
  do not group with FreeSounder players (own timing). Spotify on Sonos goes
  through the Spotify or Sonos app.
- Grouping keeps the music; Spotify one-stream prompt (done).

- **Now playing outside the app** (Android media notification, iOS Live
  Activity).
- App suggests Robust when Diagnostics shows Bluetooth-side gaps.

## 0.6.21

- **Bluetooth speaker buttons** (done): play/pause, next, previous (the
  speaker turns double/triple presses into next/previous) and volume +/-
  control the room's group. BlueZ turns AVRCP presses into key events
  (uinput); freesounderd reads them (`speaker_keys.py`). Every press is
  logged as `speaker key: ...`.
- **Grouping keeps Spotify playing** (fixed): adding a room renames the
  group's AirPlay receiver, which restarted snapserver under the music.
  go-librespot lost its pipe output and went silent while the Spotify app
  still showed "<room> + 1" playing. The rename now waits until the music
  pauses or stops.
- Tidal: not added. Tidal's API allows full playback only in its own Player
  SDK (web, iOS, Android); Tidal Connect is for certified hardware partners.
  Tidal works from a phone over AirPlay.

## 0.6.23

- **Sonos speakers in zones** (done). Sonos keeps its own timing, so it gets
  the zone's music as an MP3 live stream (`/api/v2/zones/{id}/stream.mp3`)
  and plays it a few seconds late (its buffer). The zone's Spotify device
  writes into its own pipe; a relay on the host (`zone_relay.py`) sends the
  audio to the Sonos at once and to snapserver `delay_ms` later, so the
  FreeSounder rooms play in time with the Sonos. The delay is a slider in
  the zone (default 3 s, 0-8 s), tuned by ear while the zone plays. Only
  zones with a Sonos are delayed; pause/skip take that long in their
  FreeSounder rooms. A zone needs at least one FreeSounder room.

## 0.6.24

- **Zone was silent when picked in Spotify** (fixed): the zone grouped its
  rooms at once; the new group name restarted snapserver before the music
  was read as playing, and go-librespot lost its pipe (Spotify showed it
  playing). A zone that is starting or playing now holds back the restart.
- Diagnostics: what the Sonos search found (and a hint when nothing
  answered), and the zones a player shows in Spotify.

## 0.6.25

- **snapclient at 100% CPU** while a Bluetooth room waited for its speaker
  (and in any room without a sound card): ALSA's null device has no clock,
  so snapclient wrote into it as fast as it could. The null sink now uses
  snapclient's paced file player (`--player file:filename=null`).
- Bluetooth reconnects: "a connect is already in progress" is not counted
  as a failure; failures are logged on the 1st try and then once a minute,
  with a hint (refused = connected elsewhere or forgotten; timed out = off
  or out of range). Still tries every 10 s.

## 0.6.28 (zone review)

- **Zone never started** (zones with Sonos, and any zone whose first room
  was not leading): go-librespot waits for a reader on its pipe and answers
  no status meanwhile; the relay opened only once the zone was seen playing.
  Every zone now has its own pipe, read by its relay from the moment the
  zone is hosted (no delay without Sonos). The relay also survives
  snapserver restarts.
- One slow status answer no longer ends a playing zone (15 s grace).
- Sonos: the leader is re-read after the speaker leaves its Sonos group, so
  the stream goes to the zone's speaker, not its old group.
- Spotify playing but silent (output lost, resume does not reopen it): after
  8 s the track is reloaded at its position. Rooms and zones.
- Second pass: zone device ports come from the zone id (adding a zone no
  longer restarts another's device); a zone ends when its group plays
  another source; a zone's Sonos stops after 10 min of pause and starts
  again on play (or when a Sonos is added); a zone deleted while playing
  stops its Sonos; players share the Sonos addresses they reach (a player
  whose SSDP search is blocked still reaches them); the Sonos stream answers
  HEAD; the relay opens its pipe at once and wakes less often while idle.

## Next (0.7.x)

- **OTA updates** (from the `feat/ota` branch). Needed before licensing.
- **Licensing** (below), after OTA.
- YouTube Music and Amazon Music: no supported playback API (YouTube Music
  only through the unofficial ytmusicapi; Amazon Music playback is limited to
  certified devices with Widevine). Both already work from a phone over
  AirPlay.

## Licensing (design)

**What a licence unlocks (per player, A$4):**

| Without a licence | With a licence |
|---|---|
| Radio, music library, podcasts, Spotify, AirPlay, UPnP | same |
| Groups of up to **2 rooms** | groups of any size |
| Wired output only | **Bluetooth speaker output** |

Streaming services are never what is sold (Spotify's developer terms allow
its integration for personal, non-commercial use only).

**Identity:** the Raspberry Pi's hardware serial number (`/proc/cpuinfo`
`Serial`, from OTP), not the SD card, so a reflash or an OTA update cannot
lose a licence.

**Licence:** a small document `{serial, features, issued, licence_id}`
signed with an Ed25519 key held by the portal. Every image carries the public
key and verifies offline; nothing phones home on boot.

**Portal (portal.freesounder.org):**

1. Buy: the app's Settings → Licences shows each player's serial and opens the
   portal with it filled in. Pay A$4 (Stripe or PayPal Checkout).
2. The payment webhook records the licence and signs it.
3. The player fetches its licence (`GET /licence/<serial>`) when it is online
   and stores it on the boot partition and in `/etc/freesounder`. After a
   reflash it fetches it again by itself.
4. Account by email (magic link): lists the owner's serials and licences.
5. **Transfer** (changed hardware): move a licence from one serial to
   another in the portal. The old serial is put on a revocation list; players
   refresh that list when they check for updates (OTA) and drop a revoked
   licence. Limit transfers (for example one per 90 days) to deter sharing.

**Open points:** what counts for a group of 3+ (every room in it licensed,
or the leader only); Apple's in-app purchase rules if the iOS app unlocks
features bought on the web (keep the purchase on the website, show status
only); FreeSounder is Apache-2.0, so the check is a convenience, not
protection.
