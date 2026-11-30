"""Play one URL once (Home Assistant media and announcements)."""

from .conftest import Lan, settle
from .test_daemon import setup_household


async def test_play_url_plays_once_through_mpd(lan: Lan, make_player) -> None:
    a, b = await setup_household(make_player, ("10.0.0.1", "Pi 5"), ("10.0.0.2", "Pi 4"))
    await settle(lan, [a, b])
    body = {"url": "http://ha.local:8123/api/tts_proxy/abc.mp3", "title": "Doorbell"}
    # Asked on another player: forwarded to the room's own player.
    res = await a.client.post(f"/api/v2/groups/{b.id}/url/play", json=body)
    assert res.status_code == 200, res.text
    await settle(lan, [a, b])
    assert b.engine.source == "library"
    assert b.mpd.queue == ["http://ha.local:8123/api/tts_proxy/abc.mp3"]
    assert b.engine.np["title"] == "Doorbell"
    assert b.engine.radio.station is None, "not a radio station: nothing restarts it"


async def test_play_url_refuses_other_schemes(lan: Lan, make_player) -> None:
    (a,) = await setup_household(make_player, ("10.0.0.1", "Pi 5"))
    res = await a.client.post(f"/api/v2/groups/{a.id}/url/play", json={"url": "file:///etc/passwd"})
    assert res.status_code == 400
