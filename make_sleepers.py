#!/usr/bin/env python3
"""Sleeping doer-uppers: homes near Weydon School that aren't for sale but fit what Steve wants.

A big plot with one modest house on it, held a long time, with a poor energy rating. Nothing here
is scraped: it crosses files Scout already holds.

  plots_waverley.json.gz     plot outlines (HM Land Registry INSPIRE)
  uprn_coords.json.gz        one point per address (OS Open UPRN)
  footprints_bowl.json.gz    building footprints (OS OpenMap Local)
  price_paid_region.json.gz  sales since 2000 (HM Land Registry)
  epc_region.json.gz         energy certificates. When it carries each certificate's UPRN, rating
                             and date (make_epc.py writes them from a fresh download), a plot is tied
                             to its exact address. Without them only the street can be guessed.
  epc_seen.json.gz           certificates found by sweep_epc.py, newest first (optional)

Writes docs/sleepers.json.   python make_sleepers.py
"""
from __future__ import annotations

import datetime
import gzip
import json
import math
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "docs" / "sleepers.json"

WEYDON, REACH_KM = (51.2020, -0.8144), 4.35       # keep in step with run.py
HOME_PLOT_M2 = 417
MIN_PLOT, MAX_PLOT = 600, 8_000                   # m2: clearly bigger than home (417), short of a smallholding
SWEET_PLOT = 2_500                                # beyond this a plot is likelier an estate than a doer-upper in budget
MIN_HOUSE, MAX_HOUSE = 45, 400                    # footprint m2 of the main building (maps often merge the garage in)
MAX_COVER = 30                                    # % of the plot built on
NOT_HOMES = {"school", "retail", "industrial", "commercial", "church", "chapel", "hospital", "warehouse", "office", "hotel",
             "pub", "supermarket", "kindergarten", "college", "university", "civic", "public", "sports_centre", "service"}
KEEP = 400
CELL = 0.002                                      # grid square, about 200 m


def km(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    x = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(x))


def inside(lat, lng, ring):
    hit, j = False, len(ring) - 1
    for i in range(len(ring)):
        (yi, xi), (yj, xj) = ring[i], ring[j]
        if (xi > lng) != (xj > lng) and lat < (yj - yi) * (lng - xi) / (xj - xi) + yi:
            hit = not hit
        j = i
    return hit


def load(name, key):
    try:
        with gzip.open(ROOT / name, "rt") as f:
            return json.load(f).get(key) or {}
    except (OSError, ValueError):
        return {}


def grid(points):
    g = defaultdict(list)
    for item, (la, lo) in points:
        g[(int(la / CELL), int(lo / CELL))].append((la, lo, item))
    return g


def within(g, b):
    for i in range(int(b[0] / CELL), int(b[1] / CELL) + 1):
        for j in range(int(b[3] / CELL) - 1, int(b[2] / CELL) + 2):      # longitudes are negative here
            for la, lo, item in g.get((i, j), ()):
                if b[0] <= la <= b[1] and b[2] <= lo <= b[3]:
                    yield la, lo, item


