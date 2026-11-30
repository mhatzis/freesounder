"""FastAPI application: the v2 player API (see docs/architecture-v2.md)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.websockets import WebSocketDisconnect

from freesounderd import __version__, peers
from freesounderd.config import DaemonSettings, load_settings
from freesounderd.discovery import Discovery, local_ip
from freesounderd.engine import Engine, EngineError
from freesounderd.library import LibraryError
from freesounderd.models import (
    AdoptBody,
    AirplayVolumeBody,
    BtConnectBody,
    BtKeepaliveBody,
    BtLatencyBody,
    BtOutputBody,
    BtQualityBody,
    BtScanBody,
    GroupMembersBody,
    Health,
    JoinBody,
    JoinCodeBody,
    LeaveBody,
    LibraryPlayBody,
    LibraryShareBody,
    PlayerSettings,
    PlayerSettingsPatch,
    PodcastInfoBody,
    PodcastPlayBody,
    RadioPlayBody,
    SeekBody,
    SetupBody,
    SpotifyContextBody,
    SpotifyLoginBody,
    SpotifyPlayBody,
    SshDeveloperBody,
    SshDeveloperStatus,
    VolumeBody,
    ZoneBody,
)
from freesounderd.mpd import MpdError
from freesounderd.podcasts import PodcastError
from freesounderd.sonos import SonosError, is_sonos
from freesounderd.ssh import SshHelperError, ssh_set, ssh_status
from freesounderd.store import Store, detected_hat, hostname
from freesounderd.zone_relay import mp3_stream

logger = logging.getLogger(__name__)
BT_STATUS_WAIT = 6.0  # s: GET /bluetooth always answers well inside the app timeout


FACTORY_RESET = "/usr/lib/freesounder/factory-reset"


def create_app(
    settings: DaemonSettings | None = None,
    store: Store | None = None,
    *,
    engine: Engine | None = None,
    enable_mdns: bool | None = None,
    run_loop: bool = True,
) -> FastAPI:
    settings = settings or load_settings()
    store = store or Store(settings)
    engine = engine or Engine(settings, store)
    should_advertise = settings.mdns_enabled if enable_mdns is None else enable_mdns

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        del app
        if should_advertise:
            discovery = Discovery(
                port=settings.port, txt=engine.txt, hostname=hostname, on_change=engine.kick
            )
            try:
                await discovery.start()
                engine.discovery = discovery
            except Exception:  # noqa: BLE001
                logger.warning("mDNS unavailable", exc_info=True)
        if run_loop:
            await engine.start()
        yield
        if engine.discovery is not None:
            with contextlib.suppress(Exception):
                await engine.discovery.stop()
        await engine.stop()

    app = FastAPI(title="freesounderd", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
    )
    app.state.engine = engine
    app.state.store = store

    @app.exception_handler(EngineError)
    async def _engine_error(_request: Request, exc: EngineError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"detail": exc.detail})

    @app.exception_handler(LibraryError)
    async def _library_error(_request: Request, exc: LibraryError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"detail": exc.detail})

    @app.exception_handler(SonosError)
    async def _sonos_error(_request: Request, exc: SonosError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"detail": exc.detail})

    @app.exception_handler(PodcastError)
    async def _podcast_error(_request: Request, exc: PodcastError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"detail": exc.detail})

    async def require_peer(request: Request) -> None:
        hh = store.household()
        body = await request.body()
        if hh is None or not peers.verify(
            hh.key,
            hh.id,
            request.method,
            request.url.path,
            body,
            dict(request.headers),
            now=engine.clock(),
        ):
            raise HTTPException(
                status_code=403,
                detail="Not a member of this household",
                headers={peers.HDR_NOW: str(int(engine.clock()))},
            )

    def info() -> dict[str, Any]:
        hh = store.household()
        settings_now = store.load_settings()
        group = engine.group_for_room(engine.id)
        return {
            "id": engine.id,
            "room": settings_now.name,
            "name": settings_now.name,
            "state": store.state(),
            "household": {"id": hh.id, "name": hh.name} if hh else None,
            "hostname": hostname(),
            "model": engine.self_record()["model"],
            "version": __version__,
            "api": "v2",
            "ip": settings.advertise_ip or local_ip(),
            "port": settings.port,
            "leader_id": engine.leader_id,
            "group_id": group["id"] if group else engine.id,
            "features": {
                "radio": True,
                "spotify_connect": True,
                "airplay": engine.airplay_version,
                "spotify_browse": False,
                "library": True,
                "podcasts": True,
                "upnp": bool(store.features().get("upnp")) or not settings.manage_system,
            },
            "dac": settings_now.dac,
            "hat": detected_hat(),
        }

    # -------------------------------------------------------------- basics
    @app.get("/health", response_model=Health)
    async def health() -> Health:
        return Health(version=__version__, state=store.state(), id=engine.id)  # type: ignore[arg-type]

    @app.get("/api/v2/info")
    async def get_info() -> dict[str, Any]:
        return info()

    @app.post("/api/v2/setup")
    async def setup(body: SetupBody, background: BackgroundTasks) -> dict[str, Any]:
        current = store.household()
        if current is not None and (body.household is None or body.household.id != current.id):
            raise HTTPException(status_code=409, detail="This player is already set up.")
        household = body.household or store.new_household()
        store.save_household(household)
        # Set up again after a factory reset: drop the "ready for setup" note.
        (settings.state_dir / "reset-done").unlink(missing_ok=True)
        for hint in body.peers:
            if hint.id != engine.id:
                engine.peer_hints[hint.id] = (hint.ip, hint.port)
        store.patch_settings(PlayerSettingsPatch(name=body.room.strip()))
        engine.kick()
        background.add_task(asyncio.to_thread, store.run_hook)
        result = info()
        result["room"] = body.room.strip()
        return result

    @app.post("/api/v2/reset")
    async def reset(body: dict[str, Any], background: BackgroundTasks) -> dict[str, Any]:
        if not body.get("confirm"):
            raise HTTPException(status_code=400, detail="Set confirm=true to reset this player.")
        store.clear_household()
        (settings.config_dir / "name").unlink(missing_ok=True)
        engine.group = store.load_group()
        engine.peers.clear()
        engine.kick()
        background.add_task(asyncio.to_thread, store.run_hook)
        return {"ok": True}

    @app.get("/api/v2/household/join-code")
    async def household_join_code() -> dict[str, Any]:
        """The code a phone that has joined shows, so others can join too.
        The LAN API has no authentication yet: this is a friendly gate for
        a second phone, not security."""

        hh = store.household()
        if hh is None:
            raise HTTPException(status_code=404, detail="Not set up yet")
        return {"code": peers.join_code(hh.key), "name": hh.name, "id": hh.id}

    @app.post("/api/v2/household/join")
    async def household_join(body: JoinCodeBody) -> dict[str, Any]:
        hh = store.household()
        if hh is None:
            raise HTTPException(status_code=404, detail="Not set up yet")
        typed = "".join(ch for ch in body.code if ch.isdigit())
        if typed != peers.join_code(hh.key):
            raise HTTPException(
                status_code=403,
                detail="That code is not right. Ask someone in this home for the code in Settings.",
            )
        return {"ok": True, "id": hh.id, "name": hh.name}

    @app.get("/api/v2/household")
    async def household() -> dict[str, Any]:
        hh = store.household()
        if hh is None:
            raise HTTPException(status_code=404, detail="Not set up yet")
        return {
            "id": hh.id,
            "name": hh.name,
            "rooms": engine.rooms(),
            "groups": engine._public_groups(),
        }

    # -------------------------------------------------------------- players
    @app.get("/api/v2/players/unclaimed")
    async def unclaimed() -> list[dict[str, Any]]:
        out = []
        if engine.discovery is not None:
            for found in engine.discovery.found.values():
                if found.txt.get("state") == "unclaimed" and found.id != engine.id:
                    out.append(
                        {
                            "id": found.id,
                            "name": found.txt.get("room") or found.name.split(".")[0],
                            "state": "unconfigured",
                            "model": found.txt.get("model"),
                            "ip": found.ip,
                            "url": f"http://{found.ip}:{found.port}",
                        }
                    )
        return out

    @app.post("/api/v2/players/adopt")
    async def adopt(body: AdoptBody) -> dict[str, Any]:
        hh = store.household()
        if hh is None:
            raise HTTPException(status_code=409, detail="Set this player up first.")
        # Every address we know for the new board: what the app sent, plus what
        # mDNS saw for that player id (or that IP).
        urls: list[str] = []
        if body.url:
            urls.append(body.url.rstrip("/"))
        if body.ip:
            urls.append(f"http://{body.ip}:8080")
        if engine.discovery is not None:
            for found in engine.discovery.found.values():
                if (body.id and found.id == body.id) or (body.ip and found.ip == body.ip):
                    urls.append(f"http://{found.ip}:{found.port}")
        urls = list(dict.fromkeys(urls))
        if not urls:
            raise HTTPException(status_code=400, detail="Give the new player's url or ip.")
        me = engine.self_record()
        hints = [{"id": engine.id, "ip": me["ip"], "port": me["port"]}]
        hints += [
            {"id": pid, "ip": r["ip"], "port": int(r.get("port", 8080))}
            for pid, r in engine.peers.items()
            if r.get("ip") and engine.peer_alive(pid)
        ]
        payload = {"room": body.room, "household": hh.model_dump(), "peers": hints}
        # A board that has only just joined Wi-Fi may need a few seconds before
        # it answers: keep trying every known address until adopt_wait passes.
        deadline = asyncio.get_running_loop().time() + max(settings.adopt_wait, 0.0)
        last_error = ""
        res: httpx.Response | None = None
        used = urls[0]
        while res is None:
            for url in urls:
                try:
                    res = await engine.http.post(url + "/api/v2/setup", json=payload, timeout=6)
                    used = url
                    break
                except httpx.HTTPError as exc:
                    last_error = f"{url}: {exc or type(exc).__name__}"
            if res is not None or asyncio.get_running_loop().time() >= deadline:
                break
            await asyncio.sleep(2)
        if res is None:
            raise HTTPException(
                status_code=502,
                detail=(
                    f"New player did not answer this player (tried {', '.join(urls)}): {last_error}"
                ),
            )
        if res.status_code >= 400:
            try:
                detail = res.json().get("detail")
            except ValueError:
                detail = res.text[:200]
            raise HTTPException(status_code=res.status_code, detail=detail)
        data = res.json()
        new_id = data.get("id")
        if isinstance(new_id, str) and new_id != engine.id:
            host = httpx.URL(used).host
            port = httpx.URL(used).port or 8080
            engine.peer_hints[new_id] = (data.get("ip") or host, int(data.get("port") or port))
        engine.kick()
        return data

    # -------------------------------------------------------------- rooms & groups
    @app.get("/api/v2/rooms")
    async def rooms() -> list[dict[str, Any]]:
        return engine.rooms()

    @app.get("/api/v2/groups")
    async def groups() -> list[dict[str, Any]]:
        return engine._public_groups()

    @app.put("/api/v2/groups/{gid}/members")
    async def set_members(gid: str, body: GroupMembersBody) -> list[dict[str, Any]]:
        await engine.set_members(gid, body.members)
        return engine._public_groups()

    # -------------------------------------------------------------- zones (0.6.22)
    @app.get("/api/v2/zones")
    async def zones() -> list[dict[str, Any]]:
        return engine.zone_list()

    @app.post("/api/v2/zones")
    async def create_zone(body: ZoneBody) -> dict[str, Any]:
        return engine.create_zone(body.name, body.members, body.delay_ms)

    @app.put("/api/v2/zones/{zid}")
    async def update_zone(zid: str, body: ZoneBody) -> dict[str, Any]:
        return engine.update_zone(zid, body.name, body.members, body.delay_ms)

    @app.api_route("/api/v2/zones/{zid}/stream.mp3", methods=["GET", "HEAD"])
    async def zone_stream(zid: str, request: Request) -> Response:
        """The zone's live audio for its Sonos speakers (0.6.23)."""

        relay = engine._relays.get(zid)
        if relay is None or not relay.running:
            raise HTTPException(status_code=404, detail="That zone is not hosted here.")
        if request.method == "HEAD":  # a Sonos may check the stream first
            return Response(media_type="audio/mpeg", headers={"Cache-Control": "no-cache"})
        zone = engine.zones.get(zid) or {}
        return StreamingResponse(
            mp3_stream(relay, settings.ffmpeg_bin),
            media_type="audio/mpeg",
            headers={
                "icy-name": str(zone.get("name") or "FreeSounder"),
                "Cache-Control": "no-cache",
            },
        )

    @app.delete("/api/v2/zones/{zid}")
    async def delete_zone(zid: str) -> dict[str, Any]:
        engine.delete_zone(zid)
        return {"ok": True}

    @app.post("/api/v2/rooms/{rid}/join")
    async def join(rid: str, body: JoinBody) -> dict[str, Any]:
        target = body.group or body.room
        if not target:
            raise HTTPException(status_code=400, detail="Give the group or room to join.")
        await engine.join(rid, target)
        return {"ok": True}

    @app.post("/api/v2/rooms/{rid}/leave")
    async def leave(rid: str, body: LeaveBody | None = None) -> dict[str, Any]:
        result = await engine.leave(rid, keep=body.keep if body else None)
        return {"ok": True, **result}

    @app.post("/api/v2/rooms/{rid}/volume")
    async def room_volume(rid: str, body: VolumeBody) -> dict[str, Any]:
        await engine.set_room_volume(rid, body.volume, body.muted)
        return {"ok": True}

    @app.post("/api/v2/groups/{gid}/volume")
    async def group_volume(gid: str, body: VolumeBody) -> dict[str, Any]:
        await engine.set_group_volume(gid, body.volume, body.muted)
        return {"ok": True}

    for action in ("play", "pause", "stop", "next", "previous", "toggle"):

        async def _control(gid: str, _action: str = action) -> dict[str, Any]:
            await engine.control(gid, _action)
            return {"ok": True}

        app.add_api_route(f"/api/v2/groups/{{gid}}/{action}", _control, methods=["POST"])

    @app.post("/api/v2/groups/{gid}/seek")
    async def group_seek(gid: str, body: SeekBody) -> dict[str, Any]:
        await engine.seek(gid, body.position_ms)
        return {"ok": True}

    # -------------------------------------------------------------- spotify
    # POST so peers can forward them with signed bodies.
    @app.post("/api/v2/groups/{gid}/spotify")
    async def spotify_info(gid: str) -> dict[str, Any]:
        return await engine.spotify_info(gid)

    @app.get("/api/v2/groups/{gid}/spotify")
    async def spotify_info_get(gid: str) -> dict[str, Any]:
        return await engine.spotify_info(gid)

    @app.post("/api/v2/groups/{gid}/spotify/pair")
    async def spotify_pair(gid: str) -> dict[str, Any]:
        return await engine.spotify_pair(gid)

    @app.post("/api/v2/groups/{gid}/spotify/pair/cancel")
    async def spotify_pair_cancel(gid: str) -> dict[str, Any]:
        return await engine.spotify_pair_cancel(gid)

    @app.post("/api/v2/groups/{gid}/spotify/login")
    async def spotify_login(gid: str, body: SpotifyLoginBody) -> dict[str, Any]:
        return await engine.spotify_login(gid, body.model_dump())

    @app.post("/api/v2/groups/{gid}/spotify/play")
    async def spotify_play(gid: str, body: SpotifyPlayBody) -> dict[str, Any]:
        return await engine.spotify_play(gid, body.model_dump(exclude_none=True))

    @app.post("/api/v2/groups/{gid}/spotify/context-tracks")
    async def spotify_context_tracks(gid: str, body: SpotifyContextBody) -> dict[str, Any]:
        return await engine.spotify_context_tracks(gid, body.uri)

    @app.get("/api/v2/art/airplay")
    async def airplay_art(t: str | None = None) -> Response:
        del t  # cache-buster only
        cover = await engine.airplay_cover()
        if cover is None:
            raise HTTPException(status_code=404, detail="No AirPlay cover art")
        data, mime = cover
        return Response(content=data, media_type=mime, headers={"Cache-Control": "max-age=300"})

    @app.get("/api/v2/groups/{gid}/now-playing")
    async def group_now_playing(gid: str) -> dict[str, Any]:
        if is_sonos(gid):
            return engine.sonos.now_playing(gid)
        group = next((g for g in engine.groups() if g["id"] == gid), None)
        if group is None:
            raise HTTPException(status_code=404, detail="Unknown group")
        return engine._np_view(group, group["leader_id"])

    @app.get("/api/v2/now-playing")
    async def now_playing(player_id: str) -> dict[str, Any]:
        return engine.now_playing_for_room(player_id)

    # -------------------------------------------------------------- radio
    @app.get("/api/v2/radio/search")
    async def radio_search(
        q: str | None = None,
        country: str | None = None,
        tag: str | None = None,
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        if not q and not country and not tag:
            country = _wifi_country(settings)
        try:
            return await engine.radio_browser.search(
                name=q, countrycode=country, tag=tag, limit=max(1, min(limit, 100))
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/v2/groups/{gid}/radio")
    async def play_radio(gid: str, body: RadioPlayBody) -> dict[str, Any]:
        return await engine.play_radio(gid, body.model_dump(exclude_none=True))

    @app.get("/api/v2/radio/favourites")
    async def radio_favourites() -> list[dict[str, Any]]:
        return store.radio_favourites()

    # -------------------------------------------------------------- library
    def library_target(host: str | None) -> str:
        pid = host or engine.library_host()
        if pid != engine.id and pid not in engine.peers:
            raise HTTPException(status_code=404, detail="That library player is unknown.")
        return pid

    async def on_library_host(request: Request, host: str | None) -> tuple[str, Any]:
        """(pid, forwarded answer) - the answer is None when this player is the host."""

        pid = library_target(host)
        if pid == engine.id:
            return pid, None
        path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return pid, await engine.forward(pid, request.method, path, None, wait=20)

    def library_meta(pid: str) -> dict[str, Any]:
        rec = engine.records().get(pid, {})
        return {"host_id": pid, "host_room": rec.get("room")}

    @app.get("/api/v2/library")
    async def library_summary(request: Request, host: str | None = None) -> Any:
        pid, fwd = await on_library_host(request, host)
        if fwd is not None:
            return fwd
        return {**await engine.library.summary(), **library_meta(pid)}

    @app.post("/api/v2/library/shares")
    async def library_add(body: LibraryShareBody) -> Any:
        existing = engine.library_host()
        if engine.library.shares() or not body.player_id:
            pid = existing
        else:
            pid = body.player_id
        if existing != engine.id and (engine.records().get(existing) or {}).get("library"):
            pid = existing
        if pid != engine.id:
            return await engine.forward(
                pid, "POST", "/api/v2/library/shares", body.model_dump(exclude_none=True), wait=90
            )
        share = await engine.library.add(body.model_dump(exclude_none=True))
        engine.kick()
        return {"share": share, **library_meta(engine.id)}

    @app.delete("/api/v2/library/shares/{sid}")
    async def library_remove(request: Request, sid: str, host: str | None = None) -> Any:
        _pid, fwd = await on_library_host(request, host)
        if fwd is not None:
            return fwd
        await engine.library.remove(sid)
        engine.kick()
        return {"ok": True}

    @app.post("/api/v2/library/rescan")
    async def library_rescan(request: Request, host: str | None = None) -> Any:
        _pid, fwd = await on_library_host(request, host)
        if fwd is not None:
            return fwd
        await engine.library.mount_all()
        await engine.library.rescan()
        return {"ok": True}

    @app.get("/api/v2/library/usb")
    async def library_usb(request: Request, host: str | None = None) -> Any:
        _pid, fwd = await on_library_host(request, host)
        if fwd is not None:
            return fwd
        return await engine.library.usb_drives()

    async def mpd_query(coro: Any) -> Any:
        try:
            return await coro
        except MpdError as exc:
            raise HTTPException(status_code=503, detail=f"Library not ready: {exc}") from exc

    @app.get("/api/v2/library/artists")
    async def library_artists(request: Request, host: str | None = None) -> Any:
        _pid, fwd = await on_library_host(request, host)
        return fwd if fwd is not None else await mpd_query(engine.library.artists())

    @app.get("/api/v2/library/albums")
    async def library_albums(
        request: Request, artist: str | None = None, host: str | None = None
    ) -> Any:
        _pid, fwd = await on_library_host(request, host)
        return fwd if fwd is not None else await mpd_query(engine.library.albums(artist))

    @app.get("/api/v2/library/album")
    async def library_album(
        request: Request, album: str, artist: str | None = None, host: str | None = None
    ) -> Any:
        _pid, fwd = await on_library_host(request, host)
        if fwd is not None:
            return fwd
        return await mpd_query(engine.library.album_tracks(album, artist))

    @app.get("/api/v2/library/folder")
    async def library_folder(request: Request, path: str = "", host: str | None = None) -> Any:
        _pid, fwd = await on_library_host(request, host)
        return fwd if fwd is not None else await mpd_query(engine.library.folder(path))

    @app.get("/api/v2/library/search")
    async def library_search(request: Request, q: str = "", host: str | None = None) -> Any:
        _pid, fwd = await on_library_host(request, host)
        return fwd if fwd is not None else await mpd_query(engine.library.search(q[:200]))

    @app.get("/api/v2/library/art")
    async def library_art(
        request: Request,
        uri: str | None = None,
        album: str | None = None,
        artist: str | None = None,
        host: str | None = None,
    ) -> Response:
        pid = library_target(host)
        if pid != engine.id:
            ip, port = engine._addr(pid)
            query = request.url.query
            return RedirectResponse(f"http://{ip}:{port}/api/v2/library/art?{query}", 307)
        data, mime = await engine.library.art(uri, album, artist)
        return Response(content=data, media_type=mime, headers={"Cache-Control": "max-age=86400"})

    @app.get("/api/v2/library/file")
    async def library_file(uri: str, sig: str) -> Response:
        hh = store.household()
        if hh is None or not peers.token_ok(hh.key, "libfile", uri, sig):
            raise HTTPException(status_code=403, detail="Not allowed")
        path = engine.library.file_path(uri)
        return FileResponse(path)

    @app.post("/api/v2/groups/{gid}/library/play")
    async def library_play(gid: str, body: LibraryPlayBody) -> Any:
        return await engine.play_library(gid, body.model_dump(exclude_none=True))

    # -------------------------------------------------------------- podcasts
    @app.get("/api/v2/podcasts/search")
    async def podcast_search(q: str = "") -> Any:
        return await engine.podcasts.search(q[:200])

    @app.get("/api/v2/podcasts")
    async def podcast_subscriptions() -> Any:
        return {"subscriptions": engine.podcasts.subscriptions()}

    @app.post("/api/v2/podcasts/subscriptions")
    async def podcast_subscribe(body: PodcastInfoBody) -> Any:
        subs = engine.podcasts.subscribe(body.model_dump())
        engine.kick()
        return {"subscriptions": subs}

    @app.delete("/api/v2/podcasts/subscriptions")
    async def podcast_unsubscribe(feed: str) -> Any:
        subs = engine.podcasts.unsubscribe(feed)
        engine.kick()
        return {"subscriptions": subs}

    @app.get("/api/v2/podcasts/feed")
    async def podcast_feed(url: str, fresh: bool = False) -> Any:
        return await engine.podcasts.feed(url, fresh=fresh)

    @app.post("/api/v2/groups/{gid}/podcast/play")
    async def podcast_play(gid: str, body: PodcastPlayBody) -> Any:
        return await engine.play_podcast(gid, body.model_dump())

    @app.delete("/api/v2/rooms/{rid}")
    async def forget_room(rid: str) -> dict[str, Any]:
        """Forget an offline member (it was reset or is gone for good)."""
        if rid == engine.id:
            raise HTTPException(status_code=409, detail="This is the player you are connected to.")
        if engine.peer_alive(rid):
            raise HTTPException(status_code=409, detail="That player is online; reset it instead.")
        engine.peers.pop(rid, None)
        engine.peer_hints.pop(rid, None)
        store.forget_peer(rid)
        engine.kick()
        return {"ok": True}

    @app.post("/api/v2/rooms/{rid}/factory-reset")
    async def room_factory_reset(
        rid: str, body: dict[str, Any], background: BackgroundTasks
    ) -> dict[str, Any]:
        """Software factory reset (the app's Room settings -> Factory reset).

        Runs the same routine as the power-button / power-cycle reset: forget
        Wi-Fi, the home, the room name and its settings, then reboot into
        Bluetooth setup mode as fs-new.
        """

        if not body.get("confirm"):
            raise HTTPException(
                status_code=400, detail="Set confirm=true to factory-reset this player."
            )
        if rid != engine.id:
            return await engine.forward(
                rid, "POST", f"/api/v2/rooms/{rid}/factory-reset", {"confirm": True}
            )
        if not settings.manage_system:
            engine.system.calls.append(("factory-reset", "app"))
            return {"ok": True}

        async def later() -> None:
            # Let the HTTP answer reach the app first.
            await asyncio.sleep(1.0)
            await asyncio.to_thread(
                subprocess.run, [FACTORY_RESET, "--reason", "app"], check=False, timeout=120
            )

        background.add_task(later)
        return {"ok": True}

    @app.post("/api/v2/rooms/{rid}/reboot")
    async def room_reboot(rid: str, background: BackgroundTasks) -> dict[str, Any]:
        """Restart a player (e.g. to load a new audio board overlay)."""

        if rid != engine.id:
            return await engine.forward(rid, "POST", f"/api/v2/rooms/{rid}/reboot", {})
        if settings.manage_system:
            # Intentional: not a short power cycle for the factory-reset counter.
            with contextlib.suppress(OSError):
                (settings.state_dir / "short-boots").write_text("0\n")

        async def later() -> None:
            await asyncio.sleep(1.0)
            await engine.system.systemctl("reboot")

        background.add_task(later)
        return {"ok": True}

    @app.get("/api/v2/rooms/{rid}/diagnostics")
    async def room_diagnostics(rid: str) -> dict[str, Any]:
        if rid != engine.id:
            return await engine.forward(rid, "GET", f"/api/v2/rooms/{rid}/diagnostics", wait=20)
        if not settings.manage_system:
            return {"previous_boot_ended": "unknown (not on a player)"}
        from freesounderd import diagnostics

        data = await diagnostics.collect()
        data["version"] = __version__
        data["sonos_log"] = engine.sonos.diagnostics()
        data["zones_log"] = engine.zone_diagnostics()
        return data

    # -------------------------------------------------------------- settings
    @app.get("/api/v2/rooms/{rid}/settings", response_model=PlayerSettings)
    async def get_settings(rid: str) -> Any:
        if rid != engine.id:
            return await engine.forward(rid, "GET", f"/api/v2/rooms/{rid}/settings")
        return store.load_settings()

    @app.patch("/api/v2/rooms/{rid}/settings", response_model=PlayerSettings)
    async def patch_settings(
        rid: str, body: PlayerSettingsPatch, background: BackgroundTasks
    ) -> Any:
        if rid != engine.id:
            return await engine.forward(
                rid, "PATCH", f"/api/v2/rooms/{rid}/settings", body.model_dump(exclude_none=True)
            )
        before = store.load_settings()
        result, name_changed, dac_changed = store.patch_settings(body)
        if name_changed or dac_changed:
            background.add_task(asyncio.to_thread, store.run_hook, dac_changed=dac_changed)
        dsp_fields = ("bass", "treble", "balance", "loudness")
        if getattr(store, "last_alsa_changed", False) and any(
            getattr(before, f) != getattr(result, f) for f in dsp_fields
        ):
            # Only the fallback chain (fsdsp missing) bakes settings into the
            # ALSA config; the live chain picks changes up while playing.
            background.add_task(engine.system.systemctl, "restart", "snapclient.service")
        engine.kick()
        return result

    @app.post("/api/v2/airplay/volume")
    async def airplay_volume(body: AirplayVolumeBody) -> dict[str, Any]:
        """Local hook from shairport-sync (run_this_when_volume_is_set)."""
        return await engine.airplay_volume(body.airplay_db)

    @app.post("/api/v2/rooms/{rid}/test-tone")
    async def test_tone(rid: str) -> Any:
        """Play a short left / right / both tone on this room's speaker."""
        if rid != engine.id:
            return await engine.forward(rid, "POST", f"/api/v2/rooms/{rid}/test-tone", {}, wait=45)
        return await engine.test_tone()

    @app.get("/api/v2/rooms/{rid}/audio")
    async def room_audio(rid: str) -> Any:
        """Active ALSA output, EQ chain self-test, kernel PCM state, snapclient state."""
        if rid != engine.id:
            return await engine.forward(rid, "GET", f"/api/v2/rooms/{rid}/audio")
        return engine._audio_status()

    # ---------------------------------- EXPERIMENTAL: Bluetooth speaker output
    def _bt() -> Any:
        if engine.bt is None:
            raise HTTPException(
                status_code=503, detail="Bluetooth output is not available on this player"
            )
        return engine.bt

    async def _bt_call(work: Any) -> Any:
        from freesounderd.bluetooth import BtError

        try:
            return await work
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except BtError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/v2/rooms/{rid}/bluetooth")
    async def bt_status(rid: str) -> Any:
        """Experimental: the room's Bluetooth speaker output."""
        if rid != engine.id:
            return await engine.forward(rid, "GET", f"/api/v2/rooms/{rid}/bluetooth")
        if engine.bt is None:
            return {
                "experimental": True,
                "available": False,
                "reason": "Bluetooth output is not running on this player",
                "enabled": False,
                "active": False,
            }
        try:
            status = await asyncio.wait_for(engine.bt.status(), BT_STATUS_WAIT)
        except Exception as exc:  # noqa: BLE001 - always answer with JSON, never drop the request
            logger.warning("bluetooth status failed", exc_info=True)
            return {
                "experimental": True,
                "available": False,
                "reason": f"Bluetooth status failed: {exc or type(exc).__name__}",
                "enabled": False,
                "active": False,
            }
        status["output"] = engine.output_kind()
        return status

    @app.post("/api/v2/rooms/{rid}/bluetooth/scan")
    async def bt_scan(rid: str, body: BtScanBody) -> Any:
        if rid != engine.id:
            return await engine.forward(
                rid, "POST", f"/api/v2/rooms/{rid}/bluetooth/scan", body.model_dump(), wait=40
            )
        return {"speakers": await _bt_call(_bt().scan(body.seconds))}

    @app.post("/api/v2/rooms/{rid}/bluetooth/connect")
    async def bt_connect(rid: str, body: BtConnectBody) -> Any:
        if rid != engine.id:
            return await engine.forward(
                rid, "POST", f"/api/v2/rooms/{rid}/bluetooth/connect", body.model_dump(), wait=90
            )
        return await _bt_call(_bt().use(body.mac, body.name))

    @app.post("/api/v2/rooms/{rid}/bluetooth/output")
    async def bt_output(rid: str, body: BtOutputBody) -> Any:
        if rid != engine.id:
            return await engine.forward(
                rid, "POST", f"/api/v2/rooms/{rid}/bluetooth/output", body.model_dump(), wait=40
            )
        return await _bt_call(_bt().set_enabled(body.enabled))

    @app.post("/api/v2/rooms/{rid}/bluetooth/latency")
    async def bt_latency(rid: str, body: BtLatencyBody) -> Any:
        if rid != engine.id:
            return await engine.forward(
                rid, "POST", f"/api/v2/rooms/{rid}/bluetooth/latency", body.model_dump()
            )
        return await _bt_call(_bt().set_latency(body.latency_ms))

    @app.post("/api/v2/rooms/{rid}/bluetooth/keepalive")
    async def bt_keepalive(rid: str, body: BtKeepaliveBody) -> Any:
        if rid != engine.id:
            return await engine.forward(
                rid, "POST", f"/api/v2/rooms/{rid}/bluetooth/keepalive", body.model_dump()
            )
        return await _bt_call(_bt().set_keepalive(body.enabled))

    @app.post("/api/v2/rooms/{rid}/bluetooth/quality")
    async def bt_quality(rid: str, body: BtQualityBody) -> Any:
        if rid != engine.id:
            return await engine.forward(
                rid, "POST", f"/api/v2/rooms/{rid}/bluetooth/quality", body.model_dump(), wait=30
            )
        return await _bt_call(_bt().set_quality(body.quality))

    @app.delete("/api/v2/rooms/{rid}/bluetooth")
    async def bt_forget(rid: str) -> Any:
        if rid != engine.id:
            return await engine.forward(rid, "DELETE", f"/api/v2/rooms/{rid}/bluetooth", wait=40)
        return await _bt_call(_bt().forget())

    @app.get("/api/v2/rooms/{rid}/developer/ssh", response_model=SshDeveloperStatus)
    async def get_ssh(rid: str) -> Any:
        if rid != engine.id:
            return await engine.forward(rid, "GET", f"/api/v2/rooms/{rid}/developer/ssh")
        return await asyncio.to_thread(ssh_status, settings.ssh_command, hostname())

    @app.post("/api/v2/rooms/{rid}/developer/ssh", response_model=SshDeveloperStatus)
    async def set_ssh(rid: str, body: SshDeveloperBody) -> Any:
        if rid != engine.id:
            return await engine.forward(
                rid, "POST", f"/api/v2/rooms/{rid}/developer/ssh", body.model_dump(), wait=45
            )
        if body.enabled and not body.confirm:
            raise HTTPException(
                status_code=400,
                detail="Set confirm=true to enable developer SSH. The API has no authentication.",
            )
        try:
            return await asyncio.to_thread(
                ssh_set,
                settings.ssh_command,
                hostname(),
                enabled=body.enabled,
                public_key=body.public_key,
            )
        except SshHelperError as exc:
            action = "turn on" if body.enabled else "turn off"
            raise HTTPException(status_code=500, detail=f"Could not {action} SSH: {exc}") from exc

    @app.get("/api/v2/doctor")
    async def doctor() -> dict[str, Any]:
        return await engine.doctor()

    # -------------------------------------------------------------- peers
    @app.get("/api/v2/peer/state")
    async def peer_state(request: Request) -> dict[str, Any]:
        await require_peer(request)
        return engine.self_record()

    @app.get("/api/v2/peer/podcasts")
    async def peer_podcasts(request: Request) -> dict[str, Any]:
        await require_peer(request)
        return engine.podcasts.doc()

    @app.post("/api/v2/peer/command")
    async def peer_command(request: Request) -> dict[str, Any]:
        await require_peer(request)
        return await engine.handle_peer_command(await request.json())

    # -------------------------------------------------------------- events
    @app.websocket("/api/v2/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        queue = engine.subscribe()
        try:
            for event in engine.snapshot_events():
                await socket.send_text(event)
            while True:
                getter = asyncio.ensure_future(queue.get())
                receiver = asyncio.ensure_future(socket.receive_text())
                done, pending = await asyncio.wait(
                    {getter, receiver}, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                if receiver in done:
                    receiver.result()  # raises on disconnect; pings are ignored
                if getter in done:
                    await socket.send_text(getter.result())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            engine.unsubscribe(queue)

    return app


def _wifi_country(settings: DaemonSettings) -> str | None:
    try:
        value = (settings.config_dir / "wifi-country").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value.upper() or None
