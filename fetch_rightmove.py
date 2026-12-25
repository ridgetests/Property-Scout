#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fetch_rightmove.py -- complete on-market listings for the patch, via Rightmove.

WHY THIS EXISTS
---------------
The per-agent website scraper (fetch_agents.py) only covers ~14 agents we hand-maintain,
misses JS-rendered sites, and guesses coords from postcodes. Rightmove aggregates EVERY
agent's stock and Firecrawl's Alexandria exposes it as structured records -- with real
coordinates, property type, Sold-STC/Under-Offer status, floor-area size, photos, agent,
and "added / price-reduced" flags. One area search returns all of it.

SOURCE: Firecrawl Alexandria -> rightmove-co-uk / property-listings/search. Needs a
Firecrawl API key (free tier to start) in the env var FIRECRAWL_API_KEY. Billed ~5
Firecrawl credits per page (24 listings). Download-ish: one paginated pull per run,
budget-capped. Runs in GitHub Actions (open internet), NOT the dev sandbox.

Produces the SAME property shape the engine already renders, so it drops into the
pipeline alongside Homedata + agent listings. Standalone it prints a diagnostic summary.

  pip install requests
  FIRECRAWL_API_KEY=fc-xxxx python3 fetch_rightmove.py
"""

import json
import os
import re
import sys
import time

# Firecrawl REST. The nightly runs this in Actions; the endpoint mirrors the MCP
# `firecrawl_scrape` call (an `alexandria` body in place of a `url`). Overridable so we
# can correct it from the first diagnostic run without a code change.
FIRECRAWL_API = os.environ.get("FIRECRAWL_API", "https://api.firecrawl.dev/v2/scrape")
FIRECRAWL_KEY = os.environ.get("FIRECRAWL_API_KEY", "").strip()

# Search scope. Centre on the home patch (GU10 4RW = Boundstone) so the radius covers the
# bowl (GU9/GU10/Churt/Frensham/Tilford) with little spill north into Farnborough/Fleet,
# which the AREA_POLYGON clip removes anyway.
LOCATION = os.environ.get("PS_RM_LOCATION", "GU10 4RW")
RADIUS_MILES = float(os.environ.get("PS_RM_RADIUS", "3"))
MAX_PAGES = int(os.environ.get("PS_RM_MAX_PAGES", "12"))        # 12 * 5 credits = 60 max/run
PAGE_DELAY = float(os.environ.get("PS_RM_DELAY", "1.0"))

OUTPUT = os.environ.get("PS_OUTPUT", "")   # set to write JSON; empty = print summary only


def _search_options(page):
    """Match the engine's existing thesis + SEARCH config where available."""
    try:
        from run import SEARCH
        mn, mx, beds = SEARCH.get("min_price"), SEARCH.get("max_price"), SEARCH.get("min_beds")
    except Exception:
        mn, mx, beds = 450000, 850000, 2
    opts = {"location": LOCATION, "radius_miles": RADIUS_MILES,
            "property_types": ["detached"], "min_bedrooms": beds or 2,
            "max_price": mx or 850000, "sort": "newest", "page": page,
            "include_unavailable": False}
    if mn:
        opts["min_price"] = mn
    return opts


def _run_capability(session, options):
    """Execute the Rightmove search via Firecrawl. Returns parsed JSON or raises."""
    body = {"alexandria": {"provider": "rightmove-co-uk",
                           "capability": "property-listings/search", "options": options}}
    r = session.post(FIRECRAWL_API, json=body, timeout=120)
    if r.status_code == 404:
        raise SystemExit("ABORT: Firecrawl endpoint %s returned 404 -- the Alexandria REST "
                         "path is different. Set FIRECRAWL_API to the correct URL and re-run."
                         % FIRECRAWL_API)
    if r.status_code in (401, 403):
        raise SystemExit("ABORT: Firecrawl rejected the key (%d). Check the FIRECRAWL_API_KEY "
                         "secret." % r.status_code)
    r.raise_for_status()
    return r.json()


def _extract(obj):
    """Walk the response and pull (results_list, next_cursor), robust to wrapping."""
    found = {"results": None, "next_cursor": None}

    def walk(o):
        if isinstance(o, dict):
            res = o.get("results")
            if isinstance(res, list) and (not res or isinstance(res[0], dict)):
                if found["results"] is None:
                    found["results"] = res
                if o.get("next_cursor") is not None:
                    found["next_cursor"] = o.get("next_cursor")
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(obj)
    return found["results"] or [], found["next_cursor"]


_PC_RE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b", re.I)
_OUT_RE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\b(?!\s*\d[A-Z]{2})", re.I)


def _postcode(addr):
    m = _PC_RE.search(addr or "")
    if m:
        return m.group(1).upper()
    m = _OUT_RE.search((addr or "").upper())
    return m.group(1) if m else ""


def _floor_m2(size):
    """'3,358 sq. ft.' -> internal m2; handles sq ft and sq m."""
    if not size:
        return None
    m = re.search(r"([\d,]+(?:\.\d+)?)\s*sq\.?\s*(ft|m)", str(size), re.I)
    if not m:
        return None
    n = float(m.group(1).replace(",", ""))
    return round(n * (0.092903 if m.group(2).lower() == "ft" else 1.0))