def thin(ring, n=14):
    """A plot outline in few enough points to draw, relative to nothing: plain lat/lng pairs."""
    step = max(1, len(ring) // n)
    return [[round(a, 5), round(b, 5)] for a, b in ring[::step]]


def candidates(parcels, uprns, prints, shapes=()):
    """Plots within reach holding one home with plenty of ground around it."""
    near = [p for p in parcels if km(WEYDON, ((p["b"][0] + p["b"][1]) / 2, (p["b"][2] + p["b"][3]) / 2)) <= REACH_KM + 0.3]
    near.sort(key=lambda p: p["a"])
    ug = grid((u, c) for u, c in uprns.items() if abs(c[0] - WEYDON[0]) < 0.06 and abs(c[1] - WEYDON[1]) < 0.09)
    fg = grid((f["a"], f["c"]) for f in prints)
    og = grid((b["u"], b["c"]) for b in shapes if b.get("u") in NOT_HOMES)
    owner = {}                                   # each address belongs to the smallest plot around it
    held = defaultdict(list)
    for p in near:
        for la, lo, u in within(ug, p["b"]):
            if u not in owner and inside(la, lo, p["r"]):
                owner[u] = id(p)
                held[id(p)].append((u, la, lo))
    out = []
    for p in near:
        homes = held.get(id(p), [])
        if not (MIN_PLOT <= p["a"] <= MAX_PLOT and 1 <= len(homes) <= 2):
            continue
        sizes = sorted((a for la, lo, a in within(fg, p["b"]) if inside(la, lo, p["r"])), reverse=True)
        if sizes and not MIN_HOUSE <= sizes[0] <= MAX_HOUSE:
            continue                              # no footprint at all is fine: the map leaves some houses out
        cover = round(100 * sum(sizes) / p["a"]) if sizes else None
        if (cover or 0) > MAX_COVER or any(inside(la, lo, p["r"]) for la, lo, _ in within(og, p["b"])):
            continue
        u, la, lo = homes[0]
        d = round(km(WEYDON, (la, lo)), 1)
        if d > REACH_KM:
            continue
        out.append({"uprn": u, "lat": round(la, 6), "lng": round(lo, 6), "plot_m2": p["a"], "house_m2": sizes[0] if sizes else None,
                    "buildings": len(sizes), "cover": cover, "km": d, "ring": thin(p["r"]), "homes": len(homes)})
    return out


def street_guess(c, geo, streets):
    """Nearest known postcode and its street. A guess until certificates carry UPRNs."""
    best = min(geo, key=lambda pc: (geo[pc][0] - c["lat"]) ** 2 + ((geo[pc][1] - c["lng"]) * 0.63) ** 2, default=None)
    if best and km(geo[best], (c["lat"], c["lng"])) <= 0.15:
        return best, streets.get(best)
    return None, None


def evidence(c, by_uprn, sales, today):
    """What the records say about this exact home, when a certificate can be tied to it."""
    e = by_uprn.get(str(c["uprn"]))
    if not e or "|ANNEXE" in e[0]:
        return {}
    key, cert = e
    pc, _, paon = key.partition("|")
    out = {"address": f"{paon.title()}, {pc}", "postcode": pc, "form": cert.get("form"), "floor_m2": cert.get("fa"),
           "band": (cert.get("rating") or "")[:1].upper() or None, "cert": (cert.get("date") or "")[:10] or None}
    mine = sorted((s for s in sales.get(pc, ()) if s["n"] == paon), key=lambda s: s["d"])
    if mine:
        out["sold"], out["sold_for"] = mine[-1]["d"][:10], mine[-1]["p"]
    return out


BUDGET = 850_000
CLEARLY_OVER = 1.2                               # estimates run 10-15% out, so allow for that before ruling out
OFF_MARKET_WORDS = re.compile(r"sold|under offer|sale agreed|for sale|listed", re.I)


def on_market(listings, geo):
    """Agents' map pins for homes that are for sale, under offer or sold. A pin sitting on its
    postcode's centre could be any house there, so it's left out."""
    out = []
    for r in listings:
        la, lo, pc = r.get("lat"), r.get("lng"), r.get("postcode")
        if la is None or lo is None or not OFF_MARKET_WORDS.search(r.get("status") or "Listed"):
            continue
        mid = geo.get(pc)
        if mid and km(mid, (la, lo)) < 0.012:
            continue
        out.append((r.get("price"), (la, lo)))
    return grid(out)


def worth(ev, pc, street, sales_by_street, run):
    """Roughly what it would fetch, or None. Its own last sale brought up to date, then similar-sized
    homes nearby, then the cheaper end of what detached homes on the street have gone for."""
    vals = []
    if ev.get("sold_for"):
        now = run._restate(ev["sold_for"], "detached", int(ev["sold"][:4]))
        if now:
            vals.append(now)
    if ev.get("floor_m2"):
        got = run.value_from_similar(pc, street, "detached", floor_m2=ev["floor_m2"])
        if got:
            vals.append(got["est_mid"])
    if vals:
        return min(vals)
    v = sorted(x for x in sales_by_street.get((street or "", (pc or "").split(" ")[0]), ()) if x)
    return v[len(v) // 4] if len(v) >= 4 else None


def new_id(uprn):
    """A short code in place of the address number. The app can work out the same code from an old
    id, so shortlists survive (32-bit FNV-1a; keep in step with sleepers.html)."""
    h = 2166136261
    for ch in f"sl_{uprn}":
        h = ((h ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    return f"s{h:08x}"


def score(c, ev, complete, today):
    """0 to 100, with the reasons. Geometry alone can reach about 55; the records do the rest."""
    x = c["plot_m2"] / HOME_PLOT_M2
    pts, why, out = 38 * x / (x + 2.2), [f"Plot {x:.1f}× yours"], False
    if c["plot_m2"] > SWEET_PLOT:
        pts *= max(0.55, 1 - (c["plot_m2"] - SWEET_PLOT) / 9000)
    cover = c["cover"] if c["cover"] is not None else 15
    if cover <= 7:
        pts += 9; why.append(f"Only {cover}% built on")
    elif cover <= 12:
        pts += 5
    elif cover > 20:
        pts -= 4
    if c["house_m2"] and c["house_m2"] <= 110:
        pts += 5; why.append("Modest house for the plot")
    pts += 6 * (1 - c["km"] / REACH_KM)
    year = today.year
    if ev:
        sold = int(ev["sold"][:4]) if ev.get("sold") else None
        if sold and year - sold < 6:
            out = True                                   # bought recently: not sleeping
        elif sold and year - sold >= 15:
            pts += 12; why.append("No sale on record for 15 years or more")
        elif not sold:
            pts += 18; why.append("No sale on record since 2000")
        band = ev.get("band") or ""
        if band and band in "EFG":
            pts += 14; why.append("Poor energy rating")
        elif band == "D":
            pts += 5
        elif band and band in "AB":
            pts -= 10
        if ev.get("cert") and (today - datetime.date.fromisoformat(ev["cert"])).days <= 150 and not (sold and year - sold < 3):
            pts += 14                                    # a sign it may be sold soon: moves it up, but isn't published
        if (ev.get("form") or "Detached") not in ("Detached", "Not Recorded", ""):
            out = True                                   # a semi or terrace on a big plot: not the brief
    elif complete:
        pts += 12; why.append("No energy certificate, so not sold or let since 2008")
    return max(0, min(100, round(pts))), why, out


def build(today=None):
    today = today or datetime.date.today()
    certs = load("epc_region.json.gz", "certs")
    for k, v in load("private/epc_seen.json.gz", "certs").items():   # from sweep_epc.py: fresher, with UPRNs
        certs[k] = {**certs.get(k, {}), **{a: b for a, b in v.items() if b}}
    swept = set(load("private/epc_seen.json.gz", "checked"))
    by_uprn = {str(v["uprn"]): (k, v) for k, v in certs.items() if v.get("uprn")}
    whole = len(by_uprn) > 0.5 * len(certs) > 0          # the bulk file itself carries UPRNs
    sales = defaultdict(list)
    for s in load("price_paid_region.json.gz", "sales"):
        sales[s["pc"]].append(s)
    streets = {pc: Counter(s["s"] for s in v if s.get("s")).most_common(1)[0][0].title() for pc, v in sales.items() if any(s.get("s") for s in v)}
    geo = {}
    try:
        con = sqlite3.connect(ROOT / "data" / "scout.db")
        geo = {pc: (la, lo) for pc, la, lo in con.execute("select postcode, lat, lng from geocache where lat is not null") if " " in pc}
    except sqlite3.Error:
        pass
    try:
        listings = json.loads((ROOT / "agent_listings.json").read_text())
    except (OSError, ValueError):
        listings = []
    market = on_market(listings, geo)
    import run
    run._sales_by_district()
    by_street = defaultdict(list)
    for pc, v in sales.items():
        for s in v:
            if s["t"] == "detached" and s["d"] >= f"{today.year - 8}" and s.get("s"):
                by_street[(s["s"].title(), pc.split(" ")[0])].append(run._restate(s["p"], "detached", int(s["d"][:4])))
    rows, left_out = [], Counter()
    for c in candidates(load("plots_waverley.json.gz", "parcels"), load("uprn_coords.json.gz", "uprns"), load("footprints_bowl.json.gz", "buildings"),
                        load("building_polygons.json.gz", "buildings")):
        ev = evidence(c, by_uprn, sales, today)
        pc, street = (ev.get("postcode"), streets.get(ev.get("postcode"))) if ev else street_guess(c, geo, streets)
        # "No certificate" only means something where every certificate there has been looked at.
        pts, why, drop = score(c, ev, whole or pc in swept, today)
        if drop:
            continue
        ring = c.pop("ring")
        la, lo = [p[0] for p in ring], [p[1] for p in ring]
        if any(inside(a, b, ring) for a, b, _ in within(market, [min(la), max(la), min(lo), max(lo)])):
            left_out["sold or on the market"] += 1
            continue
        est = worth(ev, pc, street, by_street, run)
        if est and est > BUDGET * CLEARLY_OVER:
            left_out["over budget"] += 1
            continue
        # This file is public. The address, its records and any sign of a sale stay out of it.
        rows.append({"id": new_id(c.pop("uprn")), **c, "score": pts, "why": why, "street": street,
                     "checked": bool(ev), "priced": bool(est), "ring": ring})
    rows.sort(key=lambda r: -r["score"])
    out = {"generated": today.isoformat(), "school": {"at": list(WEYDON), "reach_km": REACH_KM}, "found": len(rows),
           "exact": sum(1 for r in rows[:KEEP] if r["checked"]), "left_out": dict(left_out), "sleepers": rows[:KEEP]}
    return out


if __name__ == "__main__":
    data = build()
    OUT.write_text(json.dumps(data, separators=(",", ":")))
    print(f"- sleepers: {data['found']} plots fit, kept the best {len(data['sleepers'])}; {data['exact']} checked against their records; left out {data['left_out']}")
