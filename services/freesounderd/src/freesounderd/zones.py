"""Zones: saved groups of rooms that show in Spotify as one speaker (0.6.22).

A zone ("Downstairs" = Lounge + Kitchen + Dining) is a home-wide setting,
shared between players like podcast subscriptions (newest list wins).

One player hosts each zone: the first room in the zone's list that is
switched on. The host runs an extra go-librespot named after the zone
(``freesounder-spotify-zone@<id>.service``). When someone plays to the zone
in Spotify, the host groups the zone's rooms around itself and the zone's
go-librespot plays into the host's snapserver like the normal Spotify
device (same pipe; it waits for snapserver when the host was not leading).
"""

from __future__ import annotations

import json
import re
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

MAX_ZONES = 8
MIN_ROOMS = 2
NAME_MAX = 40
PORT_BASE = 3700  # go-librespot API ports of the zone devices on a host
UNIT_PREFIX = "freesounder-spotify-zone@"


class ZoneError(ValueError):
    pass


def unit_name(zid: str) -> str:
    return f"{UNIT_PREFIX}{zid}.service"


def _clean(zone: dict[str, Any]) -> dict[str, Any]:
    name = str(zone.get("name") or "").strip()
    members: list[str] = []
    for rid in zone.get("members") or []:
        if isinstance(rid, str) and rid and rid not in members:
            members.append(rid)
    return {"id": str(zone["id"]), "name": name[:NAME_MAX], "members": members}


def validate(name: str, members: list[str], known: set[str]) -> tuple[str, list[str]]:
    name = name.strip()
    if not name:
        raise ZoneError("Give the zone a name.")
    if len(name) > NAME_MAX:
        raise ZoneError(f"Zone names are at most {NAME_MAX} characters.")
    rooms: list[str] = []
    for rid in members:
        if rid not in rooms:
            rooms.append(rid)
    unknown = [r for r in rooms if r not in known]
    if unknown:
        raise ZoneError("A zone can only hold FreeSounder rooms of this home.")
    if len(rooms) < MIN_ROOMS:
        raise ZoneError(f"A zone needs at least {MIN_ROOMS} rooms.")
    return name, rooms


class Zones:
    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / "zones.json"
        self._doc: dict[str, Any] | None = None

    def doc(self) -> dict[str, Any]:
        if self._doc is None:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                zones = [_clean(z) for z in data.get("zones") or [] if isinstance(z, dict)]
                self._doc = {"rev": float(data.get("rev") or 0), "zones": zones[:MAX_ZONES]}
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                self._doc = {"rev": 0.0, "zones": []}
        return self._doc

    def rev(self) -> float:
        return float(self.doc()["rev"])

    def list(self) -> list[dict[str, Any]]:
        return [dict(z) for z in self.doc()["zones"]]

    def get(self, zid: str) -> dict[str, Any] | None:
        return next((z for z in self.list() if z["id"] == zid), None)

    def _save(self, zones: list[dict[str, Any]], rev: float | None = None) -> None:
        doc = {"rev": rev if rev is not None else time.time(), "zones": zones}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)
        self._doc = doc

    def adopt(self, doc: Any) -> bool:
        """A peer's list, if it is newer than ours."""

        if not isinstance(doc, dict):
            return False
        try:
            rev = float(doc.get("rev") or 0)
            zones = [_clean(z) for z in doc.get("zones") or [] if isinstance(z, dict)]
        except (TypeError, ValueError, KeyError):
            return False
        if rev <= self.rev():
            return False
        self._save(zones[:MAX_ZONES], rev)
        return True

    def create(self, name: str, members: list[str], known: set[str]) -> dict[str, Any]:
        name, members = validate(name, members, known)
        zones = self.list()
        if len(zones) >= MAX_ZONES:
            raise ZoneError(f"At most {MAX_ZONES} zones.")
        if any(z["name"].lower() == name.lower() for z in zones):
            raise ZoneError("There is already a zone with that name.")
        zone = {"id": "z" + secrets.token_hex(4), "name": name, "members": members}
        self._save([*zones, zone])
        return zone

    def update(self, zid: str, name: str, members: list[str], known: set[str]) -> dict[str, Any]:
        name, members = validate(name, members, known)
        zones = self.list()
        if not any(z["id"] == zid for z in zones):
            raise KeyError(zid)
        if any(z["name"].lower() == name.lower() and z["id"] != zid for z in zones):
            raise ZoneError("There is already a zone with that name.")
        zone = {"id": zid, "name": name, "members": members}
        self._save([zone if z["id"] == zid else z for z in zones])
        return zone

    def delete(self, zid: str) -> None:
        zones = self.list()
        if not any(z["id"] == zid for z in zones):
            raise KeyError(zid)
        self._save([z for z in zones if z["id"] != zid])

    def forget_room(self, rid: str) -> None:
        """A room left the home: drop it from zones (and zones left too small)."""

        zones = self.list()
        kept = []
        for z in zones:
            members = [m for m in z["members"] if m != rid]
            if len(members) >= MIN_ROOMS:
                kept.append({**z, "members": members})
        if kept != zones:
            self._save(kept)


def host_for(zone: dict[str, Any], alive: Callable[[str], bool]) -> str | None:
    """The player that shows this zone in Spotify: its first room that is on."""

    return next((rid for rid in zone["members"] if alive(rid)), None)


def ports(hosted: list[dict[str, Any]]) -> dict[str, int]:
    return {z["id"]: PORT_BASE + i for i, z in enumerate(sorted(hosted, key=lambda z: z["id"]))}


ZONE_ID = re.compile(r"^z[0-9a-f]{8}$")