def _to_property(r):
    """Rightmove search card -> the engine's property dict (mirrors listing_to_property)."""
    price = int((r.get("price") or {}).get("amount") or 0)
    if not price:
        return None
    addr = (r.get("address") or "").strip()
    sub = (r.get("property_type") or "").lower()
    ptype = ("bungalow" if "bungalow" in sub else "detached" if "detached" in sub
             else "flat" if ("flat" in sub or "apartment" in sub) else sub or "house")
    agent = (r.get("agent") or {})
    reason = (r.get("listing_update_reason") or "").lower()
    img = (r.get("images") or [None])[0]
    return {
        "id": "rm_" + str(r.get("id") or ""),
        "address": addr, "postcode": _postcode(addr),
        "street": addr.split(",")[0].strip() if addr else "",
        "lat": r.get("latitude"), "lng": r.get("longitude"),
        "property_type": ptype, "beds": int(r.get("bedrooms") or 0), "price": price,
        "status": "live", "streetview_url": "",
        "floor_area_m2": _floor_m2(r.get("size")),
        "source": {"portal": "rightmove", "listing_id": str(r.get("id") or ""),
                   "url": r.get("url") or "", "agent": agent.get("name") or "", "uprn": ""},
        "source_label": "RIGHTMOVE",
        "media": {"photo_count": r.get("image_count") or 0, "has_floorplan": bool(r.get("floorplan_count")),
                  "thumb_url": "", "photo_url": img or ""},
        "description_raw": r.get("summary") or "",
        "rm_status": r.get("status") or "available",     # Sold STC / Under Offer / etc.
        "added_or_reduced": r.get("added_or_reduced") or "",
        "first_seen": r.get("first_visible_date") or "",
        "enrichment": {"market": {"reductions": 1 if "reduc" in reason else 0,
                                  "is_reduced": "reduc" in reason,
                                  "status": r.get("status"), "dom": None,
                                  "added_date": r.get("first_visible_date")}},
        "tenure": r.get("tenure") or "",
    }


def fetch_rightmove_leads():
    """All on-market detached houses in the patch, as engine property dicts. [] on failure."""
    if not FIRECRAWL_KEY:
        print("  Rightmove: FIRECRAWL_API_KEY not set -- skipping")
        return []
    try:
        import requests
    except Exception:
        return []
    # precise area clip, if run.py exposes the polygon (Rightmove gives real coords!)
    in_poly = None
    try:
        from run import AREA_POLYGON, _in_polygon
        in_poly = lambda la, lo: _in_polygon(la, lo, AREA_POLYGON)
    except Exception:
        print("  (run.AREA_POLYGON unavailable; keeping all results in radius)")

    s = requests.Session()
    s.headers.update({"Authorization": "Bearer " + FIRECRAWL_KEY, "Content-Type": "application/json"})
    raw, page, pages = [], 1, 0
    announced = False
    while page <= MAX_PAGES:
        try:
            data = _run_capability(s, _search_options(page))
        except SystemExit:
            raise
        except Exception as e:
            print("  Rightmove page %d failed: %s" % (page, e))
            break
        results, nxt = _extract(data)
        if not announced:
            announced = True
            def _loc(o):
                if isinstance(o, dict):
                    if isinstance(o.get("location"), dict) and o["location"].get("name"):
                        return o["location"]["name"]
                    for v in o.values():
                        r = _loc(v)
                        if r:
                            return r
                elif isinstance(o, list):
                    for v in o:
                        r = _loc(v)
                        if r:
                            return r
                return None
            print("  Rightmove area: %s (radius %gmi)" % (_loc(data) or LOCATION, RADIUS_MILES))
        pages += 1
        raw.extend(results)
        print("  page %d: %d listings%s" % (page, len(results), " (last)" if not nxt else ""))
        if not nxt or not results:
            break
        try:
            page = int(nxt)
        except Exception:
            page += 1
        time.sleep(PAGE_DELAY)

    props, dropped_area, dropped_status = [], 0, 0
    for r in raw:
        if (r.get("status") or "").strip():          # Sold STC / Under Offer / Reserved
            dropped_status += 1
            continue
        p = _to_property(r)
        if not p:
            continue
        if in_poly and p["lat"] is not None and not in_poly(p["lat"], p["lng"]):
            dropped_area += 1
            continue
        props.append(p)
    print("  Rightmove: %d pages / %d raw / %d dropped off-market / %d dropped out-of-area "
          "-> %d listings" % (pages, len(raw), dropped_status, dropped_area, len(props)))
    return props


def main():
    import collections
    props = fetch_rightmove_leads()
    if not props:
        print("No Rightmove listings (key missing, endpoint wrong, or none in area).")
        return
    print("\n=== RIGHTMOVE DIAGNOSTIC ===")
    print("in-patch detached listings: %d" % len(props))
    ag = collections.Counter((p["source"]["agent"] or "?") for p in props)
    print("distinct agents: %d" % len(ag))
    for a, n in ag.most_common(20):
        print("  %3d  %s" % (n, a))
    withimg = sum(1 for p in props if p["media"]["photo_url"])
    withfa = sum(1 for p in props if p.get("floor_area_m2"))
    print("with photo: %d | with floor area: %d" % (withimg, withfa))
    print("price range: £%s - £%s" % (min(p["price"] for p in props), max(p["price"] for p in props)))
    print("\nsample 5:")
    for p in sorted(props, key=lambda x: x["price"])[:5]:
        print("  £%s %s %dbed - %s - %s - %s" % (p["price"], p["property_type"], p["beds"],
              p["address"][:48], p["source"]["agent"], p["added_or_reduced"]))
    if OUTPUT:
        json.dump({"listings": props, "count": len(props)}, open(OUTPUT, "w"), separators=(",", ":"))
        print("\nwrote %s (%d)" % (OUTPUT, len(props)))


if __name__ == "__main__":
    main()
