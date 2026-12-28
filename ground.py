"""Two things a map pin can be checked for: surface water, and protected trees.

flood_region.gz          Environment Agency surface water map, as a grid of cells about 3.4 m square
private/planning.json.gz  applications to work on protected trees, and East Hampshire's published tree orders
Callers pass a point they trust to be the house (and its plot, if known)."""
from __future__ import annotations

import gzip
import json
import math
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
_F = _T = None
NEAR_KM = 0.06
TPO = re.compile(r"preservation order|\btpo\b", re.I)


def _inside(lat, lng, ring):
    hit, j = False, len(ring) - 1
    for i in range(len(ring)):
        (yi, xi), (yj, xj) = ring[i], ring[j]
        if (xi > lng) != (xj > lng) and lat < (yj - yi) * (lng - xi) / (xj - xi) + yi:
            hit = not hit
        j = i
    return hit


def _flood():
    global _F
    if _F is None:
        try:
            with gzip.open(ROOT / "flood_region.gz") as f:
                _F = (json.loads(f.readline()), f.read())
        except (OSError, ValueError):
            _F = (None, b"")
    return _F


def water(lat, lng, ring=None):
    """{"house": 0-3, "plot": % of the plot at medium or high risk}, or None where the map says nothing.
    3 high (over 3.3% a year), 2 medium (1 to 3.3%), 1 low (0.1 to 1%), 0 very low."""
    h, cells = _flood()
    if not h or lat is None or lng is None:
        return None
    s, n, w, _ = h["box"]

    def cell(la, lo):
        r, c = int((n - la) / h["dlat"]), int((lo - w) / h["dlng"])
        return cells[r * h["cols"] + c] if 0 <= r < h["rows"] and 0 <= c < h["cols"] else 4

    if cell(lat, lng) == 4:
        return None
    # A house is bigger than a cell and a pin is rarely dead centre: take the 2nd wettest of the 9 cells around it,
    # so one stray cell doesn't condemn a home.
    around = sorted(cell(lat + i * 4 / 111320, lng + j * 4 / 69800) for i in (-1, 0, 1) for j in (-1, 0, 1))
    out = {"house": around[-2] if around[-2] < 4 else 0}
    if ring:
        las, los = [p[0] for p in ring], [p[1] for p in ring]
        tot = wet = 0
        la = min(las)
        while la <= max(las):
            lo = min(los)
            while lo <= max(los):
                if _inside(la, lo, ring):
                    tot += 1
                    wet += cell(la, lo) in (2, 3)
                lo += h["dlng"]
            la += h["dlat"]
        if tot:
            out["plot"] = round(100 * wet / tot)
    return out


def _trees():
    global _T
    if _T is None:
        try:
            with gzip.open(ROOT / "private" / "planning.json.gz", "rt") as f:
                d = json.load(f)
            _T = ([a for a in d.get("trees") or [] if TPO.search(a["t"])], d.get("zones") or [], d["at"], d["km"])
        except (OSError, ValueError, KeyError):
            _T = ([], [], None, 0)
    return _T


def trees(lat, lng, key="", ring=None):
    """What's on record about protected trees. key is 'GU9 8AA|12' when the house is known.
      {"n", "year"}  work on protected trees was asked for at this address
      {"zone"}       inside a published tree order
      {"near"}       only asked for near by: the records are pinned to the postcode, so no closer than that
      {}             nothing found, which isn't proof there are none
      None           outside the area Scout has records for"""
    apps, zones, at, km = _trees()
    if not at or lat is None or lng is None:
        return None
    far = lambda a, b: math.hypot((a[0] - b[0]) * 111.32, (a[1] - b[1]) * 69.8)
    if far((lat, lng), at) > km:
        return None
    here = [a for a in apps if key and a.get("k") == key]
    if here:
        return {"n": len(here), "year": int(max(a["d"] for a in here)[:4] or 0)}
    for z in zones:
        if any(len(r) > 2 and _inside(lat, lng, r) for r in z["r"]) or (z["at"] and ring and _inside(*z["at"], ring)):
            return {"zone": True}
    near = sum(far(a["at"], (lat, lng)) < NEAR_KM for a in apps)
    return {"near": near} if near else {}
