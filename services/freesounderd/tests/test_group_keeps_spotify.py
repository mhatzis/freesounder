"""Grouping must not restart snapserver under playing music (0.6.21).

The group's name changes when a room joins, which renames the AirPlay
receiver and needs a snapserver restart. Restarting while Spotify plays
broke go-librespot's pipe: it dropped its output and went silent while the
Spotify app still showed "<room> + 1" playing.
"""

from freesounderd.engine import restart_would_cut


def test_no_restart_while_spotify_or_radio_plays() -> None:
    assert restart_would_cut(True, "spotify", "playing")
    assert restart_would_cut(True, "radio", "playing")
    assert restart_would_cut(True, "library", "playing")


def test_restart_once_paused_or_idle() -> None:
    assert not restart_would_cut(True, "spotify", "paused")
    assert not restart_would_cut(True, "none", "idle")
    assert not restart_would_cut(False, "spotify", "playing"), "not running: just start it"


def test_airplay_waits_even_paused() -> None:
    assert restart_would_cut(True, "airplay", "paused")
