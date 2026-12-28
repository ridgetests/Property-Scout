#!/usr/bin/env python3
"""A slow walk round the energy-certificate register, a few postcodes a night.

A home needs a certificate before it can be marketed, so a brand-new one on a long-held house
is a sign it may be about to sell. The register's search also gives each certificate's UPRN,
which ties a plot on the map to its exact address.

Gentle by design: SWEEP_BUDGET postcodes a run (default 40), a second apart, after the main run
has taken what it needs, and it stops at the first sign of a limit. Postcodes with promising
plots go first; then the ones not looked at for longest. Writes epc_seen.json.gz.
"""
from __future__ import annotations

import datetime
import gzip
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import make_sleepers as M  # noqa: E402
from make_epc import _norm_pc, _paon  # noqa: E402

SEEN = ROOT / "private" / "epc_seen.json.gz"         # address by address, so never committed: kept in the Actions cache
BUDGET = int(os.environ.get("SWEEP_BUDGET") or 40)
DISTRICTS = {"GU9", "GU10"}


def load_seen():
    try:
        with gzip.open(SEEN, "rt") as f:
            d = json.load(f)
            return {"checked": d.get("checked") or {}, "certs": d.get("certs") or {}}
    except (OSError, ValueError):
        return {"checked": {}, "certs": {}}


def read_search(pc, data):
    """The newest certificate for each address in one postcode's search results."""
    rows = (data or {}).get("data") or []
    out = {}
    for c in rows if isinstance(rows, list) else [rows]:
        paon = _paon(str(c.get("addressLine1") or ""))
        if not paon:
            continue
        key, date = f"{pc}|{paon}".upper(), str(c.get("registrationDate") or "")[:10]
        if key in out and out[key]["date"] >= date:
            continue
        out[key] = {"uprn": str(c.get("uprn") or ""), "rating": str(c.get("currentEnergyEfficiencyBand") or "")[:1].upper(), "date": date}
    return out


def order(want, checked, budget):
    """Never-seen postcodes with the most promising plots first, then the longest unseen."""
    fresh = sorted((pc for pc in want if pc not in checked), key=lambda pc: -want[pc])
    stale = sorted((pc for pc in want if pc in checked), key=lambda pc: checked[pc])
    return (fresh + stale)[:budget]


def main():
    import run
    if not run.EPC_API_KEY:
        print("- certificate sweep: no key, skipped")
        return
    conn = run.db_connect()
    geo = run.load_geocache(conn)
    known = {k.split("|")[0] for k in M.load("epc_region.json.gz", "certs")} | {s["pc"] for s in M.load("price_paid_region.json.gz", "sales")}
    local = sorted(pc for pc in known if pc.split(" ")[0] in DISTRICTS)
    need = [pc for pc in local if pc not in geo]
    if need:                                              # one-off: place every local postcode on the map
        got = run.geocode(need)
        run.save_geocache(conn, got)
        geo.update(got)
        print(f"- certificate sweep: placed {len(got)} of {len(need)} postcodes on the map")
    near = {pc: geo[pc] for pc in local if pc in geo and M.km(M.WEYDON, geo[pc]) <= M.REACH_KM + 0.2}
    plots = M.candidates(M.load("plots_waverley.json.gz", "parcels"), M.load("uprn_coords.json.gz", "uprns"),
                         M.load("footprints_bowl.json.gz", "buildings"), M.load("building_polygons.json.gz", "buildings"))
    want = Counter({pc: 0 for pc in near})
    for c in plots:
        pc, _ = M.street_guess(c, near, {})
        if pc:
            want[pc] += 1
    for x in M.plans(datetime.date.today()):              # a certificate is what ties a planning lead to its plot
        pc = x["k"].split("|")[0]
        if pc in want:
            want[pc] += 100
    seen, today, done = load_seen(), datetime.date.today().isoformat(), 0
    for pc in order(want, seen["checked"], BUDGET):
        if run._dead("epc"):
            break
        data = run._epc_get("/api/domestic/search", {"postcode": pc})
        if data is None and run._dead("epc"):
            break
        seen["certs"].update(read_search(_norm_pc(pc), data))
        seen["checked"][pc] = today
        done += 1
        time.sleep(1.0)
    SEEN.parent.mkdir(exist_ok=True)
    with gzip.open(SEEN, "wt") as f:
        json.dump(seen, f, separators=(",", ":"))
    left = sum(1 for pc in want if pc not in seen["checked"])
    print(f"- certificate sweep: read {done} postcode(s); {len(seen['checked'])} of {len(want)} seen so far, {left} to go; {len(seen['certs'])} certificates")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:                                # never fail the nightly run over this
        print(f"- certificate sweep failed: {type(e).__name__}: {e}")
