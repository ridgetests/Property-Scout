#!/usr/bin/env python3
"""
PropertyScout - single-file runner (Homedata live-listings, free tier).

One file, no package folders. Only external dependency: requests.
Set USE_MOCK = False for live data.

Free-tier reality (discovered from the live response): live listings give
street + postcode + price + beds + type + motivation signals (reductions,
days-on-market), but NO uprn, NO coordinates, NO description. So:
  - addresses come from street + postcode
  - map pins come from geocoding the postcode (postcodes.io, free)
  - equity / plot need the paid per-property reveal, so they're parked
  - scoring normalises against whatever data is present
"""
from __future__ import annotations
import os, re, json, gzip, sqlite3, hashlib, time, math, html
from datetime import date, datetime, timezone, timedelta
from collections import Counter
from pathlib import Path
import ground

# ===========================================================================
# CONFIG
# ===========================================================================
USE_MOCK = False

SEARCH = {
    "max_price": 850_000,
    "min_price": 450_000,
    "areas": ["Waverley", "East Hampshire"],   # boundary names
    "min_beds": 2,
}
# Property types worth keeping (substring match, lowercase). Semis/terraces/
# flats/new-builds are filtered out as off-thesis.
TARGET_TYPES = ("detached", "bungalow", "cottage", "farm",
                "smallholding", "land", "plot", "equestrian")

# Home anchor (GU10 4RW, Wrecclesham) and the hand-drawn target patch: the rural
# bowl south of Farnham. Properties outside this polygon are dropped. Vertices are
# (lat, lng), tracing south-of-Farnham -> Tilford -> Churt -> Rowledge.
# This is the POSTCODE CENTRE, not the house: distances are shown to 0.1 mi so it makes no
# difference, and this repo is public. Do not add a house number or title number here.
HOME = (51.1918, -0.8054)
# The tight, hand-drawn core patch. AREA_POLYGON below is this grown outward by
# AREA_MARGIN_KM, so more nearby agent stock (Godalming/Haslemere/Alton edges)
# qualifies while the shape stays the same. Set AREA_MARGIN_KM = 0 to revert to the
# exact bowl. The Aldershot/Fleet district + locality excludes still trim the corners.
AREA_POLYGON_BASE = [
    (51.268, -0.826), (51.248, -0.792), (51.236, -0.752), (51.232, -0.700), (51.222, -0.664),
    (51.196, -0.646), (51.186, -0.632), (51.160, -0.660), (51.143, -0.716), (51.148, -0.760),
    (51.138, -0.802), (51.132, -0.812), (51.160, -0.858), (51.192, -0.845), (51.212, -0.836),
    (51.224, -0.816), (51.240, -0.875), (51.255, -0.884),
]
AREA_MARGIN_KM = 2.5   # how far to grow the core patch outward, in km (0 = exact bowl)


def _convex_hull(points):
    """Monotone-chain convex hull (lat, lng). Removes the concave dimples in the
    hand-drawn patch so the widened catchment is guaranteed to CONTAIN the original -
    a buffer must only ever add area, never carve a sliver out of it."""
    pts = sorted(set(points))
    if len(pts) <= 2:
        return list(pts)
    def cross(o, a, b):
        return (a[0]-o[0])*(b[1]-o[1]) - (a[1]-o[1])*(b[0]-o[0])
    lower = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _expand_polygon(poly, km):
    """Grow a CONVEX lat/lng polygon outward by ~km in every direction, keeping its
    shape, by pushing each vertex that far further from the polygon's centre. On a
    convex polygon this is always a proper superset. Zero new dependencies."""
    if not poly or km <= 0:
        return list(poly)
    clat = sum(p[0] for p in poly) / len(poly)
    clng = sum(p[1] for p in poly) / len(poly)
    cosl = math.cos(math.radians(clat))
    out = []
    for lat, lng in poly:
        y = (lat - clat) * 111.0                 # km north of centre
        x = (lng - clng) * 111.0 * cosl          # km east of centre
        r = math.hypot(x, y)
        if r == 0:
            out.append((lat, lng)); continue
        s = (r + km) / r                         # extend the radius by km
        out.append((round(clat + (y * s) / 111.0, 4),
                    round(clng + (x * s) / (111.0 * cosl), 4)))
    return out


# Convex hull first (guarantees the buffer never drops core area), then grow it out.
AREA_POLYGON = _expand_polygon(_convex_hull(AREA_POLYGON_BASE), AREA_MARGIN_KM)

RIGHTMOVE_ENABLED = os.environ.get("PS_RIGHTMOVE", "") == "1"   # off by default: owner's call to switch on
AGENTS_ENABLED = True   # local estate-agent website listings (fetch_agents.py) - the
                        # portal-free "Rightmove replacement". Fully guarded: any failure
                        # or an unreachable site can never break the nightly run.
AUCTION_ENABLED = True
CLIVE_EMSON_URL = "https://www.cliveemson.co.uk/properties/"
AUCTION_HOUSE_URL = "https://www.auctionhouse.co.uk/sussexandhampshire/auction/search-results"
AUCTION_SKIP_TYPES = ("apartment", "flat", "maisonette", "garage", "commercial")
AUCTION_RADIUS_MI = 20  # auction stock is rarer, so cast a wider net than the polygon
PROBATE_ENABLED = True
PROBATE_LOCATION = "Farnham"   # Gazette accepts a town or full postcode
PROBATE_RADIUS_MI = 8          # probate is about your actual patch - keep it tight
PROBATE_LOOKBACK_DAYS = 120    # estates can take months to reach the market
# --- only surface probate leads that fit your buying criteria ---
PROBATE_MAX_PRICE = 900_000              # skip estimates above this
PROBATE_MIN_PRICE = 300_000              # skip cheap flats / small terraces
PROBATE_TYPES = ("detached", "semi", "terraced")   # houses only (excludes "flat"); widen/narrow freely
PROBATE_KEEP_UNKNOWN = True              # keep long-held homes Land Registry can't price (often the best)
HOME_FLOOR_AREA_M2 = 144                 # home internal floor area (m2), from floor plan
HOME_FOOTPRINT_M2 = 72                   # home ground-floor footprint (m2) = 144 floor / 2 storeys. The
                                         # home is a SEMI, so its OS footprint is merged with the neighbour
                                         # and can't be read directly - this is the derived baseline.
# Weydon School has no fixed catchment. Places go to siblings, then to children at a named partner
# primary by straight-line distance. In 2026 every place went that way: none reached "any other
# applicant". The furthest partner-primary offer was 4.52 km in 2024, 4.37 km in 2025 and 4.35 km
# in 2026 (Surrey's allocation reports). So the reach only means something for a child at a
# partner primary (Steve's is), and it moves a little each year. Check the year's figure.
WEYDON = (51.2020, -0.8144)              # the school's main buildings, Weydon Lane
WEYDON_REACH_KM = 4.35
RURAL_SETTING = 120                      # plots within about 380 m: fewer than this and it's countryside
NO_CARS_FACTOR = 0.85                    # a home with no vehicle access keeps this share of its score
LEASEHOLD_FACTOR = 0.85                  # you'd need the freeholder's say-so to extend, and the land isn't yours
MAYBE_AGED_FACTOR = 0.5                  # likely only for over 55s, but not certain
HOME_PLOT_M2 = 417                       # home plot (m2) in the same Land Registry layer used to
                                         # measure every candidate, so comparisons are like for like
HOME_PLOT_OUTLINE = [[-6.98, 18.9], [-2.09, 7.78], [-1.4, 6.67], [-0.7, 5.56], [0.7, 3.34], [16.05, -11.12], [8.37, -18.9], [2.09, -13.34], [-3.49, -8.9], [-3.49, -7.78], [-11.16, 2.22], [-12.56, 4.45], [-13.26, 5.56], [-13.95, 6.67], [-14.65, 6.67], [-16.05, 8.9]]  # plot shape, centred metres
PLOTS_FILE = Path(__file__).resolve().parent / "plots_waverley.json.gz"  # HMLR INSPIRE parcels
FOOTPRINTS_FILE = Path(__file__).resolve().parent / "footprints_bowl.json.gz"  # OS OpenMap Local buildings
PPD_FILE = Path(__file__).resolve().parent / "price_paid_region.json.gz"  # HM Land Registry Price Paid (local)
EPC_LOCAL_FILE = Path(__file__).resolve().parent / "epc_region.json.gz"  # bulk EPC certs for comps (optional)
UPRN_FILE = Path(__file__).resolve().parent / "uprn_coords.json.gz"  # OS Open UPRN -> precise coords (optional; built by make_uprn.py)
MIN_PLOT_M2 = 380                        # gate: smallest plot worth seeing (confirmed plots only)
UNCONFIRMED_PLOT_WEIGHT = 1 / 3          # how much a plot we can't tie to the house may move the score
DETACHED_ONLY = True                     # gate: drop clear non-detached dwellings
EXCLUDE_DISTRICTS = {"GU11", "GU12", "GU14", "GU51", "GU52"}  # Aldershot/Farnborough/Fleet - out of area
# Home-patch districts. Some agents (e.g. Andrew Lodge) publish only the OUTWARD code
# ("Frensham, GU10"), which geocodes to the district centroid -- a single point that can
# fall just outside the hand-drawn bowl even for a genuinely-local property. So an
# outward-only listing in one of these districts is kept (as an approximate-location lead)
# rather than dropped.
IN_AREA_OUTWARD = {"GU9", "GU10"}
EXCLUDE_LOCALITIES = {"Hale", "Badshot Lea", "Heath End", "Weybourne"}  # out-of-area GU9/GU10 sprawl

# Agents mostly write just "Farnham", so the words above miss most of these homes. This is the same area on the
# map: Hale, Heath End, Weybourne and Badshot Lea. Steve's choice, 28 Dec 2026: leave them out, but keep
# Folly Hill and the roads by Farnham Park (the notch in the south-west corner).
NORTH_SIDE = [(51.2265, -0.8000), (51.2265, -0.7450), (51.2600, -0.7450), (51.2600, -0.8120), (51.2333, -0.8120), (51.2333, -0.8000)]


def on_north_side(lat, lng):
    return lat is not None and lng is not None and _in_polygon(lat, lng, NORTH_SIDE)


_CAREHOME_RE = re.compile(
    r"(nursing home|care home|rest home|residential home|retirement home|"
    r"residential care|convalescent|care centre|nursing centre|nursing home|"
    r"\bnursing\b|\bcare of\b|\bc/o\b|hospice|almshouse|"
    r"sheltered housing|extra care|assisted living)", re.I)
_LOCALITY_RE = re.compile(
    r"\b(" + "|".join(re.escape(x) for x in EXCLUDE_LOCALITIES) + r")\b", re.I)


def _is_carehome(text):
    return bool(_CAREHOME_RE.search(text or ""))


def _is_excluded_locality(text):
    return bool(_LOCALITY_RE.search(text or ""))


# Some care homes appear in a probate notice by STREET ADDRESS ONLY, with no "care home"
# wording, so _is_carehome() above cannot catch them (e.g. "43 Waverley Lane" is Waverley
# Grange Care Home). A care home almost always owns its whole postcode, so a postcode match
# is safe. The authoritative source is the CQC register (care_homes_region.json.gz, built
# by make_carehomes.py); this hand seed is a fallback for when that file is absent.
KNOWN_CAREHOME_PCS = {
    "GU9 8BH",   # Waverley Grange Care Home, 43 Waverley Lane, Farnham
}
CAREHOMES_FILE = Path(__file__).resolve().parent / "care_homes_region.json.gz"  # CQC-derived (optional)
_CAREHOME_PCS = None


def _load_carehomes():
    """Care-home postcodes: the CQC-derived file (if present) merged with the hand seed.
    Absent file -> just the seed. Loaded once."""
    global _CAREHOME_PCS
    if _CAREHOME_PCS is not None:
        return _CAREHOME_PCS
    s = set(KNOWN_CAREHOME_PCS)
    try:
        with gzip.open(CAREHOMES_FILE, "rt") as f:
            for pc in json.load(f).get("postcodes", []):
                s.add(re.sub(r"\s+", " ", str(pc).strip().upper()))
        print(f"- loaded {len(s):,} care-home postcodes (CQC register + seed)")
    except Exception:
        pass
    _CAREHOME_PCS = s
    return s


def _is_known_carehome(postcode):
    return re.sub(r"\s+", " ", (postcode or "").strip().upper()) in _load_carehomes()


LISTING_EPC_CAP = 30                     # max subject EPC lookups for public listings per run (cached forever)
NOTICE_DETAIL_CAP = 15                   # max per-notice page fetches per run (politeness cap)
GAZETTE_CRAWL_DELAY = 10                  # seconds between Gazette requests (their published crawl-delay)
_UA = "Mozilla/5.0 (compatible; PropertyScout/1.0)"

# --- throttle circuit-breaker: first 429 from a source parks it for the rest of
# the run, so one rate-limit never snowballs into hundreds of hammering retries. ---
_DEAD = set()


def _dead(api):
    return api in _DEAD


def _kill(api, why=""):
    if api not in _DEAD:
        _DEAD.add(api)
        print(f"   \u26a0 backing off {api} for the rest of this run ({why}) - protects the quota")


def _throttled(e):
    """429 = rate-limited, 403 = blocked outright (e.g. cloud IPs refused).
    Either way: stop calling that source for the rest of this run."""
    t = str(e)
    return ("429" in t or "Too Many Requests" in t
            or "403" in t or "Forbidden" in t)

WEIGHTS = {"equity_residual": 20, "plot_size": 30, "structural": 25,
           "motivation": 20, "competition": 10, "location": 15}
RENO_RATE_PER_M2 = {"poor": 1200, "dated": 900, "fair": 600}
EXTENSION_ALLOWANCE = 40_000
LOW_COMP_THRESHOLD = 7

HOMEDATA_API_KEY = os.environ.get("HOMEDATA_API_KEY", "")
EPC_API_KEY = os.environ.get("EPC_API_KEY", "")          # free govt EPC register (GitHub secret)
EPC_BASE = "https://api.get-energy-performance-data.communities.gov.uk"
EPC_ENABLED = True
# Plot-sanity: a residential plot bigger than this is almost certainly a mis-matched
# enclosing parcel (estate/field), not the property's own plot. Reject rather than
# publish garbage (this is what produced a "4,323 m2 plot / 3,479 m2 house" on a semi).
MAX_PLAUSIBLE_PLOT_M2 = 4000   # ~1 acre; bigger = almost certainly a mis-matched estate/field parcel
MAX_PLAUSIBLE_MAIN_M2 = 600     # a single dwelling footprint above this = merged/estate polygon
MAX_PLAUSIBLE_COVERAGE = 60     # % of plot built on; above this the parcel match is suspect
HOMEDATA_BASE = os.environ.get("HOMEDATA_BASE", "https://api.homedata.co.uk")
ENRICH = False      # Homedata per-property enrichment (epc-checker + comparables). MUST
                    # stay False: Homedata is reserved for live listings only, and its
                    # ~100/month quota is burned fast by enrichment. Free EPC + local
                    # Price Paid do the enrichment now. Do not flip without a quota plan.
ENRICH_TOP_N = 25

ROOT = Path(__file__).parent
DB_PATH = ROOT / "data" / "scout.db"
OUT_PATH = ROOT / "docs" / "properties.json"

STRUCTURAL_TERMS = ["planning permission", "development potential", "scope to",
                    "potential to", "annexe", "outbuilding", "workshop", "barn",
                    "in need of modernisation", "modernisation", "renovation"]
MOTIVATION_TERMS = ["executor", "probate", "estate of", "sold as seen",
                    "no onward chain", "no chain", "cash buyers", "deceased"]


def _headers():
    return {"Authorization": f"Api-Key {HOMEDATA_API_KEY}", "Accept": "application/json"}


# ===========================================================================
# HOMEDATA  (boundary -> live listings -> optional enrichment)
# ===========================================================================
def resolve_boundary(name, conn=None):
    # A boundary name ("Waverley") maps to an ID that never changes, so cache it
    # permanently: this saves one Homedata call per area, every run. At 2 areas
    # that halves the daily Homedata usage (~120 -> ~60 calls/month).
    ck = f"homedata_boundary::{name}"
    cached = _cache_get(conn, ck)
    if cached and cached.get("id"):
        return cached["id"]
    import requests
    if _dead("homedata"):
        return None
    try:
        r = requests.get(f"{HOMEDATA_BASE}/boundaries/autocomplete/",
                         params={"q": name}, headers=_headers(), timeout=20)
        r.raise_for_status()
        results = r.json().get("results", [])
        if results:
            bid = results[0]["id"]
            print(f"   boundary '{name}' -> id {bid} ({results[0].get('name')})")
            _cache_put(conn, ck, {"id": bid, "name": results[0].get("name")})
            return bid
        print(f"   no boundary found for '{name}'")
    except Exception as e:
        print(f"   boundary lookup failed for '{name}': {e}")
        if _throttled(e):
            _kill("homedata", "429")
    return None


def fetch_listings(conn=None):
    if USE_MOCK or not HOMEDATA_API_KEY:
        return _mock_listings()
    import requests
    out = []
    for area in SEARCH["areas"]:
        if _dead("homedata"):
            break
        bid = resolve_boundary(area, conn)
        if not bid:
            continue
        params = {"boundary_id": bid, "transaction_type": "Sale",
                  "min_price": SEARCH["min_price"], "max_price": SEARCH["max_price"],
                  "bedrooms": SEARCH["min_beds"], "page_size": 200}
        try:
            r = requests.get(f"{HOMEDATA_BASE}/live-listings/search/",
                             params=params, headers=_headers(), timeout=30)
            r.raise_for_status()
            rows = r.json().get("results") or []
        except Exception as e:
            print(f"   Homedata listings failed for {area}: {e}")
            if _throttled(e):
                _kill("homedata", "429")
                break
            continue
        print(f"   {area}: {len(rows)} listing(s)")
        out.extend(rows)
        time.sleep(0.4)
    return out


def geocode(postcodes):
    """Postcode -> (lat, lng) via postcodes.io (free, no key). Full postcodes go through
    the bulk endpoint; OUTWARD-only codes (e.g. 'GU9', when a listing's full postcode was
    withheld/untrustworthy) resolve to the outward-district centroid via /outcodes, so the
    listing still lands in the right town instead of being dropped or mis-placed."""
    import requests
    out, uniq = {}, sorted({pc for pc in postcodes if pc})
    if _dead("postcodes"):
        return out
    full = [pc for pc in uniq if re.match(r"^[A-Z]{1,2}\d[A-Z\d]?\s+\d[A-Z]{2}$", pc.upper())]
    outward = [pc for pc in uniq if pc not in full]   # 'GU9', 'RG29', etc.
    for i in range(0, len(full), 100):
        if _dead("postcodes"):
            break
        chunk = full[i:i + 100]
        for attempt in range(3):
            try:
                r = requests.post("https://api.postcodes.io/postcodes",
                                  json={"postcodes": chunk}, timeout=30)
                r.raise_for_status()
                for item in r.json().get("result", []):
                    res = item.get("result")
                    if res and res.get("latitude"):
                        out[item["query"]] = (res["latitude"], res["longitude"])
                break
            except Exception as e:
                print(f"   geocode chunk attempt {attempt+1} failed: {e}")
                if _throttled(e):
                    _kill("postcodes", "429/403")
                    break                       # stop retrying/hammering this run
                time.sleep(1.5 * (attempt + 1))
        time.sleep(0.3)
    for code in outward:                          # deduped already; usually a handful
        if _dead("postcodes"):
            break
        try:
            r = requests.get(f"https://api.postcodes.io/outcodes/{code.strip().upper()}",
                             timeout=20)
            if r.status_code == 404:
                continue
            r.raise_for_status()
            res = r.json().get("result") or {}
            if res.get("latitude"):
                out[code] = (res["latitude"], res["longitude"])
        except Exception as e:
            print(f"   outcode geocode failed for {code}: {e}")
            if _throttled(e):
                _kill("postcodes", "429/403")
                break
        time.sleep(0.3)
    print(f"   geocoded {len(out)}/{len(uniq)} postcodes ({len(outward)} outward-only)")
    return out


def _eff_to_band(eff):
    if not eff:
        return ""
    return ("A" if eff >= 92 else "B" if eff >= 81 else "C" if eff >= 69 else
            "D" if eff >= 55 else "E" if eff >= 39 else "F" if eff >= 21 else "G")


def enrich_property(uprn):
    if not uprn or not ENRICH:
        return {}
    if USE_MOCK or not HOMEDATA_API_KEY:
        return {"epc": _MOCK_EPC.get(str(uprn), {}), "comps": _MOCK_COMPS.get(str(uprn), [])}
    if _dead("homedata"):
        return {}
    import requests
    out = {}
    try:
        r = requests.get(f"{HOMEDATA_BASE}/epc-checker/{uprn}/", headers=_headers(), timeout=20)
        r.raise_for_status()
        rec = r.json()
        fa = rec.get("epc_floor_area")
        out["epc"] = {"floor_area_m2": int(fa) if fa else None,
                      "rating": _eff_to_band(rec.get("current_energy_efficiency")),
                      "age_band": rec.get("construction_age_band") or ""}
    except Exception as e:
        print(f"      epc {uprn} failed: {e}")
    time.sleep(0.2)
    try:
        rc = requests.get(f"{HOMEDATA_BASE}/comparables/{uprn}/", headers=_headers(), timeout=20)
        rc.raise_for_status()
        rows = rc.json().get("comparables") or []
        out["comps"] = [{"price": int(c.get("sold_let_price") or 0),
                         "date": c.get("sold_let_date") or "",
                         "m2": c.get("epc_floor_area"), "renovated": None,
                         "distance_mi": round(c["distance_meters"] / 1609, 1)
                                        if c.get("distance_meters") else None}
                        for c in rows if c.get("sold_let_price")]
    except Exception as e:
        print(f"      comparables {uprn} failed: {e}")
    return out


def listing_to_property(row):
    if row.get("is_new_build"):
        return None
    price = int(row.get("latest_price") or row.get("price") or 0)
    if not price:
        return None
    sub = (row.get("property_type") or "").lower()
    if "semi" in sub or not any(t in sub for t in TARGET_TYPES):
        return None
    ptype = ("bungalow" if "bungalow" in sub else "detached" if "detached" in sub
             else "cottage" if "cottage" in sub else (sub.split()[0] if sub else "house"))
    street = (row.get("street") or "").strip()
    postcode = (row.get("postcode") or "").strip()
    addr = ", ".join(x for x in (street, postcode) if x) or "(address withheld)"
    pid = str(row.get("id") or hashlib.sha1(addr.lower().encode()).hexdigest()[:10])
    dom = row.get("days_on_market")
    reductions = row.get("times_reduced")
    if reductions is None:
        reductions = 1 if row.get("is_reduced") or row.get("reduced_date") else 0
    return {
        "id": pid, "address": addr, "postcode": postcode, "street": street,
        "lat": None, "lng": None,
        "property_type": ptype, "beds": int(row.get("bedrooms") or 0), "price": price,
        "status": "live", "relisted_count": 0,
        "source": {"portal": "homedata", "listing_id": str(row.get("id") or ""),
                   "url": "", "agent": row.get("agent_name") or "", "uprn": str(row.get("property_uprn") or "")},
        "media": {"photo_count": 0, "has_floorplan": False, "thumb_url": ""},
        "description_raw": row.get("description") or "",
        "enrichment": {"market": {"reductions": reductions, "is_reduced": bool(row.get("is_reduced")),
                                  "status": row.get("latest_status"), "dom": dom,
                                  "added_date": row.get("added_date")}},
        "comps": [],
    }


def _haversine_mi(a, b):
    R = 3958.8
    (la1, lo1), (la2, lo2) = a, b
    p1, p2 = math.radians(la1), math.radians(la2)
    dp, dl = math.radians(la2 - la1), math.radians(lo2 - lo1)
    h = math.sin(dp/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2 * R * math.asin(math.sqrt(h))


def _aerial_thumb(lat, lng, z=17):
    # keyless satellite tile centred near the property — shows the plot from above
    n = 2 ** z
    x = int((lng + 180.0) / 360.0 * n)
    yr = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(yr)) / math.pi) / 2.0 * n)
    return ("https://server.arcgisonline.com/ArcGIS/rest/services/"
            f"World_Imagery/MapServer/tile/{z}/{y}/{x}")


def _in_polygon(lat, lng, poly):
    x, y, inside, n = lng, lat, False, len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i][1], poly[i][0]
        xj, yj = poly[j][1], poly[j][0]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


# ===========================================================================
# SCORING  (dynamic denominator - only counts signals that have data)
# ===========================================================================
def _has(text, terms):
    t = (text or "").lower()
    return [w for w in terms if w in t]


def _reno_rate(p):
    r = ((p["enrichment"].get("epc") or {}).get("rating") or "").upper()
    return (RENO_RATE_PER_M2["poor"] if r in ("F", "G") else
            RENO_RATE_PER_M2["dated"] if r in ("E", "D") else RENO_RATE_PER_M2["fair"])


def _renovated_comp(p):
    fa = (p["enrichment"].get("epc") or {}).get("floor_area_m2")
    ppm2 = sorted(c["price"] / c["m2"] for c in p["comps"] if c.get("m2"))
    if fa and ppm2:
        return int(ppm2[len(ppm2) // 2] * fa * 1.15)
    return None


def _local_density(lat, lng, rad=0.0035):
    """Count parcels whose centre lies within ~380m; low = rural/open setting."""
    if lat is None or lng is None:
        return None
    n = 0
    for p in _load_parcels():
        b = p["b"]
        cy = (b[0] + b[1]) / 2
        cx = (b[2] + b[3]) / 2
        if abs(cy - lat) < rad and abs(cx - lng) < rad:
            n += 1
    return n


def build_reasons(p):
    """Two or three plain-language reasons this surfaced - the card headline."""
    m = p["enrichment"].get("market") or {}
    plot = p["enrichment"].get("plot") or {}
    eq = p["enrichment"].get("equity") or {}
    flags = p.get("flags") or []
    t = p["property_type"]; dom = m.get("dom") or 0; red = m.get("reductions") or 0
    out = []
    acres = plot.get("area_acres")
    if acres is not None:
        out.append(f"{acres:.2f}-acre plot")
    if eq.get("equity_gain") not in (None, 0) and eq.get("equity_gain", 0) > 0:
        out.append(f"~£{eq['equity_gain']:,} potential equity")
    if t in ("land", "plot"):
        out.append("Plot / land — build potential")
    elif t in ("farm", "smallholding", "equestrian"):
        out.append(f"{t.title()} — space & potential")
    elif t == "bungalow":
        out.append("Bungalow — extend / remodel")
    elif t == "cottage":
        out.append("Period cottage")
    if "sold_as_seen" in flags:
        out.append("Sold as seen — renovation")
    if "cash_buyers_only" in flags:
        out.append("Cash buyers only — value play")
    if red >= 2:
        out.append(f"Cut {red}× — motivated seller")
    elif "price_reduced" in flags:
        out.append("Recently reduced")
    if dom > 120:
        out.append(f"{dom} days unsold")
    if "priced_just_above" in flags:
        out.append("Priced just above a round number")
    if p.get("low_comp"):
        out.append("Low competition")
    seen, uniq = set(), []
    for r in out:
        if r not in seen:
            seen.add(r); uniq.append(r)
    p["reasons"] = uniq[:3] or ["In your target area"]
    return p


def detect_flags(p):
    flags = []; desc = (p["description_raw"] or "").lower()
    market = p["enrichment"].get("market") or {}
    if market.get("reductions"): flags.append("price_reduced")
    if (market.get("dom") or 0) > 120: flags.append("stale_listing")
    for thr in (500_000, 600_000, 650_000, 700_000, 750_000):
        if thr < p["price"] <= thr * 1.02:
            flags.append("priced_just_above"); break
    if "cash buyer" in desc or "cash only" in desc: flags.append("cash_buyers_only")
    if "sold as seen" in desc: flags.append("sold_as_seen")
    return flags


# ===========================================================================
# STORAGE
# ===========================================================================
SCHEMA = """
CREATE TABLE IF NOT EXISTS properties (id TEXT PRIMARY KEY, first_seen TEXT,
  last_seen TEXT, price INTEGER, payload TEXT);
CREATE TABLE IF NOT EXISTS price_history (id TEXT, date TEXT, price INTEGER);
CREATE TABLE IF NOT EXISTS geocache (postcode TEXT PRIMARY KEY, lat REAL, lng REAL);
CREATE TABLE IF NOT EXISTS epccache (k TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS apicache (k TEXT PRIMARY KEY, data TEXT);
"""


def _cache_get(conn, k):
    """Read a persisted API result (constraints/planning) from SQLite. None = miss."""
    if conn is None:
        return None
    row = conn.execute("SELECT data FROM apicache WHERE k=?", (k,)).fetchone()
    if row:
        try:
            return json.loads(row["data"])
        except Exception:
            return None
    return None


def _cache_put(conn, k, val):
    """Persist an API result so we never re-hit a rate-limited source for the same point."""
    if conn is None:
        return
    try:
        conn.execute("INSERT OR REPLACE INTO apicache VALUES (?,?)", (k, json.dumps(val)))
        conn.commit()
    except Exception:
        pass


def db_connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH); conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA); return conn


def load_geocache(conn):
    return {r["postcode"]: (r["lat"], r["lng"])
            for r in conn.execute("SELECT postcode, lat, lng FROM geocache")}


def seed_geocache_from_properties(conn):
    """Recover coords saved in past runs so a geocode outage can't blank us."""
    n = 0
    for r in conn.execute("SELECT payload FROM properties"):
        try:
            p = json.loads(r["payload"])
            pc, lat, lng = p.get("postcode"), p.get("lat"), p.get("lng")
            # a pin is one house, not the postcode: caching it would move every other home there
            if pc and lat is not None and lng is not None and not p.get("pinned"):
                conn.execute("INSERT OR IGNORE INTO geocache VALUES (?,?,?)", (pc, lat, lng))
                n += 1
        except Exception:
            pass
    conn.commit(); return n


def save_geocache(conn, coords):
    for pc, (lat, lng) in coords.items():
        conn.execute("INSERT OR REPLACE INTO geocache VALUES (?,?,?)", (pc, lat, lng))
    conn.commit()


def recover_from_db(conn):
    """Last-known in-area properties, for when fresh data can't be fetched."""
    seen = {}
    for r in conn.execute("SELECT payload FROM properties"):
        try:
            p = json.loads(r["payload"])
            if str(p.get("id","")).startswith("hd_"):
                continue
            if p.get("lat") is not None and _in_polygon(p["lat"], p["lng"], AREA_POLYGON):
                seen[p["id"]] = p
        except Exception:
            pass
    return sorted(seen.values(), key=lambda x: -x.get("score", 0))


_PARCELS = None


def _load_parcels():
    global _PARCELS
    if _PARCELS is not None:
        return _PARCELS
    try:
        with gzip.open(PLOTS_FILE, "rt") as f:
            _PARCELS = json.load(f).get("parcels", [])
        print(f"- loaded {len(_PARCELS)} INSPIRE parcels for plot sizing")
    except Exception as e:
        print(f"- plot data unavailable ({e}); plot gate disabled")
        _PARCELS = []
    return _PARCELS


def _pip(lat, lng, ring):
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        yi, xi = ring[i]
        yj, xj = ring[j]
        if ((xi > lng) != (xj > lng)) and (lat < (yj - yi) * (lng - xi) / (xj - xi) + yi):
            inside = not inside
        j = i
    return inside


def plot_for(lat, lng):
    """Plot area (m2) of the parcel containing this point - smallest containing parcel."""
    if lat is None or lng is None:
        return None
    best = None
    for p in _load_parcels():
        b = p["b"]
        if b[0] <= lat <= b[1] and b[2] <= lng <= b[3] and _pip(lat, lng, p["r"]):
            if best is None or p["a"] < best:
                best = p["a"]
    return best


_FOOTPRINTS = None


def _load_footprints():
    global _FOOTPRINTS
    if _FOOTPRINTS is not None:
        return _FOOTPRINTS
    try:
        with gzip.open(FOOTPRINTS_FILE, "rt") as f:
            _FOOTPRINTS = json.load(f).get("buildings", [])
        print(f"- loaded {len(_FOOTPRINTS)} building footprints")
    except Exception as e:
        print(f"- footprint data unavailable ({e})")
        _FOOTPRINTS = []
    return _FOOTPRINTS


def parcel_for(lat, lng):
    """Smallest parcel whose boundary contains the point (the property's own plot)."""
    if lat is None or lng is None:
        return None
    best = None
    for p in _load_parcels():
        b = p["b"]
        if b[0] <= lat <= b[1] and b[2] <= lng <= b[3] and _pip(lat, lng, p["r"]):
            if best is None or p["a"] < best["a"]:
                best = p
    return best


def analyze_buildings(parcel):
    """Footprints inside a parcel -> main house, outbuildings, plot coverage.
    Powers outbuilding/conversion detection and a floor-area fallback."""
    if not parcel:
        return {}
    b, ring = parcel["b"], parcel["r"]
    inside = []
    for f in _load_footprints():
        la, lo = f["c"]
        if b[0] <= la <= b[1] and b[2] <= lo <= b[3] and 0 < f["a"] < 50000 and _pip(la, lo, ring):
            inside.append(f["a"])
    if not inside:
        return {}
    inside.sort(reverse=True)
    main = inside[0]
    secondary = [a for a in inside[1:] if a >= 25]
    largest_sec = secondary[0] if secondary else 0
    cov = round(100 * sum(inside) / parcel["a"]) if parcel.get("a") else None
    out = {"main_m2": main, "buildings": len(inside),
           "largest_secondary_m2": largest_sec, "coverage_pct": cov}
    if largest_sec >= 100:
        out["outbuilding"] = "large"
    elif largest_sec >= 60:
        out["outbuilding"] = "medium"
    return out



def _excluded_type(typ):
    """True if a listing's type is NOT a detached house. Drops attached dwellings
    (semi/terrace/flat/maisonette/apartment) AND non-house types the estate-agent
    feed shouldn't carry (land/plot, development, farm/smallholding/
    equestrian, barn -- the barn engine handles those). A bare 'house'/'property'/
    'detached' is kept (pragmatic: the source often doesn't label detachment, so we
    keep the ambiguous ones rather than bin real detached houses)."""
    t = (typ or "").lower()
    return any(k in t for k in ("semi", "terrace", "flat", "maisonette", "apartment",
                                "land", "plot", "development", "farm",
                                "smallholding", "equestrian", "barn", "webpage"))


def _addr_is_flat(addr):
    """Flat/apartment given away by the address itself (e.g. 'Flat 2, ...')."""
    return bool(re.search(r"\b(flat|apartment|apt|maisonette|penthouse|bedsit|"
                          r"studio flat)\b", addr or "", re.I))


_CONSTRAINT_CACHE = {}
_PLANIT_CACHE = {}
_CONSTRAINT_PENALTY = {"green-belt": 0.25, "area-of-outstanding-natural-beauty": 0.12,
                       "conservation-area": 0.10, "article-4-direction-area": 0.08,
                       "listed-building": 0.30, "flood-risk-zone": 0.10}
_CONSTRAINT_LABEL = {"green-belt": "Green Belt", "area-of-outstanding-natural-beauty": "AONB",
                     "conservation-area": "Conservation Area", "article-4-direction-area": "Article 4",
                     "listed-building": "Listed", "flood-risk-zone": "Flood zone",
                     "national-park": "National Park",
                     "site-of-special-scientific-interest": "SSSI"}
# Datasets we ASK planning.data.gov.uk about. National Park + SSSI carry no listing
# penalty (not in _CONSTRAINT_PENALTY) but ARE hard Class-Q exclusions, so the barn
# scanner needs them in the returned `datasets`.
_CONSTRAINT_QUERY = tuple(_CONSTRAINT_PENALTY) + ("national-park",
                                                  "site-of-special-scientific-interest")


def fetch_constraints(lat, lng, conn=None):
    """Planning constraints at a point via planning.data.gov.uk (free, keyless).
    Returns {list, feasibility}. Feasibility is a 0.5-1.0 multiplier on the score.
    Results persist in SQLite (constraints are stable), so we hit the live source
    at most once per point ever - protecting access and keeping scores consistent."""
    if lat is None or lng is None:
        return {}
    key = (round(lat, 5), round(lng, 5))
    if key in _CONSTRAINT_CACHE:
        return _CONSTRAINT_CACHE[key]
    ck = f"CON|{key[0]}|{key[1]}"
    cached = _cache_get(conn, ck)
    if cached is not None:
        _CONSTRAINT_CACHE[key] = cached
        return cached
    if _dead("planning_data"):
        return {}
    import requests
    params = [("latitude", lat), ("longitude", lng), ("limit", 100)]
    for d in _CONSTRAINT_QUERY:
        params.append(("dataset", d))
    try:
        r = requests.get("https://www.planning.data.gov.uk/entity.json", params=params,
                         headers={"User-Agent": _UA, "Accept": "application/json"}, timeout=25)
        r.raise_for_status()
        data = r.json()
        ents = data.get("entities") or data.get("results") or []
        found = sorted({e.get("dataset") for e in ents if e.get("dataset") in _CONSTRAINT_QUERY})
        grade = ""
        for e in ents:
            if e.get("dataset") == "listed-building":
                grade = e.get("listed_building_grade") or e.get("listed-building-grade") or ""
                break
    except Exception as ex:
        print(f"   constraints fetch failed ({lat},{lng}): {ex}")
        if _throttled(ex):
            _kill("planning_data", "429")
        return {}
    res = {"list": [_CONSTRAINT_LABEL[d] for d in found], "datasets": found, "grade": grade}
    _CONSTRAINT_CACHE[key] = res
    _cache_put(conn, ck, res)
    return res


PLANIT_GAP_S = float(os.environ.get("PLANIT_GAP_S") or 3)   # one free volunteer-run service: ask slowly
_PLANIT_NEXT = [0.0, 0]                                       # earliest next call, and whether we've already waited


def fetch_planning_history(lat, lng, krad=0.5, conn=None):
    """Local planning approval rate via PlanIt (free, keyless). Returns approvals vs
    refusals within krad km, last ~12 years - real precedent for 'will they permit'.
    Persisted in SQLite: PlanIt rate-limits (429), so re-querying the same point every
    nightly run is exactly what gets us throttled. Cache once, reuse thereafter."""
    if lat is None or lng is None:
        return {}
    key = (round(lat, 4), round(lng, 4))
    if key in _PLANIT_CACHE:
        return _PLANIT_CACHE[key]
    ck = f"PLANIT|{key[0]}|{key[1]}|{krad}"
    cached = _cache_get(conn, ck)
    if cached is not None:
        _PLANIT_CACHE[key] = cached
        return cached
    if _dead("planit"):
        return {}
    import requests
    from datetime import date
    start = f"{date.today().year - 12}-01-01"
    params = {"lat": lat, "lng": lng, "krad": krad, "pg_sz": 100,
              "start_date": start, "end_date": str(date.today())}
    try:
        for go in (1, 2):
            time.sleep(max(0.0, _PLANIT_NEXT[0] - time.monotonic()))
            r = requests.get("https://www.planit.org.uk/api/applics/json", params=params,
                             headers={"User-Agent": _UA, "Accept": "application/json"}, timeout=25)
            _PLANIT_NEXT[0] = time.monotonic() + PLANIT_GAP_S
            if r.status_code != 429 or go == 2 or _PLANIT_NEXT[1]:
                break
            _PLANIT_NEXT[1] = 1                            # asked to slow down: wait once a night, then carry on slower
            wait = r.headers.get("Retry-After") or ""
            _PLANIT_NEXT[0] = time.monotonic() + min(120, int(wait) if wait.isdigit() else 60)
        r.raise_for_status()
        recs = r.json().get("records", [])
    except Exception as ex:
        print(f"   planning history fetch failed ({lat},{lng}): {ex}")
        if _throttled(ex):
            _kill("planit", "429")
        return {}
    approved = refused = 0
    classq_seen = classq_approved = 0
    for a in recs:
        st = (a.get("app_state") or "").lower()
        if st in ("permitted", "conditions"):
            approved += 1
        elif st in ("rejected", "refused"):
            refused += 1
        # Class-Q / agricultural-conversion precedent, from the text we already have.
        blob = " ".join(str(a.get(k) or "") for k in
                        ("description", "app_type", "app_size", "other_fields")).lower()
        is_cq = ("class q" in blob or "prior approval" in blob
                 or ("agricultural" in blob and any(w in blob for w in
                     ("dwelling", "residential", "conversion", "dwellinghouse")))
                 or ("barn" in blob and ("conversion" in blob or "dwelling" in blob)))
        if is_cq:
            classq_seen += 1
            if st in ("permitted", "conditions"):
                classq_approved += 1
    decided = approved + refused
    rate = (approved / decided) if decided else None
    res = {"n": len(recs), "approved": approved, "refused": refused,
           "decided": decided, "rate": rate,
           "classq_seen": classq_seen, "classq_approved": classq_approved}
    _PLANIT_CACHE[key] = res
    _cache_put(conn, ck, res)
    return res


def permission_estimate(datasets, planning):
    """Combine local approval rate with the constraint stack into a 0-1 development-
    permission likelihood. Heuristic, not a guarantee - precedent + rules."""
    rate = (planning or {}).get("rate")
    decided = (planning or {}).get("decided", 0)
    base = rate if (rate is not None and decided >= 5) else 0.75
    drag = 0.0
    for d in (datasets or []):
        drag += {"green-belt": 0.30, "area-of-outstanding-natural-beauty": 0.15,
                 "listed-building": 0.25, "article-4-direction-area": 0.10,
                 "conservation-area": 0.08, "flood-risk-zone": 0.05}.get(d, 0)
    est = max(0.05, min(1.0, base - drag))
    label = "development-friendly" if est >= 0.70 else ("mixed" if est >= 0.50 else "restricted")
    return {"estimate": round(est, 2), "label": label}


# ---- Planning potential ("moat"): surface genuine development / conversion upside ----
# Zero API cost: reads the listing text we already hold + the PlanIt precedent already
# fetched. Tiered by trust -- a CONSENTED permission (granted / prior approval / Class Q)
# is real, bankable upside; marketing "potential" is a softer, edge-only nudge.
_CONSENTED_RE = re.compile(
    r"\b(?:planning\s+(?:permission|consent)\s+(?:has\s+been\s+|is\s+|now\s+)?granted"
    r"|(?:outline|full|detailed)\s+planning\s+(?:permission|consent)"
    r"|planning\s+granted"
    r"|prior\s+approval\s+(?:granted|approved|obtained|in\s+place|secured)"
    r"|class\s*q\b"
    r"|permitted\s+development\s+(?:rights|granted|approved)"
    r"|lawful\s+development\s+certificate"
    r"|approved\s+for\s+conversion)\b",
    re.IGNORECASE,
)
_OPPORTUNITY_RE = re.compile(
    r"\b(?:development\s+(?:opportunity|potential)"
    r"|potential\s+to\s+(?:extend|convert|develop|improve|enlarge)"
    r"|scope\s+(?:to|for)\s+(?:extend|extension|develop|improve)"
    r"|subject\s+to\s+(?:the\s+necessary\s+|obtaining\s+)?planning"
    r"|s\.?t\.?p\.?p\b"
    r"|building\s+plot"
    r"|self[\s-]?build\s+(?:plot|opportunity)"
    r"|ripe\s+for)\b",
    re.IGNORECASE,
)
_AGRI_RE = re.compile(
    r"\b(?:barns?|agricultural\s+(?:building|land|barn)|former\s+(?:farm|dairy|agricultural)"
    r"|stables?|equestrian|paddocks?|smallholding|outbuildings?)\b",
    re.IGNORECASE,
)


def planning_signals(p, planning=None):
    """Detect development/conversion upside from the listing text (+ any Class-Q
    precedent already parsed from PlanIt). Returns a dict:
      boost -> added to the Potential axis (CONSENTED permission only; capped)
      edge  -> added to the Edge axis (softer, marketed 'potential')
      tags/reasons -> human-readable, for the UI and the score breakdown."""
    text = (" ".join(str(p.get(k) or "") for k in ("address", "description_raw"))
            + " " + " ".join(p.get("reasons") or [])).lower()
    consented = bool(_CONSENTED_RE.search(text))
    # the whole page beats the opening lines, which some agents fill with a slogan
    opportunity = "could extend" in (p.get("plus") or []) or bool(_OPPORTUNITY_RE.search(text))
    # A town-centre cottage near an approved barn is no barn: only count it where homes are thin on the ground.
    agri = bool(_AGRI_RE.search(text)) and (p.get("setting") is None or p["setting"] <= RURAL_SETTING or p.get("property_type") in ("barn", "farm"))
    # Class-Q precedent nearby: barn/agri conversions actually approved in this locality,
    # read from the PlanIt records we already hold (no extra request).
    classq = bool((planning or p.get("planning") or {}).get("classq_approved"))
    boost, edge, tags, reasons = 0.0, 0.0, [], []
    if consented:
        boost += 0.15
        tags.append("Planning consented")
        reasons.append("Planning consent noted in listing")
    if agri and (consented or classq):
        # a barn / agricultural building WITH consent or local Class-Q precedent nearby
        # is the classic permitted-development conversion play
        boost += 0.06
        tags.append("Class Q / barn conversion")
        reasons.append("Barn/agri conversion potential"
                       + (" (approvals nearby)" if classq and not consented else ""))
    if opportunity and not consented:
        edge += 0.05
        tags.append("Development angle")
        reasons.append("Marketed development potential")
    return {"consented": consented, "opportunity": opportunity, "agri": agri,
            "classq": classq, "boost": min(0.20, boost), "edge": edge,
            "tags": tags, "reasons": reasons}


def _band01(x, lo, hi):
    if x is None or hi == lo:
        return 0.5
    return max(0.0, min(1.0, (x - lo) / (hi - lo)))


_HOUSE_NO_RE = re.compile(r"(?:^|,\s*)\d+[a-z]?\s+[a-z]", re.I)
_FOR_SALE_RE = re.compile(r"^.*?\bfor sale in\s+", re.I)


def plot_is_confirmed(p):
    """True only when the plot was measured at THIS house: an exact coordinate AND a house
    number in the address. Agents often give just a street, where an EPC match (and so the
    coordinate) can belong to a neighbour."""
    if "plot_source" in p:
        return bool(p["plot_source"])
    addr = _FOR_SALE_RE.sub("", p.get("address") or "")
    return bool(p.get("precise_location")) and bool(_HOUSE_NO_RE.search(addr))


SHARED_PLOT = 3                          # this many addresses on one plot: a block, a close or a scheme
SMALLEST_PLOT_M2 = 120                   # a detached home can't stand on less, so it's a sliver of garden or verge


def not_its_plot(p, parcel):
    """Why the plot on the map can't be this home's own, or ''."""
    if parcel["a"] < SMALLEST_PLOT_M2:
        return "too small for a house"
    b, pts = parcel["b"], _address_grid()
    n = sum(b[0] <= la <= b[1] and b[2] <= lo <= b[3] and _pip(la, lo, parcel["r"])
            for i in range(math.floor(b[0] / 0.001), math.floor(b[1] / 0.001) + 1)
            for j in range(math.floor(b[2] / 0.001), math.floor(b[3] / 0.001) + 1) for la, lo in pts.get((i, j), ()))
    return f"shared by {n} addresses" if n >= SHARED_PLOT else ""


def own_plot(p, parcel):
    """(plot in m2, where it came from, the parcel if it is this home's).
      "agent"   the listing states the size
      "pin"     the plot under a map pin that sits on the house
      "address" the plot at the home's own numbered address
      None      a plot found near by: could be next door's"""
    p.pop("plot_source", None)
    area = parcel["a"] if parcel else None
    said = p.get("plot_stated")
    if said:
        # a home can span two titles, or be split from one: then the parcel isn't the plot
        same = bool(area) and 0.85 <= area / said <= 1.18
        return said, "agent", (parcel if same else None)
    if not area:
        return None, None, parcel
    if plot_is_confirmed(p):
        return area, "address", parcel
    return area, ("pin" if p.get("pin_on_house") else None), parcel


_NEEDS_WORK_RE = re.compile(r"(?:in need of|requir\w+|scope for|ready for)\s+(?:\w+\s+){0,3}?(?:moderni[sz]|updat|refurbish|renovat|improve|restor)"
                            r"|opportunity to (?:moderni[sz]e|update|refurbish|renovate|improve|restore)\b"
                            r"|renovation project|\bunmoderni[sz]ed\b|\bdated\b|blank canvas|put (?:your|their) own stamp|\bproject\b", re.I)
_DONE_UP_RE = re.compile(r"(?:recently|newly|fully|completely|extensively|beautifully|stylishly|tastefully)\s+(?:and \w+ )?(?:refurbished|renovated|modernised|remodelled|updated|extended|rebuilt)"
                         r"|immaculate|turn[- ]?key|show ?home|new(?:ly)?[- ]buil[td]|brand new|high specification|finished to (?:a|an) \w+ (?:standard|specification)", re.I)


def school_fit(p):
    """How well a home sits for Weydon School, 0 to 1, with the straight-line distance."""
    lat, lng = p.get("lat"), p.get("lng")
    if lat is None or p.get("approx_location"):
        p["school_km"], p["in_reach"] = None, None
        return 0.45, "distance to Weydon not known"
    km = round(_haversine_mi(WEYDON, (lat, lng)) * 1.609344, 1)
    p["school_km"], p["in_reach"] = km, km <= WEYDON_REACH_KM
    if km <= WEYDON_REACH_KM:
        return 1.0 - 0.35 * km / WEYDON_REACH_KM, f"{km} km from Weydon, inside last year\u2019s reach for partner primaries"
    return max(0.0, 0.45 - 0.45 * (km - WEYDON_REACH_KM) / 3.0), f"{km} km from Weydon, beyond last year\u2019s reach for partner primaries ({WEYDON_REACH_KM} km)"


_PHOTO_READ = None


def photo_look(p):
    """What read_photos.py made of the home's photos: {"look": dated|mixed|modern, "rooms": [...]} or {}."""
    global _PHOTO_READ
    if _PHOTO_READ is None:
        try:
            _PHOTO_READ = json.loads((OUT_PATH.parent / "photo_read.json").read_text()).get("homes") or {}
        except (OSError, ValueError):
            _PHOTO_READ = {}
    d = _PHOTO_READ.get(p.get("id")) or {}
    return {"look": d["look"], "rooms": d.get("rooms") or [], "n": d.get("n")} if d.get("look") else {}


def project_signal(p):
    """Is this a doer-upper? 0 to 1 from what the agent says, its photos, its age and energy rating."""
    desc = p.get("description_raw") or ""
    watch, plus = p.get("watch") or [], p.get("plus") or []
    built, band = p.get("built") or 0, str(p.get("epc_rating") or "").upper()[:1]
    s, bits = 0.35, []
    if "needs work" in watch or _NEEDS_WORK_RE.search(desc):
        s = 0.85; bits.append("needs work, says the agent")
    elif _DONE_UP_RE.search(desc) or built >= 2010:
        s = 0.08; bits.append(f"built {built}" if built >= 2010 else "already done up, says the agent")
    elif "probate" in (p.get("flags") or []):
        s = 0.6; bits.append("probate, so often unmodernised")
    # Photos show decor, so they speak loudest where the agent is silent and only nudge otherwise.
    seen = photo_look(p)
    p["photo_look"] = seen or None
    look = seen.get("look")
    if look and not bits:
        s = {"dated": 0.65, "mixed": 0.42, "modern": 0.15}[look]
        bits.append({"dated": "photos look dated", "mixed": "photos show some dating", "modern": "photos look modern"}[look])
    elif look == "dated":
        s += 0.10; bits.append("photos look dated")
    elif look == "modern" and s > 0.5:
        s -= 0.20; bits.append("but photos look modern")
    if band in "EFG" and band:
        s += 0.15; bits.append(f"energy rating {band}")
    elif band in "AB" and band:
        s -= 0.15; bits.append(f"energy rating {band}")
    if "could extend" in plus:
        s += 0.05
    p["doer_upper"] = s >= 0.6
    return max(0.0, min(1.0, s)), ", ".join(bits) or "no sign either way"


def score_property(p):
    """Differentiated composite score across five axes. Feasibility is a
    placeholder (1.0) until the constraint layer (Green Belt / AONB) is added."""
    home = HOME_PLOT_M2 or 380
    plot = p.get("plot_m2")
    approx = "approx-location" in (p.get("flags") or [])   # plot not parcel-precise
    if plot:
        ratio = plot / home
        # Diminishing returns so no single axis runs away with the score: a plot
        # meaningfully bigger than yours is great, but a 5x plot is not 5x better than a
        # 2x plot for a forever home. Saturating curve (~0.47 at 1x, ~0.59 at 2x, tops
        # ~0.90 from plot alone) - reaching the top still needs the dev-room bonus and
        # the other axes. Replaces the old linear ramp that maxed Potential by ~3.4x.
        eff, clipped = ratio, False
        if approx and ratio > 4.0:
            # An UNVERIFIED "huge" plot is the classic centroid-in-the-enclosing-parcel
            # error (a neighbour's/estate's parcel). Cap the reward at ~4x so a number we
            # cannot trust can't dominate; a UPRN-precise plot keeps its full ratio.
            eff, clipped = 4.0, True
        potential = 0.28 + 0.62 * eff / (eff + 2.0)
        pot_note = f"{plot:,} m\u00b2 plot ({ratio:.1f}\u00d7 your home)"
        if clipped:
            pot_note += " \u00b7 approx, capped"
    else:
        ratio, potential, pot_note = 0, 0.35, "plot unknown"
    confirmed = bool(plot) and plot_is_confirmed(p)
    p["plot_confirmed"] = confirmed
    fb = p.get("footprints") or {}
    cov = fb.get("coverage_pct")
    if plot and cov is not None and cov <= 12:
        potential = min(1.0, potential + 0.08)
        pot_note += f" · {cov}% built (room to develop)"
    if plot and not confirmed:
        # Pull the plot-based part most of the way back to the "plot unknown" baseline, and
        # don't let a guess decide the typology or claim an outbuilding.
        potential = 0.35 + (potential - 0.35) * UNCONFIRMED_PLOT_WEIGHT
        pot_note += " · not confirmed, counts for less"
        ratio, fb = 0, {}
    price = p.get("price") or p.get("est_mid")
    # Value = the asking price against similar homes that have sold. No asking price or no
    # like-for-like comparison means a neutral score, never a reward.
    v = judge_price(p)
    if v:
        gap = max(-0.35, min(0.35, v["pct"] / 100))
        if v["verdict"] == "check":
            gap = 0.10            # too good to be true: don't let it jump the queue
        value = 0.5 + gap * (1.2 if p["est_matched_on"] == "floor area" else 1.0)
        val_note = (f"asking \u00a3{round(price/1000)}k, similar homes about "
                    f"\u00a3{round(p['est_mid']/1000)}k")
        if v["verdict"] == "check":
            val_note += " \u00b7 unusually cheap, so check why"
    else:
        value = 0.4
        val_note = "no asking price to judge" if p.get("is_probate") else "no fair comparison yet"
    # Planning potential: bankable consent lifts the Potential axis; softer marketed
    # "potential" is handled below as an Edge nudge. Zero API cost (text + cached PlanIt).
    psig = planning_signals(p)
    p["planning_potential"] = {"tags": psig["tags"], "consented": psig["consented"],
                               "classq": psig["classq"], "agri": psig["agri"]}
    if psig["boost"]:
        potential = min(1.0, potential + psig["boost"])
        pot_note += " · " + psig["tags"][0].lower()
    fit, fit_note = school_fit(p)
    p["fit"] = round(fit, 3)
    project, proj_note = project_signal(p)
    edge, ebits = 0.0, []
    fl = p.get("flags") or []
    if "probate" in fl:
        edge += 0.10; ebits.append("probate")
    if "auction" in fl:
        edge += 0.08; ebits.append("auction")
    dom = ((p.get("enrichment", {}).get("market", {}) or {}).get("dom")
           or p.get("days_on_market") or 0)
    if dom and dom >= 120:
        edge += 0.06; ebits.append(f"{dom}d on market")
    txt = (p.get("address", "") + " " + " ".join(p.get("reasons", []))).lower()
    if "reduc" in txt:
        edge += 0.06; ebits.append("reduced")
    if any(k in txt for k in ("cash only", "cash buyers", "unmortgageable")):
        edge += 0.05; ebits.append("cash-only")
    if psig["edge"]:
        edge += psig["edge"]; ebits.append("dev angle")
    edge = min(0.20, edge)
    lsec = fb.get("largest_secondary_m2") or 0
    if lsec >= 60:
        ebits.append(f"outbuilding ~{lsec} m\u00b2")
    edge_note = ", ".join(ebits) if ebits else "open market"
    feas = p.get("feasibility", 1.0)
    # Each axis's DISPLAYED contribution equals its ACTUAL contribution to the score,
    # so the breakdown reconciles with the headline (the old bars summed to 140 and
    # never matched). The composite is numerically unchanged - only reporting is honest:
    # 0.45*85*pot + 0.30*85*val + 0.25*85*fit == old core*85.
    pot_pts = 34 * potential          # the plot and room to extend
    proj_pts = 16 * project           # a doer-upper
    val_pts = 22 * value
    fit_pts = 18 * fit                # Weydon School
    edge_pts = edge * 75              # up to 15 (edge already capped at 0.20)
    raw = pot_pts + proj_pts + val_pts + fit_pts + edge_pts
    # No way in for a car is a real cost (builders, deliveries, resale), so it lowers the score.
    no_cars = "no vehicle access" in (p.get("watch") or [])
    # How far the score could move if the things Scout is guessing turned out well or badly.
    lo = hi = raw
    guess = []
    if not confirmed:
        lo += 34 * (0.28 - min(potential, 0.35)); hi += 34 * (0.62 - min(potential, 0.62)); guess.append("plot")
    if not v:
        lo += 22 * (0.30 - value); hi += 22 * (0.65 - value); guess.append("price")
    if p.get("school_km") is None:
        lo += 18 * (0.20 - fit); hi += 18 * (0.90 - fit); guess.append("Weydon distance")
    p["guesses"] = guess
    wet_cut, wet_why = ground_factor(p)
    limits = [(f, why) for word, f, why in (("leasehold", LEASEHOLD_FACTOR, "Leasehold"), ("may be over 55s only", MAYBE_AGED_FACTOR, "It may be for over 55s only"))
              if word in (p.get("watch") or [])]
    p["score_factor"] = round((NO_CARS_FACTOR if no_cars else 1.0) * wet_cut * math.prod(f for f, _ in limits), 3)
    p["score_range"] = [int(round(max(0, min(100, x * feas)) * p["score_factor"])) for x in (lo, hi)] if guess else None
    p["score"] = int(round(min(100, raw * feas) * p["score_factor"]))
    perm = p.get("permission")
    setting = p.get("setting")
    rural = setting is not None and setting <= 12
    outb = fb.get("outbuilding")
    # typology: a stated planning consent leads everything (it's the rarest, hardest
    # signal to fake); then development/setting/conversion plays when they stack up.
    if psig["consented"] and psig["agri"]:
        typ = "Class Q play"
    elif psig["consented"]:
        typ = "Consented upside"
    elif psig["agri"] and psig["classq"]:
        typ = "Conversion play"
    elif outb == "large" and ratio >= 1.5 and (perm is None or perm >= 0.55):
        typ = "Conversion play"
    elif ratio >= 2.0 and perm is not None and perm >= 0.70:
        typ = "Development play"
    elif ratio >= 1.6 and rural and (perm is None or perm >= 0.55):
        typ = "Setting play"
    elif ratio >= 2.0:
        typ = "Plot play"
    elif v and v["verdict"] == "low":
        typ = "Good value"
    elif edge >= 0.10:
        typ = "Motivated seller"
    elif fit >= 0.7 and ratio >= 1.0:
        typ = "Forever-fit"
    else:
        typ = "Candidate"
    p["typology"] = typ
    p["tier"] = "High" if p["score"] >= 62 else ("Medium" if p["score"] >= 48 else "Low")
    sig = {
        "Potential": {"score": round(pot_pts), "max": 34, "note": pot_note},
        "Project": {"score": round(proj_pts), "max": 16, "note": proj_note},
        "Value": {"score": round(val_pts), "max": 22, "note": val_note},
        "Fit": {"score": round(fit_pts), "max": 18, "note": fit_note},
        "Edge": {"score": round(edge_pts), "max": 15, "note": edge_note},
    }
    if perm is not None:
        # feasibility is a MULTIPLIER on the whole score, not an additive axis - show it
        # as such (a restricted site scales the total down, it does not add points).
        ph = p.get("planning") or {}
        note = f"×{feas:.2f} · {p.get('permission_label','')}".strip(" ·")
        if ph.get("decided"):
            note += f" · {ph['approved']} approved / {ph['refused']} refused nearby"
        if ph.get("classq_approved"):
            note += f" · {ph['classq_approved']} Class-Q approved nearby"
        sig["Feasibility"] = {"score": round(feas * 100), "max": 100, "note": note}
    if no_cars:
        sig["Access"] = {"tag": "lowers the score", "note": f"No vehicle access, so the score is cut by {round((1 - NO_CARS_FACTOR) * 100)}%"}
    if limits:
        sig["Limits"] = {"tag": "lowers the score", "note": ". ".join(f"{why}, so the score is cut by {round((1 - f) * 100)}%" for f, why in limits)}
    if wet_why:
        sig["Ground"] = {"tag": "lowers the score", "note": f"{', '.join(wet_why).capitalize()}, so the score is cut by {round((1 - wet_cut) * 100)}%"}
    if psig["tags"]:
        sig["Planning"] = {"note": " · ".join(psig["tags"]),
                           "consented": psig["consented"]}
        # surface the strongest planning reason on the card (front of the list)
        existing = [r for r in (p.get("reasons") or []) if r not in psig["reasons"]]
        p["reasons"] = (psig["reasons"] + existing)[:3]
    p["signals"] = sig
    return p


_FULL_PC_RE = re.compile(r"^[A-Z]{1,2}\d[A-Z\d]?\s+\d[A-Z]{2}$", re.I)


def _outward_only(postcode):
    """True if we only have the outward code (e.g. 'GU10'), not a full postcode."""
    pc = (postcode or "").strip().upper()
    return bool(pc) and not _FULL_PC_RE.match(pc)


def _area_ok(lat, lng, postcode=None):
    """Inside the hand-drawn bowl -- OR an outward-only postcode whose district is the
    home patch (its centroid can miss the fine polygon even when the property is local)."""
    if lat is None:
        return False
    if _in_polygon(lat, lng, AREA_POLYGON):
        return True
    return _outward_only(postcode) and (postcode or "").strip().upper().split()[0] in IN_AREA_OUTWARD


def tree_key(p):
    """'GU9 8AA|12' when the listing gives a full postcode and a house number, else ''."""
    m, pc = _HOUSE_NO_RE.search(_FOR_SALE_RE.sub("", p.get("address") or "")), p.get("postcode") or ""
    return f"{pc}|{re.search(r'[0-9]+[a-z]?', m[0], re.I)[0]}".upper() if m and " " in pc else ""


def ground_checks(p, parcel):
    """Surface water and protected trees, only where Scout knows exactly which house it is."""
    p.pop("ground", None)
    if not (p.get("plot_source") in ("address", "pin") or p.get("pin_on_house") or plot_is_confirmed(p)):
        return
    ring = parcel["r"] if parcel else None
    wet, trees = ground.water(p.get("lat"), p.get("lng"), ring), ground.trees(p.get("lat"), p.get("lng"), tree_key(p), ring)
    if wet is not None or trees is not None:
        p["ground"] = {"water": wet, "trees": trees}


GROUND_CUTS = {3: 0.92, 2: 0.96}                 # surface water at the house: high, medium
WET_PLOT_PCT, WET_PLOT_CUT, TREES_CUT = 25, 0.97, 0.98


def ground_factor(p):
    """How much surface water and protected trees take off the score, and why."""
    g = p.get("ground") or {}
    wet, trees = g.get("water") or {}, g.get("trees") or {}
    f, why = GROUND_CUTS.get(wet.get("house"), 1.0), []
    if f < 1:
        why.append(("high" if wet["house"] == 3 else "medium") + " surface water risk at the house")
    elif (wet.get("plot") or 0) >= WET_PLOT_PCT:
        f = WET_PLOT_CUT
        why.append(f"{wet['plot']}% of the plot at risk of surface water")
    if trees.get("n") or trees.get("zone"):
        f *= TREES_CUT
        why.append("protected trees on record")
    return round(f, 3), why


def apply_gates(props, conn=None):
    """Stamp plot size; apply detached + plot-size hard gates (keep unverified plots)."""
    out = []
    dropped_type = dropped_plot = dropped_area = dropped_offthesis = dropped_sold = dropped_aged = 0
    # another agent's advert in the same postcode can say what this one leaves out
    aged = {p.get("postcode") for p in props if p.get("aged") and " " in (p.get("postcode") or "")}
    for p in props:
        if ((p.get("enrichment") or {}).get("market") or {}).get("status") in UNAVAILABLE:
            dropped_sold += 1
            continue
        if p.get("lat") is not None and not _area_ok(p["lat"], p["lng"], None if p.get("pinned") else p.get("postcode")):
            dropped_area += 1
            continue
        if on_north_side(p.get("lat"), p.get("lng")) and not p.get("approx_location"):
            dropped_area += 1
            continue
        _pcd_parts = (p.get("postcode") or "").split()
        _pcd = _pcd_parts[0].upper() if _pcd_parts else ""
        if _pcd in EXCLUDE_DISTRICTS:
            dropped_area += 1
            continue
        _txt = " ".join(str(p.get(k) or "") for k in ("address", "owner_note", "notice_sample")) \
            + " " + str((p.get("estate_contact") or {}).get("name") or "")
        if _is_carehome(_txt) or _is_excluded_locality(_txt) or _is_known_carehome(p.get("postcode")):
            dropped_area += 1
            continue
        if not p.get("price") and not p.get("price_poa") and not p.get("is_probate"):
            dropped_offthesis += 1                       # its page hasn't been read yet: wait for a price
            continue
        if p.get("aged"):
            dropped_aged += 1
            continue
        if p.get("postcode") in aged and (p.get("beds") or 9) <= 2 and "may be over 55s only" not in (p.get("watch") or []):
            p["watch"] = (p.get("watch") or []) + ["may be over 55s only"]
        if DETACHED_ONLY and (_excluded_type(p.get("property_type")) or _addr_is_flat(p.get("address"))):
            dropped_type += 1
            continue
        # Uniform price + bedroom limits across BOTH sources. Homedata already filters
        # these in its query; the agent-website scraper does NOT, so enforce here so a
        # £1.2m mansion or a 1-bed from an agent site can't slip past.
        _pr = p.get("price") or 0
        _bd = p.get("beds") or 0
        if (_pr and _pr > SEARCH["max_price"]) or (_bd and _bd < SEARCH["min_beds"]):
            dropped_offthesis += 1
            continue
        lat, lng = p.get("lat"), p.get("lng")
        # An approximate (outward-code) location sits at the district centroid, so a parcel
        # lookup there is meaningless -- skip it and let the plot show as unverified.
        parcel = None if p.get("approx_location") or p.get("street_located") else parcel_for(lat, lng)
        if parcel and not p.get("plot_stated") and not_its_plot(p, parcel):
            parcel = None
        area = parcel["a"] if parcel else None
        # Sanity: a postcode-centroid coordinate often lands inside a big ENCLOSING parcel
        # (a whole estate/field) rather than the property's own plot. Publishing that as
        # "the plot" produced nonsense like a 4,323 m2 plot with a 3,479 m2 house on a semi.
        # Reject implausible matches outright rather than surface bad data.
        if area is not None and area > MAX_PLAUSIBLE_PLOT_M2:
            parcel, area = None, None
            fl = p.setdefault("flags", [])
            if "plot-unverified" not in fl:
                fl.append("plot-unverified")
        p.pop("plot_measured", None)
        if area and p.get("plot_stated") and p.get("pin_on_house"):
            p["plot_measured"] = area             # both known: a chance to check the method
        area, source, parcel = own_plot(p, parcel)
        p["plot_m2"], p["plot_source"] = area, source
        # Only a confirmed plot can rule a home out: a small plot at the postcode may be next door's.
        if area is not None and area < MIN_PLOT_M2 and source in ("agent", "address"):
            dropped_plot += 1
            continue
        if area is None:
            fl = p.setdefault("flags", [])
            if "plot-unverified" not in fl:
                fl.append("plot-unverified")
        fb = analyze_buildings(parcel)
        # A "main building" bigger than a large house, or near-total plot coverage, means the
        # footprint polygon is a merged terrace/estate block - not this dwelling. Discard.
        if fb and (fb.get("main_m2", 0) > MAX_PLAUSIBLE_MAIN_M2
                   or (fb.get("coverage_pct") or 0) > MAX_PLAUSIBLE_COVERAGE):
            fb = {}
        if fb:
            p["footprints"] = fb
            if fb.get("main_m2") and not p.get("floor_area_m2"):
                # footprint -> internal floor area: x storeys x ~0.9 (walls/circulation).
                # Bungalows/single-storey are one floor, not two - halving the error there.
                _t = (p.get("property_type") or "").lower()
                _storeys = 1 if any(k in _t for k in ("bungalow", "single storey", "single-storey")) else 2
                p["floor_area_est_m2"] = round(fb["main_m2"] * _storeys * 0.9)
        con = {} if p.get("approx_location") else fetch_constraints(lat, lng, conn)   # not at the middle of a district
        if con:
            p["constraints"] = con["list"]
            if con.get("grade"):
                p["listed_grade"] = con["grade"]
            ph = fetch_planning_history(lat, lng, conn=conn)   # keyword: conn is NOT krad
            if ph:
                p["planning"] = ph
            perm = permission_estimate(con.get("datasets"), ph)
            p["permission"] = perm["estimate"]
            p["permission_label"] = perm["label"]
            p["feasibility"] = max(0.4, perm["estimate"])
        ground_checks(p, parcel if source else None)
        # A plot/footprint matched from a POSTCODE-CENTROID coordinate is only indicative
        # (it can be the enclosing parcel). Flag it - UNLESS we snapped the property onto
        # its precise UPRN coordinate, in which case the match is this dwelling's own.
        if (p.get("plot_m2") or p.get("footprints")) and not p.get("precise_location") and not source:
            fl = p.setdefault("flags", [])
            if "approx-location" not in fl:
                fl.append("approx-location")   # postcode centroid - plot/footprint indicative
        p["setting"] = _local_density(lat, lng)
        score_property(p)
        out.append(p)
    if dropped_aged:
        print(f"- gates: {dropped_aged} for over 55s only")
    if dropped_type or dropped_plot or dropped_area or dropped_offthesis or dropped_sold:
        print(f"- gates: {dropped_sold} already sold, dropped {dropped_area} out-of-area, {dropped_type} non-detached, "
              f"{dropped_offthesis} over £{SEARCH['max_price']//1000}k / under {SEARCH['min_beds']} bed, "
              f"{dropped_plot} under {MIN_PLOT_M2} m2 plot")
    return out


# --- Personal data must not reach a committed artifact. The site runs on free
# GitHub Pages, so BOTH docs/properties.json (served publicly) and the
# workflow-committed data/scout.db live in a public repo. The Gazette deceased-
# estates notices are public statutory records, but aggregating names + executor
# contacts + notice text into a crawlable file is a standing re-publication we
# don't want. So strip person-level data at every serialization boundary and keep
# only the notice URL - the user opens the (already-public) notice on demand. ---
_PII_KEYS = ("estate_contact", "notice_sample", "uprn")


def _public_safe(p):
    """Return a copy of a property with personal data removed, for anything that
    gets committed (public Pages JSON + the repo's scout.db). Runtime gates that
    read owner_note / estate_contact still see the full in-memory dict; only the
    serialized copy is sanitised."""
    q = dict(p)
    for k in _PII_KEYS:
        q.pop(k, None)
    if q.get("owner_note"):
        q["owner_note"] = "Probate lead — see notice"   # drop the deceased's name
    addr = q.get("address") or ""
    if addr.startswith("Estate of "):                        # name-only address fallback
        q["address"] = (f"Probate lead — {q.get('postcode', '')}").strip(" —")
    src = q.get("source")
    if isinstance(src, dict) and src.get("uprn"):
        src = dict(src); src["uprn"] = ""; q["source"] = src
    return q


def plot_check(props):
    """How often the plot measured under a good map pin agrees with the size the agent states.
    Printed every run and shown in the app, so a slip in accuracy is noticed."""
    both = [(p["plot_stated"], p["plot_measured"], p.get("address", "")) for p in props if p.get("plot_measured")]
    off = [b for b in both if not 0.85 <= b[1] / b[0] <= 1.18]
    src = {}
    for p in props:
        k = (p.get("plot_source") or "not confirmed") if p.get("plot_m2") else "unknown"
        src[k] = src.get(k, 0) + 1
    print(f"- plot check: measured agrees with stated for {len(both) - len(off)} of {len(both)}; sizes from {src}")
    for said, got, where in off:
        print(f"    differs: {where}: agent says {said} m2, measured {got} m2")
    return {"checked": len(both), "agree": len(both) - len(off), "sources": src}


CHANGE_DAYS = 21


def relisted(o, p):
    """Is p the home o advertised again under a new link? Same agent, street, postcode and beds,
    with the map pin in the same spot. Without both pins there's no telling it from a neighbour."""
    word = lambda x: re.sub(r"[^a-z]", "", (x.get("address") or "").split(",")[0].lower())
    a, b = o.get("source") or {}, p.get("source") or {}
    return bool(a.get("name") and a.get("name") == b.get("name") and word(o) and word(o) == word(p)
                and o.get("postcode") == p.get("postcode") and o.get("beds") == p.get("beds")
                and o.get("pinned") and p.get("pinned")
                and _metres((o["lat"], o["lng"]), (p["lat"], p["lng"])) < 3)


def note_changes(old, shown, before_gates, today):
    """What changed since the last publish, added to a rolling log: new, back, reduced, raised,
    under offer, and gone (with the reason where the agent's own status gives one)."""
    log = [c for c in (old.get("changes") or []) if c.get("d", "") >= (date.fromisoformat(today) - timedelta(days=CHANGE_DAYS)).isoformat()]
    was = {p["id"]: p for p in old.get("properties") or []}
    if not was:
        return log                          # first ever publish: everything would be "new"
    status = lambda p: ((p.get("enrichment") or {}).get("market") or {}).get("status")
    # A home on the list today hasn't gone, whatever an earlier night thought.
    here = {p["id"] for p in shown}
    returned = {c["id"] for c in log if c["t"] == "gone" and c["id"] in here and c.get("x") == "no longer listed"}
    log = [c for c in log if not (c["t"] == "gone" and c["id"] in returned)]
    add = lambda kind, p, text="": log.append({"d": today, "t": kind, "id": p["id"], "a": _public_safe(p)["address"], "x": text})
    money = lambda n: f"\u00a3{n:,}"
    now, everything = {p["id"] for p in shown}, {p["id"]: p for p in before_gates}
    # The same home advertised afresh under a new link: one price change, not one gone and one new.
    left, again = [o for pid, o in was.items() if pid not in everything], {}
    for p in shown:
        o = None if p["id"] in was else next((o for o in left if relisted(o, p)), None)
        if o:
            again[p["id"]] = o
            left.remove(o)
    replaced = {o["id"] for o in again.values()}
    for p in shown:
        o = was.get(p["id"]) or again.get(p["id"])
        if o is None and p["id"] in returned:
            continue
        if o is None:
            seen = p.get("first_seen")
            if p.get("was_status") in ("Sold STC", "Sale Agreed", "Under Offer") and status(p) == "For Sale":
                add("back", p, "the sale fell through")
            else:
                old_hand = seen and (date.fromisoformat(today) - date.fromisoformat(seen)).days >= 7
                add("new", p, f"new to your list; Scout first saw it on {date.fromisoformat(seen).strftime('%-d %b')}" if old_hand else "")
            continue
        a, b = o.get("price") or 0, p.get("price") or 0
        if a and b and a != b and not p.get("is_probate"):
            add("reduced" if b < a else "raised", p, f"{money(b)}, was {money(a)}")
        if status(p) != status(o) and status(p) == "Under Offer":
            add("offer", p)
        elif status(o) == "Under Offer" and status(p) == "For Sale":
            add("back", p, "the sale fell through")
    for pid, o in was.items():
        if pid not in now and pid not in replaced:
            why = status(everything[pid]) if pid in everything else None
            add("gone", o, why if why in UNAVAILABLE else "no longer listed" if pid not in everything else "no longer fits")
    return log


def _publish(props, conn=None):
    before = list(props)
    props = apply_gates(props, conn)
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        old = json.loads(OUT_PATH.read_text())
    except (OSError, ValueError):
        old = {}
    changes = note_changes(old, props, before, date.today().isoformat())
    OUT_PATH.write_text(json.dumps(
        {"generated_at": datetime.now(timezone.utc).isoformat(),
         "count": len(props), "home_floor_m2": HOME_FLOOR_AREA_M2,
         "home_footprint_m2": HOME_FOOTPRINT_M2,
         "home_plot_m2": HOME_PLOT_M2, "min_plot_m2": MIN_PLOT_M2,
         "school": {"name": "Weydon School", "at": list(WEYDON), "reach_km": WEYDON_REACH_KM},
         "home_plot_outline": HOME_PLOT_OUTLINE, "plot_check": plot_check(props), "changes": changes,
         "properties": [_public_safe(p) for p in props]}, indent=2))


def upsert(conn, p):
    today = date.today().isoformat()
    row = conn.execute("SELECT first_seen, price, payload FROM properties WHERE id=?", (p["id"],)).fetchone()
    if row:
        p["first_seen"] = row["first_seen"]
        try:                                 # what the agent called it last time: spots a sale falling through
            p["was_status"] = ((json.loads(row["payload"]).get("enrichment") or {}).get("market") or {}).get("status")
        except (ValueError, TypeError):
            pass
        if row["price"] != p["price"]:
            conn.execute("INSERT INTO price_history VALUES (?,?,?)", (p["id"], today, p["price"]))
    else:
        p["first_seen"] = today
        conn.execute("INSERT INTO price_history VALUES (?,?,?)", (p["id"], today, p["price"]))
    p["last_seen"] = today
    ph = conn.execute("SELECT date, price FROM price_history WHERE id=? ORDER BY date", (p["id"],)).fetchall()
    p["price_history"] = [dict(r) for r in ph]
    conn.execute("INSERT INTO properties VALUES (?,?,?,?,?) "
                 "ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen, "
                 "price=excluded.price, payload=excluded.payload",
                 (p["id"], p["first_seen"], p["last_seen"], p["price"],
                  json.dumps(_public_safe(p))))
    conn.commit()


def existing(conn, pid):
    row = conn.execute("SELECT payload, price FROM properties WHERE id=?", (pid,)).fetchone()
    return (json.loads(row["payload"]), row["price"]) if row else (None, None)


# ===========================================================================
# MAIN
# ===========================================================================
_WORD_NUM = {"ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4, "FIVE": 5,
             "SIX": 6, "SEVEN": 7, "EIGHT": 8}


def _strip_tags(t):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t)).strip()


def _first_price(t):
    m = re.search(r"\u00a3\s*([\d,]+)", t)
    return int(m.group(1).replace(",", "")) if m else None


def _infer_type_beds(t):
    u = t.upper()
    beds = 0
    m = re.search(r"\b(ONE|TWO|THREE|FOUR|FIVE|SIX|SEVEN|EIGHT)[- ]BEDROOM", u)
    if m:
        beds = _WORD_NUM[m.group(1)]
    dm = re.search(r"\b([1-9])\s*BED\b", u)
    if dm:
        beds = int(dm.group(1))
    for kw, typ in [("BUNGALOW", "bungalow"), ("COTTAGE", "cottage"),
                    ("SMALLHOLDING", "smallholding"), ("STABLES", "equestrian"),
                    ("FARM", "farm"), ("WOODLAND", "land"), ("LAND", "land"),
                    ("PLOT", "plot"), ("BARN", "barn"), ("DETACHED", "detached")]:
        if kw in u:
            return typ, beds
    if "HOUSE" in u:
        return "house", beds
    if "FLAT" in u or "MAISONETTE" in u or "APARTMENT" in u:
        return "flat", beds
    return "auction lot", beds


def _clean_title(t, lot):
    t = re.sub(r"^\s*LOT\s+\d+\s*", "", t, flags=re.I).strip()
    t = re.split(r"\s+(?:AVAILABLE AT|SOLD|POSTPONED|WITHDRAWN)", t, flags=re.I)[0].strip()
    return f"Lot {lot}: {t[:80]}"


def _auction_score(t):
    u = t.upper()
    s = 50
    if any(k in u for k in ("LAND", "PLOT", "PLANNING", "ACRE", "WOODLAND", "BARN")):
        s += 18
    if any(k in u for k in ("IMPROVEMENT", "REFURBISH", "UPDATING", "REPAIR",
                            "RENOVAT", "COMPLETION", "POTENTIAL", "MODERNIS")):
        s += 14
    if any(k in u for k in ("BUNGALOW", "COTTAGE", "DETACHED")):
        s += 6
    return min(s, 92)


def _auction_reasons(t, price):
    u = t.upper()
    r = [f"Auction \u2014 guide \u00a3{price:,}" if price else "Auction lot"]
    if "ACRE" in u or "WOODLAND" in u:
        r.append("Land / acreage")
    if "PLANNING" in u:
        r.append("Planning angle")
    if any(k in u for k in ("IMPROVEMENT", "REFURBISH", "UPDATING", "REPAIR",
                            "RENOVAT", "COMPLETION", "MODERNIS")):
        r.append("Needs work \u2014 value play")
    return r[:3]


def fetch_clive_emson():
    """Clive Emson current auction: available lots within range of home.
    Independent of Homedata - works even when that quota is spent."""
    if not AUCTION_ENABLED or _dead("clive_emson"):
        return []
    import requests
    headers = {"User-Agent": _UA, "Accept": "text/html,application/xhtml+xml",
               "Accept-Language": "en-GB,en;q=0.9"}
    try:
        r = requests.get(CLIVE_EMSON_URL, headers=headers, timeout=30)
        r.raise_for_status()
        html = r.text
    except Exception as e:
        print(f"   auction fetch failed: {e}")
        if _throttled(e):
            _kill("clive_emson", "429/403")
        return []

    coords = [(m.start(), float(m.group(1)), float(m.group(2)))
              for m in re.finditer(r"maps\?q=(-?\d+\.\d+),\s*(-?\.?\d+\.?\d*)", html)]

    lots = {}
    for m in re.finditer(r"/properties/(\d+)/(\d+)/['\"][^>]*>(.*?)</a>", html, re.S):
        auc, lot, inner = m.group(1), m.group(2), m.group(3)
        if lot in lots:
            continue
        text = _strip_tags(inner)
        if not text.upper().startswith("LOT"):
            continue
        prev = [c for c in coords if c[0] < m.start()]
        latlng = (prev[-1][1], prev[-1][2]) if prev else None
        lots[lot] = (auc, text, latlng)

    today = datetime.now(timezone.utc).date().isoformat()
    out = []
    for lot, (auc, text, latlng) in lots.items():
        if latlng is None or "AVAILABLE" not in text.upper():
            continue
        lat, lng = latlng
        if not (49.8 < lat < 53.0 and -6.5 < lng < 2.0):
            continue
        dist = _haversine_mi(HOME, (lat, lng))
        if dist > AUCTION_RADIUS_MI:
            continue
        price = _first_price(text)
        ptype, beds = _infer_type_beds(text)
        out.append({
            "id": f"ce_{auc}_{lot}", "address": _clean_title(text, lot),
            "postcode": "", "price": price or 0, "beds": beds,
            "property_type": ptype, "lat": lat, "lng": lng,
            "dist_mi": round(dist, 1), "score": _auction_score(text),
            "reasons": _auction_reasons(text, price), "flags": ["auction"],
            "is_auction": True, "low_comp": False, "comps": [],
            "source": {"name": "Clive Emson", "url":
                       f"https://www.cliveemson.co.uk/properties/{auc}/{lot}/", "uprn": ""},
            "source_label": "AUCTION",
            "enrichment": {"market": {}, "plot": {}, "equity": {}},
            "media": {"photo_count": 0, "has_floorplan": False,
                      "thumb_url": _aerial_thumb(lat, lng)},
            "first_seen": today, "last_seen": today, "days_on_market": 0,
        })
    out.sort(key=lambda x: -x["score"])
    return out


def fetch_auction_house(conn):
    """Auction House Sussex & Hampshire: available house/land/bungalow lots,
    geocoded by postcode (cached). Screens out flats/garages/commercial."""
    if not AUCTION_ENABLED or _dead("auction_house"):
        return []
    import requests
    headers = {"User-Agent": _UA, "Accept": "text/html,application/xhtml+xml",
               "Accept-Language": "en-GB,en;q=0.9"}
    try:
        r = requests.get(AUCTION_HOUSE_URL, headers=headers, timeout=30)
        r.raise_for_status()
        html = r.text
    except Exception as e:
        print(f"   auction-house fetch failed: {e}")
        if _throttled(e):
            _kill("auction_house", "429/403")
        return []

    pc_re = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b")
    raw = []
    for m in re.finditer(r"href=\"(https://[^\"]*?(?:auction/lot/\d+|lot/redirect/\d+))\"[^>]*>(.*?)</a>",
                         html, re.S):
        url, inner = m.group(1), _strip_tags(m.group(2))
        if "SOLD" in inner.upper():            # only currently available
            continue
        u = inner.upper()
        if any(t.upper() in u for t in AUCTION_SKIP_TYPES):  # screen out flats etc
            continue
        pm = pc_re.search(inner)
        if not pm:
            continue
        lid_m = re.search(r"(?:auction/lot/|lot/redirect/)(\d+)", url)
        lid = lid_m.group(1) if lid_m else pm.group(1).replace(" ", "")
        raw.append({"url": url, "text": inner, "postcode": pm.group(1).upper().strip(), "lid": lid})

    if not raw:
        return []

    cache = load_geocache(conn)
    need = sorted({x["postcode"] for x in raw if x["postcode"] not in cache})
    fresh = geocode(need) if need else {}
    save_geocache(conn, fresh)
    coords = {**cache, **fresh}

    today = datetime.now(timezone.utc).date().isoformat()
    out, seen = [], set()
    for x in raw:
        if x["lid"] in seen:
            continue
        ll = coords.get(x["postcode"])
        if not ll:
            continue
        lat, lng = ll
        dist = _haversine_mi(HOME, (lat, lng))
        if dist > AUCTION_RADIUS_MI:
            continue
        seen.add(x["lid"])
        price = _first_price(x["text"])
        ptype, beds = _infer_type_beds(x["text"])
        addr = re.split(r"\(plus fees\)", x["text"])[-1].strip(" -")
        addr = re.sub(r"^Lot\s*-?\s*", "", addr).strip()
        out.append({
            "id": f"ah_{x['lid']}", "address": addr or f"Auction lot {x['lid']}",
            "postcode": x["postcode"], "price": price or 0, "beds": beds,
            "property_type": ptype, "lat": lat, "lng": lng,
            "dist_mi": round(dist, 1), "score": _auction_score(x["text"]),
            "reasons": _auction_reasons(x["text"], price), "flags": ["auction"],
            "is_auction": True, "low_comp": False, "comps": [],
            "source": {"name": "Auction House", "url": x["url"], "uprn": ""},
            "source_label": "AUCTION",
            "enrichment": {"market": {}, "plot": {}, "equity": {}},
            "media": {"photo_count": 0, "has_floorplan": False,
                      "thumb_url": _aerial_thumb(lat, lng)},
            "first_seen": today, "last_seen": today, "days_on_market": 0,
        })
    return out


def fetch_auction_lots(conn):
    """All auction sources, combined."""
    lots = []
    ce = fetch_clive_emson()
    print(f"   Clive Emson: {len(ce)} lot(s) in range")
    lots += ce
    ah = fetch_auction_house(conn)
    print(f"   Auction House: {len(ah)} lot(s) in range")
    lots += ah
    return lots


def _probate_name(title, content):
    name = (title or "").strip()
    if not name:
        name = content[:60].strip()
    name = re.sub(r"\s*\(?deceased\)?\.?\s*$", "", name, flags=re.I).strip(" .,")
    return name or "Deceased estate"


def _probate_contact(content, deceased_pc):
    """Parse the estate's claims contact from a Gazette deceased-estates notice.
    Colon-tolerant (the search feed and the notice page label fields differently);
    falls back to prose firm-name detection."""
    content = re.sub(r"\s+", " ", content or "").strip()
    if not content:
        return {}
    STOP = (r"(?=\s*(?:Address|Town|County|Postcode|Legal|Notice|Reference|Executor|"
            r"Administrator|Personal Representative|Deceased|Date of|Claims|Previous|$))")
    ref = ""
    rm = re.search(r"Reference(?:\s+Number)?:?\s+([A-Za-z0-9/.\-]+)", content, re.I)
    if rm:
        ref = rm.group(1).strip(" .")
    name = ""
    # structured company executor/administrator (colon optional; several label forms)
    for lbl in (r"Executor/Administrator Company Name",
                r"Personal Representative Company Name",
                r"Name of Personal Representative",
                r"Company Name"):
        cm = re.search(lbl + r":?\s+(.+?)" + STOP, content, re.I)
        if cm and cm.group(1).strip(" -\u2013,"):
            name = cm.group(1).strip(" -\u2013,")
            break
    if not name:  # structured person executor (title/first/surname labels)
        parts = []
        for lbl in (r"Executor/Administrator Title", r"Executor/Administrator First name",
                    r"Executor/Administrator Surname", r"Personal Representative Title",
                    r"Personal Representative First name", r"Personal Representative Surname"):
            m = re.search(lbl + r":?\s+(.+?)" + STOP, content, re.I)
            if m and m.group(1).strip():
                parts.append(m.group(1).strip())
        name = " ".join(parts).strip()
    if not name:  # prose fallback: legal-suffix firm anywhere
        _SUF = (r"(?:Solicitors|Solicitor|LLP|& Co\.?|& Partners|Law Firm|Legal|"
                r"Trust Corporation|Limited|Ltd|Partners)")
        fm = re.search(r"((?:[A-Z][\w'.]*\s+(?:&\s+)?){1,4}" + _SUF + r")\b", content)
        if fm:
            name = fm.group(1).strip()
    if not name:
        return {}
    # executor postcode: first postcode appearing AFTER the firm/executor name
    contact_pc = ""
    pos = content.find(name)
    tail = content[pos + len(name):] if pos >= 0 else content
    pcm = re.search(r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b", tail)
    if pcm and pcm.group(1).upper() != (deceased_pc or "").upper():
        contact_pc = pcm.group(1).upper()
    if not contact_pc:  # else last postcode that isn't the deceased's
        for pc in reversed(re.findall(r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b", content)):
            if pc.upper() != (deceased_pc or "").upper():
                contact_pc = pc.upper()
                break
    phone = ""
    pm2 = re.search(r"Telephone:?\s+([0-9][0-9\s()+]{6,})", content)
    if pm2:
        phone = re.sub(r"\s{2,}", " ", pm2.group(1)).strip(" .,")
    email = ""
    em = re.search(r"Email(?:\s+address)?:?\s+([^\s]+@[^\s]+)", content, re.I)
    if em:
        email = em.group(1).strip(" .,")
    kind = "solicitor" if re.search(r"\b(Solicitors?|LLP|& Co|Legal|Law|Trust Corporation)\b",
                                    name, re.I) else "executor"
    return {"name": name[:60], "ref": ref, "postcode": contact_pc,
            "phone": phone, "email": email, "kind": kind}


_NOTICE_CACHE = {}


def _fetch_notice_text(url):
    """The search feed omits the executor block; the notice's own page carries it
    in labelled fields (Executor/Administrator Company Name, Postcode, Reference).
    Fetch that page and flatten to text. Cached; fails soft; logs HTTP status."""
    import requests
    if not url:
        return ""
    if url in _NOTICE_CACHE:
        return _NOTICE_CACHE[url]
    if _dead("gazette"):
        return ""
    txt, made_request = "", False
    hdrs = {"User-Agent": _UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
    try:
        r = requests.get(url, headers=hdrs, timeout=20)
        made_request = True
        if r.status_code == 429:
            _kill("gazette", "429")
            _NOTICE_CACHE[url] = ""
            return ""
        if r.status_code != 200:
            print(f"   notice page HTTP {r.status_code}: {url}")
        if r.ok:
            txt = _strip_tags(r.text)
    except Exception as e:
        print(f"   notice fetch failed {url}: {e}")
        if _throttled(e):
            _kill("gazette", "429")
    if made_request:
        time.sleep(GAZETTE_CRAWL_DELAY)  # respect The Gazette's 1-request/10s crawl-delay
    _NOTICE_CACHE[url] = txt
    return txt


_PTYPE = {"detached": "detached", "semi-detached": "semi", "terraced": "terraced",
          "flat-maisonette": "flat", "other": "other"}


def _lrval(x):
    """Pull a scalar from HM Land Registry linked-data JSON (handles nesting)."""
    if x is None or isinstance(x, (str, int, float)):
        return x
    if isinstance(x, list):
        return _lrval(x[0]) if x else None
    if isinstance(x, dict):
        for k in ("_value", "prefLabel", "label", "_label", "@id"):
            if k in x:
                v = _lrval(x[k])
                if k == "@id" and isinstance(v, str):
                    return v.rstrip("/").rsplit("/", 1)[-1]
                return v
    return None


def _pp_parse(data):
    items = (data.get("result") or {}).get("items")
    if items is None:
        items = data.get("items") or []
    sales = []
    for it in items:
        price = _lrval(it.get("pricePaid"))
        if not price:
            continue
        ptype = _lrval(it.get("propertyType"))
        t = None
        if ptype:
            t = _PTYPE.get(str(ptype).lower().rsplit("/", 1)[-1], str(ptype).lower())
        addr = it.get("propertyAddress") or {}
        if isinstance(addr, list):
            addr = addr[0] if addr else {}
        paon = _lrval(addr.get("paon")) if isinstance(addr, dict) else None
        sales.append({"price": int(price), "date": str(_lrval(it.get("transactionDate")) or "")[:10],
                      "type": t, "paon": str(paon or "").upper()})
    return sales


def _pp_get(params):
    """One HM Land Registry Price Paid query (free, keyless), newest first."""
    import requests
    url = "https://landregistry.data.gov.uk/data/ppi/transaction-record.json"
    if _dead("landregistry"):
        return []
    try:
        r = requests.get(url, params={**params, "_pageSize": 150, "_sort": "-transactionDate"},
                         headers={"User-Agent": _UA, "Accept": "application/json"}, timeout=30)
        r.raise_for_status()
        return _pp_parse(r.json())
    except Exception as e:
        print(f"   price-paid fetch failed ({params}): {e}")
        if _throttled(e):
            _kill("landregistry", "403 blocked" if "403" in str(e) else "429")
        return []


def fetch_price_paid(postcode):
    """Sales in an exact postcode (micro-local, reliable)."""
    return _pp_get({"propertyAddress.postcode": postcode})


def fetch_price_paid_town(town):
    """Town-wide sales - coarse fallback when a postcode has no LR history."""
    return _pp_get({"propertyAddress.town": town.upper()})


def price_context(sales, paon_hint):
    """Subject house type + comparable value range from a postcode's sales."""
    if not sales:
        return {}
    ctx = {}
    ph = (paon_hint or "").strip().upper()
    subj = None
    if ph:
        for s in sales:
            if s["paon"] and (s["paon"] == ph or s["paon"].split(",")[0].strip() == ph):
                if subj is None or s["date"] > subj["date"]:
                    subj = s
    if subj:
        ctx["subject_type"] = subj["type"]
        ctx["last_price"] = subj["price"]
        ctx["last_year"] = subj["date"][:4]
    yr_cut = datetime.now(timezone.utc).year - 7
    recent = [s for s in sales if s["date"][:4].isdigit() and int(s["date"][:4]) >= yr_cut]
    if subj and subj["type"]:
        same = [s for s in recent if s["type"] == subj["type"]]
        if len(same) >= 3:
            recent = same
    prices = sorted(s["price"] for s in recent)
    if not prices:
        prices = sorted(s["price"] for s in sales)[-8:]
    if prices:
        n = len(prices)
        ctx.update({"est_low": prices[max(0, n // 4 - 1)],
                    "est_high": prices[min(n - 1, (3 * n) // 4)],
                    "est_mid": prices[n // 2], "n_comps": n})
        if not ctx.get("subject_type"):
            types = [s["type"] for s in recent if s["type"]]
            if types:
                ctx["subject_type"] = max(set(types), key=types.count)
    return ctx



# ===========================================================================
# LOCAL PRICE PAID VALUATION
# Land Registry blocks live API calls from cloud IPs (403), so sold prices come
# from a local file built once from their free bulk download - same pattern as
# the INSPIRE parcels and OS footprints, which have never failed.
# ===========================================================================
_PPD = None
_PPD_INDEX = None


def _load_ppd():
    global _PPD
    if _PPD is not None:
        return _PPD
    try:
        with gzip.open(PPD_FILE, "rt") as f:
            _PPD = json.load(f).get("sales", [])
        print(f"- loaded {len(_PPD):,} local Price Paid sales")
    except Exception as e:
        print(f"- local price-paid data unavailable ({e}); falling back to API")
        _PPD = []
    return _PPD


def _ppd_year_index():
    """Build a local price index from the data itself: median sale price per year.
    Lets us restate an old sale in today's money without any external HPI feed."""
    global _PPD_INDEX
    if _PPD_INDEX is not None:
        return _PPD_INDEX
    by_year = {}
    for r in _load_ppd():
        y = r["d"][:4]
        if y.isdigit():
            by_year.setdefault(int(y), []).append(r["p"])
    idx = {}
    for y, prices in by_year.items():
        if len(prices) >= 8:
            prices.sort()
            idx[y] = prices[len(prices) // 2]
    _PPD_INDEX = idx
    return idx


def _adjust_to_today(price, year):
    """Restate an old sale price in today's money using the local index."""
    idx = _ppd_year_index()
    if not idx or year not in idx:
        return price
    latest = max(idx)
    if idx[year] <= 0:
        return price
    return int(price * (idx[latest] / idx[year]))


def _sector(pc):
    pc = (pc or "").upper().strip()
    return pc.split(" ")[0] + " " + pc.split(" ")[1][:1] if " " in pc else pc




_EPC_LOCAL = None


def _load_epc_local():
    """Optional bulk EPC file keyed 'POSTCODE|PAON' -> {fa, form, rooms}.
    When present, comps become size-and-form matched (the surveyor method);
    when absent, everything degrades gracefully to the current behaviour."""
    global _EPC_LOCAL
    if _EPC_LOCAL is not None:
        return _EPC_LOCAL
    try:
        with gzip.open(EPC_LOCAL_FILE, "rt") as f:
            _EPC_LOCAL = json.load(f).get("certs", {})
        print(f"- loaded {len(_EPC_LOCAL):,} local EPC certificates for comps")
    except Exception:
        _EPC_LOCAL = {}
    return _EPC_LOCAL


def _comp_floor_area(r, conn=None):
    """Floor area for a comparable sale, from the local bulk EPC file ONLY
    (epc_region.json.gz, built by make_epc.py). NO live EPC calls for comparables:
    the register is reserved for subject lookups, so a valuation over dozens of comps
    can never burn the EPC quota. Absent bulk file -> None -> comps stay type-and-
    geography matched (not size-matched), degrading gracefully. `conn` is accepted for
    call-site compatibility and unused."""
    e = _load_epc_local().get((r["pc"] + "|" + r["n"]).upper())
    return e.get("fa") if e else None

def find_comps(postcode, paon, want_type=None, addr_line="", k=6, years=12,
               subject_fa=None, conn=None):
    """Replicate the human comparables process (the Zoopla routine):
    1. same STREET, same type, recent          - the comps a person trusts most
    2. widen to postcode, then sector, if thin
    3. restate each sale in today's money
    4. estimate = median of the chosen comps; band = their actual spread
    Returns (ctx, comp_list) - the named comps go to the app so you can judge
    them yourself, exactly as you would on a sold-prices page."""
    sales = _load_ppd()
    if not sales or not postcode:
        return {}, []
    pc = (postcode or "").upper().strip()
    sec = _sector(pc)
    cutoff = str(datetime.now(timezone.utc).year - years)
    lead_norm = _norm_addr(addr_line)
    ph = (paon or "").strip().upper()

    def street_of(r):
        return (r.get("s") or "").strip().upper()

    # which street is the subject on? longest PPD street name found in its address
    subj_street = ""
    if lead_norm:
        cands = {street_of(r) for r in sales if r["pc"] == pc and street_of(r)}
        for st in sorted(cands, key=len, reverse=True):
            if st and st in lead_norm:
                subj_street = st
                break

    pool = []
    for r in sales:
        if r["d"][:4] < cutoff:
            continue
        if want_type and r["t"] != want_type:
            continue
        if subject_fa:
            cfa = _comp_floor_area(r, conn)
            if cfa and not (0.75 * subject_fa <= cfa <= 1.30 * subject_fa):
                continue                    # a real comp is a SIMILAR-SIZED house
        if ph and r["pc"] == pc and r["n"] == ph:
            continue                                  # the subject itself isn't a comp
        if subj_street and street_of(r) == subj_street and r["pc"].split(" ")[0] == pc.split(" ")[0]:
            scope = 3                                  # same street - what a human trusts
        elif r["pc"] == pc:
            scope = 2
        elif _sector(r["pc"]) == sec:
            scope = 1
        else:
            continue
        pool.append((scope, r))
    if not pool:
        return {}, []

    best_scope = max(p[0] for p in pool)
    # prefer the tightest scope that still gives a usable handful, like a person would
    for scope_min in (3, 2, 1):
        chosen = [r for sc, r in pool if sc >= scope_min]
        if len(chosen) >= 3 or scope_min == 1:
            break
    chosen.sort(key=lambda r: r["d"], reverse=True)
    chosen = chosen[:max(k, 3)]

    adj = sorted(_adjust_to_today(r["p"], int(r["d"][:4])) for r in chosen)
    n = len(adj)
    if n < 3:
        return {}, []
    # surveyor method: when the comps have known floor areas, price per m2
    if subject_fa:
        rates = []
        for r in chosen:
            cfa = _comp_floor_area(r, conn)
            if cfa:
                rates.append(_adjust_to_today(r["p"], int(r["d"][:4])) / cfa)
        if len(rates) >= 3:
            rates.sort()
            m = len(rates)
            return ({"est_mid": int(rates[m // 2] * subject_fa),
                     "est_low": int(rates[max(0, m // 4)] * subject_fa),
                     "est_high": int(rates[min(m - 1, (3 * m) // 4)] * subject_fa),
                     "n_comps": m, "basis": "\u00a3/m\u00b2, size-matched",
                     "basis_type": want_type or "mixed"},
                    [{"addr": (r["n"] + " " + (r.get("s") or "").title()).strip(),
                      "price": r["p"], "year": r["d"][:4],
                      "adj": _adjust_to_today(r["p"], int(r["d"][:4])),
                      "pc": r["pc"]} for r in chosen])
    scope_label = {3: "same street", 2: "this postcode", 1: "nearby (" + sec + ")"}[
        3 if (subj_street and any(street_of(r) == subj_street for r in chosen)) else
        (2 if all(r["pc"] == pc for r in chosen) else 1)]
    ctx = {"est_mid": adj[n // 2],
           "est_low": adj[max(0, n // 4)],
           "est_high": adj[min(n - 1, (3 * n) // 4)],
           "n_comps": n,
           "basis": scope_label,
           "basis_type": want_type or "mixed"}
    comp_list = [{"addr": (r["n"] + " " + street_of(r).title()).strip(),
                  "price": r["p"], "year": r["d"][:4],
                  "adj": _adjust_to_today(r["p"], int(r["d"][:4])),
                  "pc": r["pc"]} for r in chosen]
    return ctx, comp_list

_PPD_BY_DISTRICT = None
_TYPE_INDEX = None
VALUE_MIN_SALES = 5
# When the middle half of the similar sales runs from, say, £770k to £1.65m, the middle of it says
# little. On 1,200 real sales: typically 9% out when they sit close together, 17-25% beyond this.
VALUE_MAX_SPREAD = 1.5


def _sales_by_district():
    global _PPD_BY_DISTRICT, _TYPE_INDEX
    if _PPD_BY_DISTRICT is None:
        by, years = {}, {}
        for r in _load_ppd():
            by.setdefault(r["pc"].split(" ")[0], []).append(r)
            years.setdefault((r["t"], int(r["d"][:4])), []).append(r["p"])
        _PPD_BY_DISTRICT = by
        # median price per year FOR EACH TYPE: a year that sold more flats must not drag down
        # the restated price of a detached house
        _TYPE_INDEX = {k: sorted(v)[len(v) // 2] for k, v in years.items() if len(v) >= 8}
    return _PPD_BY_DISTRICT


def _restate(price, typ, year):
    _sales_by_district()
    latest = max((y for t, y in _TYPE_INDEX if t == typ), default=None)
    a, b = _TYPE_INDEX.get((typ, year)), _TYPE_INDEX.get((typ, latest))
    return price * b / a if a and b else None


def value_from_similar(postcode, street, kind, beds=0, floor_m2=None, paon="", years=8, k=12):
    """What similar homes have sold for: SAME TYPE and SIMILAR SIZE, nearest first.
    Size is floor area when we know it is this home's own, otherwise the number of rooms on
    each sale's energy certificate (bedrooms + 2, give or take one). If type or size is
    unknown there is no fair comparison, so this returns {} rather than a guess.

    Tested on 1,200 local house sales from 2024 on, predicting each from earlier sales only.
    Typical error: 10% on floor area, 13% on rooms. The old any-type area figure: 22%."""
    typ = {"detached": "detached", "semi": "semi", "terrace": "terraced", "terraced": "terraced"}.get(kind)
    if not typ or not (floor_m2 or beds):
        return {}
    pc = (postcode or "").upper().strip()
    if not pc:
        return {}
    dist, sec = pc.split(" ")[0], (_sector(pc) if " " in pc else None)
    street = _norm_addr(street)
    this_year = datetime.now(timezone.utc).year
    certs, pool = _load_epc_local(), []
    for r in _sales_by_district().get(dist, []):
        y = int(r["d"][:4])
        if r["t"] != typ or y < this_year - years:
            continue
        if paon and r["pc"] == pc and r["n"] == str(paon).upper():
            continue
        cert = certs.get((r["pc"] + "|" + r["n"]).upper()) or {}
        if floor_m2:
            fa = cert.get("fa")
            if not fa or not 0.75 <= fa / floor_m2 <= 1.30:
                continue
        else:
            rooms = cert.get("rooms")
            if not rooms or abs(rooms - (beds + 2)) > 1:
                continue
        now = _restate(r["p"], typ, y)
        if now:
            pool.append((r, now / cert["fa"] * floor_m2 if floor_m2 else now))
    scopes = [("same street", lambda r: bool(street) and _norm_addr(r.get("s")) == street)]
    if sec:
        scopes += [("same postcode", lambda r: r["pc"] == pc), ("nearby", lambda r: _sector(r["pc"]) == sec)]
    scopes.append((dist, lambda r: True))
    for basis, near in scopes:
        got = [x for x in pool if near(x[0])]
        if len(got) >= VALUE_MIN_SALES:
            break
    else:
        return {}
    got = sorted(got, key=lambda x: x[0]["d"], reverse=True)[:k]
    vals, n = sorted(v for _, v in got), len(got)
    if vals[min(n - 1, 3 * n // 4)] > vals[n // 4] * VALUE_MAX_SPREAD:
        return {}
    return {"est_low": int(vals[n // 4]), "est_mid": int(vals[n // 2]),
            "est_high": int(vals[min(n - 1, 3 * n // 4)]), "n_comps": n, "basis": basis,
            "basis_type": typ, "matched_on": "floor area" if floor_m2 else "bedrooms",
            "comps": [{"addr": (r["n"] + " " + (r.get("s") or "").title()).strip(), "price": r["p"],
                       "year": r["d"][:4], "adj": int(v), "pc": r["pc"]} for r, v in got[:6]]}


_AUCTION_RE = re.compile(r"\b(?:by|via|for|online|traditional|modern method of) auction\b|\bsecure sale\b", re.I)


def judge_price(p):
    """Is the asking price low, fair or high against similar homes? Only where there is a real
    asking price AND a like-for-like comparison. Stamps p["value"] for the app."""
    ask, mid, on = p.get("price"), p.get("est_mid"), p.get("est_matched_on")
    if "auction" in (p.get("watch") or []) or _AUCTION_RE.search(p.get("description_raw") or ""):
        p["by_auction"] = True          # a guide price is bait, not an asking price
        p["value"] = None
        return None
    if p.get("is_probate") or not ask or not mid or not on:
        p["value"] = None
        return None
    gap = (mid - ask) / mid
    margin = 0.10 if on == "floor area" else 0.13      # the method's own typical error
    verdict = ("check" if gap > 0.35 else              # too good: usually wrong data or a catch
               "low" if gap > margin and ask < p["est_low"] else
               "high" if gap < -margin and ask > p["est_high"] else "fair")
    p["value"] = {"gap": int(mid - ask), "pct": round(gap * 100), "verdict": verdict}
    return p["value"]


def price_context_local(postcode, paon, want_type=None, years=10):
    """Estimate value from local sold prices: same property type, closest
    geography, recent, restated in today's money. Returns the same shape as the
    old API-based price_context so the rest of the pipeline is unchanged."""
    sales = _load_ppd()
    if not sales:
        return {}
    pc = (postcode or "").upper().strip()
    if not pc:
        return {}
    cutoff = str(datetime.now(timezone.utc).year - years)
    sec, dist = _sector(pc), pc.split(" ")[0]

    ctx = {}
    # the subject property's own last sale - the strongest evidence there is.
    # Restated to today's money it gives a PROPERTY-SPECIFIC estimate, far
    # tighter than any area band (area bands are wide because detached stock
    # genuinely varies from cottages to manors - that is variety, not error).
    ph = (paon or "").strip().upper()
    if ph:
        own = [r for r in sales if r["pc"] == pc and r["n"] == ph]
        if own:
            last = max(own, key=lambda r: r["d"])
            ctx["subject_type"] = last["t"]
            ctx["last_price"] = last["p"]
            ctx["last_year"] = last["d"][:4]
            want_type = want_type or last["t"]
            est = _adjust_to_today(last["p"], int(last["d"][:4]))
            age = datetime.now(timezone.utc).year - int(last["d"][:4])
            band = min(0.18, 0.08 + 0.004 * age)   # index handles the market; this is condition/extension risk
            ctx.update({"est_mid": est,
                        "est_low": int(est * (1 - band)),
                        "est_high": int(est * (1 + band)),
                        "n_comps": len(own),
                        "basis": "own " + last["d"][:4] + " sale restated",
                        "basis_type": last["t"]})
            return ctx

    # widen the net only as far as needed to get a usable sample
    for scope, pred in (("postcode", lambda r: r["pc"] == pc),
                        ("sector", lambda r: _sector(r["pc"]) == sec),
                        ("district", lambda r: r["pc"].split(" ")[0] == dist)):
        pool = [r for r in sales if pred(r) and r["d"][:4] >= cutoff]
        if want_type:
            typed = [r for r in pool if r["t"] == want_type]
            if len(typed) >= 5:
                pool = typed
        if len(pool) >= 5:
            adj = sorted(_adjust_to_today(r["p"], int(r["d"][:4])) for r in pool)
            n = len(adj)
            ctx.update({"est_low": adj[max(0, n // 4 - 1)],
                        "est_high": adj[min(n - 1, (3 * n) // 4)],
                        "est_mid": adj[n // 2],
                        "n_comps": n, "basis": scope,
                        "basis_type": want_type or "all types"})
            if not ctx.get("subject_type") and want_type:
                ctx["subject_type"] = want_type
            return ctx
    return ctx

def _streetview_url(lat, lng):
    return f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat},{lng}"


def homedata_epc(conn, postcode, paon):
    """Floor area (m2) for a property via Homedata: postcode -> UPRN -> EPC.
    Reuses your existing key; cached so each property is fetched at most once."""
    if not HOMEDATA_API_KEY or USE_MOCK:
        return {}
    if _dead("homedata"):
        return {}
    key = f"{postcode}|{paon}".upper()
    row = conn.execute("SELECT data FROM epccache WHERE k=?", (key,)).fetchone()
    if row:
        try:
            return json.loads(row["data"])
        except Exception:
            return {}
    import requests
    uprn = None
    try:
        r = requests.get(f"{HOMEDATA_BASE}/address/postcode/{postcode.replace(' ', '%20')}/",
                         headers=_headers(), timeout=20)
        r.raise_for_status()
        js = r.json()
        addrs = (js.get("addresses") or js.get("results")
                 or (js if isinstance(js, list) else []))
        ph = (paon or "").strip().upper()
        for a in addrs:
            u = a.get("uprn") or a.get("property_uprn")
            if not u:
                continue
            astr = " ".join(str(a.get(k, "")) for k in
                            ("address", "display_address", "line_1", "single_line_address",
                             "paon", "building_number", "building_name")).upper().strip()
            if ph and re.match(rf"{re.escape(ph)}\b", astr):
                uprn = str(u)
                break
        if not uprn and len(addrs) == 1:           # sparse postcode -> unambiguous
            u0 = addrs[0].get("uprn") or addrs[0].get("property_uprn")
            uprn = str(u0) if u0 else None
    except Exception as e:
        print(f"      epc address lookup failed ({postcode}): {e}")
        if _throttled(e):
            _kill("homedata", "429")
    result = {}
    if uprn:
        epc = (enrich_property(uprn) or {}).get("epc") or {}
        if epc.get("floor_area_m2"):
            result = {"floor_area_m2": epc["floor_area_m2"], "age_band": epc.get("age_band"),
                      "rating": epc.get("rating"), "uprn": uprn}
    if result.get("floor_area_m2"):
        conn.execute("INSERT OR REPLACE INTO epccache VALUES (?,?)", (key, json.dumps(result)))
        conn.commit()
    return result



# ===========================================================================
# EPC REGISTER (free, official) - floor area, property type, BUILT FORM.
# Replaces the paid Homedata enrichment. Two calls: search -> certificate.
# ===========================================================================
_EPC_FLOOR_KEYS = ("total_floor_area", "total-floor-area", "totalFloorArea",
                   "floor_area", "habitable_floor_area", "total_floor_area_m2")
_EPC_FORM_KEYS = ("built_form", "built-form", "builtForm")
_EPC_TYPE_KEYS = ("property_type", "property-type", "propertyType", "dwelling_type")
_EPC_AGE_KEYS = ("construction_age_band", "construction-age-band", "constructionAgeBand")
_EPC_BAND_KEYS = ("current_energy_efficiency_band", "current-energy-rating",
                  "currentEnergyEfficiencyBand", "energy_rating")


def _dig(obj, keys):
    """Find the first matching key anywhere in a nested dict (schemas vary by version)."""
    if isinstance(obj, dict):
        for k in keys:
            if k in obj and obj[k] not in (None, ""):
                return obj[k]
        for v in obj.values():
            r = _dig(v, keys)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _dig(v, keys)
            if r is not None:
                return r
    return None


_EPC_LOGGED = [0]


def _epc_get(path, params):
    import requests
    if not EPC_API_KEY:
        print("      epc: no EPC_API_KEY visible - skipping")
        return None
    if _dead("epc"):
        return None
    url = EPC_BASE + path
    try:
        r = requests.get(url, params=params, timeout=25,
                         headers={"Authorization": f"Bearer {EPC_API_KEY}",
                                  "Accept": "application/json", "User-Agent": _UA})
        if _EPC_LOGGED[0] < 3:          # verbose for the first few, then quiet
            _EPC_LOGGED[0] += 1
            print(f"      epc {path} {params} -> HTTP {r.status_code}; "
                  f"body starts: {r.text[:200]!r}")
        if r.status_code == 429:
            _kill("epc", "429")
            return None
        if r.status_code in (401, 403):
            print(f"      epc AUTH problem HTTP {r.status_code} - check the token value")
            _kill("epc", str(r.status_code))
            return None
        if r.status_code == 404:
            return None                  # genuinely no certificate for this query
        r.raise_for_status()
        return r.json()
    except Exception as e:
        print(f"      epc {path} failed: {e}")
        if _throttled(e):
            _kill("epc", "429")
        return None



def _norm_addr(t):
    """Uppercase, strip punctuation, collapse spaces - for address comparison."""
    t = re.sub(r"[^A-Z0-9 ]", " ", (t or "").upper())
    return re.sub(r"\s+", " ", t).strip()


_ADDR_STOP = {"THE", "OF", "AND", "ROAD", "RD", "LANE", "LN", "CLOSE", "DRIVE",
              "AVENUE", "AVE", "STREET", "ST", "WAY", "COURT", "HOUSE", "COTTAGE",
              "FARNHAM", "SURREY", "HAMPSHIRE", "DECEASED", "LATE"}


def _addr_match_score(epc_line, lead_addr):
    """0-1 similarity between an EPC address line and a probate/listing address.
    House numbers must agree when both sides have one; otherwise token overlap."""
    a = set(_norm_addr(epc_line).split())
    b = set(_norm_addr(lead_addr).split())
    if not a or not b:
        return 0.0
    na = {t for t in a if t.isdigit()}
    nb = {t for t in b if t.isdigit()}
    if na and nb and not (na & nb):
        return 0.0                      # different house numbers - definitely not it
    if bool(na) != bool(nb):
        # One side is numbered, the other isn't: we cannot prove it's the same house,
        # and matching on street name alone would attach a NEIGHBOUR's certificate.
        return 0.30                     # deliberately below the 0.45 match threshold
    # Score on NAME tokens only - a shared house number must never carry a match on
    # its own, or "4 Brock Close" would match "4 Cedarways".
    aw = (a - _ADDR_STOP) - na
    bw = (b - _ADDR_STOP) - nb
    if not aw or not bw:
        aw, bw = a - na, b - nb
    if not aw or not bw:
        return 1.0 if (na and nb and (na & nb)) else 0.0
    overlap = len(aw & bw) / min(len(aw), len(bw))
    if na and nb and (na & nb):
        overlap = min(1.0, overlap + 0.35)   # matching house number corroborates
    return overlap

def epc_lookup(conn, postcode, paon, addr_hint="", budget=None):
    """Postcode + house number -> the property's EPC record (free, official register).
    Gives floor area, property type and BUILT FORM (detached/semi/terrace) - the last
    of which is what lets us drop semis reliably instead of guessing from the address.
    `budget` (a mutable [int], optional) caps live search calls per run: cache hits are
    always free; a live lookup is only made while budget remains, then it's decremented."""
    if not EPC_ENABLED or not postcode:
        return {}
    # An outward-only / malformed postcode (e.g. 'GU9') can't identify a single dwelling,
    # so a live register search on it is wasted budget - skip it.
    if not re.match(r"^[A-Za-z]{1,2}\d[A-Za-z\d]?\s*\d[A-Za-z]{2}$", postcode.strip()):
        return {}
    key = f"EPC|{postcode}|{paon}|{(addr_hint or '')[:40]}".upper()
    row = conn.execute("SELECT data FROM epccache WHERE k=?", (key,)).fetchone()
    if row:
        try:
            return json.loads(row["data"])
        except Exception:
            return {}
    if _dead("epc"):
        return {}
    if budget is not None:
        if budget[0] <= 0:
            return {}
        budget[0] -= 1
    data = _epc_get("/api/domestic/search", {"postcode": postcode})
    certs = (data or {}).get("data") or []
    if isinstance(certs, dict):
        certs = [certs]
    if not certs:
        return {}
    target = (addr_hint or paon or "").strip()
    best, best_score = None, 0.0
    for c in certs:
        line = " ".join(str(c.get(k) or "") for k in
                        ("addressLine1", "addressLine2", "addressLine3", "addressLine4"))
        sc = _addr_match_score(line, target)
        if sc > best_score or (sc == best_score and best is not None
                               and str(c.get("registrationDate", "")) > str(best.get("registrationDate", ""))):
            best, best_score = c, sc
    pick = best if best_score >= 0.45 else None
    if pick is None and len(certs) == 1:
        # Single-certificate postcode: only accept when we can PROVE it's the same
        # dwelling. Safe cases: neither side carries a house number (nothing can
        # contradict), OR both carry a number AND those numbers actually match.
        # Never accept when both are numbered but the numbers DIFFER - that would
        # attach a neighbour's certificate (wrong floor area / built form / value).
        one = certs[0]
        cert_nums = set(re.findall(r"\d+", str(one.get("addressLine1") or "")))
        lead_nums = set(re.findall(r"\d+", _norm_addr(target)))
        if (not cert_nums and not lead_nums) or (cert_nums and lead_nums and (cert_nums & lead_nums)):
            pick = one
    if pick is None:
        if _EPC_LOGGED[0] <= 3:
            sample = [str(c.get("addressLine1") or "") for c in certs[:4]]
            print(f"      epc no address match for {target!r} in {postcode} "
                  f"(best {best_score:.2f}); certs: {sample}")
        return {}
    num = pick.get("certificateNumber") or pick.get("certificate_number")
    full = _epc_get("/api/certificate", {"certificate_number": num}) if num else None
    body = (full or {}).get("data") or {}
    fa = _dig(body, _EPC_FLOOR_KEYS)
    try:
        fa = int(round(float(fa))) if fa is not None else None
    except Exception:
        fa = None
    out = {"floor_area_m2": fa,
           "built_form": _as_text(_dig(body, _EPC_FORM_KEYS), _BUILT_FORM_CODES),
           "property_type": _as_text(_dig(body, _EPC_TYPE_KEYS), _PROP_TYPE_CODES),
           "age_band": _dig(body, _EPC_AGE_KEYS) or "",
           "rating": (pick.get("currentEnergyEfficiencyBand")
                      or _dig(body, _EPC_BAND_KEYS) or ""),
           "uprn": pick.get("uprn") or _dig(body, ("uprn",)) or "",
           "certificate": num or ""}
    if _EPC_LOGGED[0] <= 3:
        print(f"      epc matched {target!r} -> cert {pick.get('addressLine1')!r} | "
              f"floor={out['floor_area_m2']} "
              f"form={out['built_form']!r} type={out['property_type']!r} "
              f"(raw form={_dig(body, _EPC_FORM_KEYS)!r} "
              f"raw type={_dig(body, _EPC_TYPE_KEYS)!r}) (cert {num})")
        if body:
            print(f"      epc certificate keys: {sorted(body)[:40]}")
    if out["floor_area_m2"] or out["built_form"]:
        conn.execute("INSERT OR REPLACE INTO epccache VALUES (?,?)", (key, json.dumps(out)))
        conn.commit()
    return out


def _canon_pc(pc):
    """Canonical UK postcode (upper, single space before the 3-char inward code) so a
    subject's noisy postcode matches the bulk EPC file's keys (built the same way)."""
    s = re.sub(r"\s+", "", (pc or "").upper())
    return s[:-3] + " " + s[-3:] if len(s) >= 5 else s


def subject_epc(conn, postcode, paon, addr_hint="", budget=None):
    """Floor area / built form / type / UPRN for a SUBJECT property. Prefers the local
    bulk EPC file (free, offline, EXACT postcode+house-number match) and only calls the
    live register on a miss - cutting register calls and speeding runs once the bulk file
    is present, and (with uprn_coords) letting a subject be precisely located offline.
    Same return shape as epc_lookup, so callers are unchanged. The exact key match means
    it can never attach a neighbour's certificate."""
    pc, hn = (postcode or "").strip(), (paon or "").strip()
    if pc and hn:
        e = _load_epc_local().get(f"{_canon_pc(pc)}|{hn}".upper())
        # Only short-circuit the live lookup when the bulk file ALSO gives a UPRN - the
        # UPRN is what drives precise (offline) geocoding, so a bulk file lacking it must
        # not suppress the live call, or subjects would silently lose their precise plot.
        # Comparables read the bulk file directly (they need only floor area), so a
        # UPRN-less bulk file still fully powers size-matched valuation.
        if e and e.get("fa") and e.get("uprn"):
            return {"floor_area_m2": e.get("fa"),
                    "built_form": e.get("form") or "",
                    "property_type": e.get("type") or "",
                    "age_band": "",
                    "rating": e.get("rating") or "",
                    "uprn": e.get("uprn") or "",
                    "certificate": ""}
    return epc_lookup(conn, postcode, paon, addr_hint, budget=budget)


# RdSAP stores built form / property type as numeric codes in the raw certificate.
# Standard SAP enumeration - used for LABELLING and (where confident) exclusion.
_BUILT_FORM_CODES = {1: "Detached", 2: "Semi-Detached", 3: "End-Terrace",
                     4: "Mid-Terrace", 5: "Enclosed End-Terrace",
                     6: "Enclosed Mid-Terrace"}
_PROP_TYPE_CODES = {0: "House", 1: "Bungalow", 2: "Flat", 3: "Maisonette",
                    4: "Park home"}


def _as_text(v, codes):
    """Certificates return either text or an RdSAP numeric code - normalise to text."""
    if v is None or v == "":
        return ""
    if isinstance(v, str) and not v.strip().isdigit():
        return v.strip()
    try:
        return codes.get(int(float(v)), "")
    except (TypeError, ValueError):
        return str(v)


def _form_is_excluded(built_form, prop_type):
    """EPC built form is the reliable way to drop semis/terraces. Type-safe:
    the raw certificate may hand us an int, a numeric string, or plain text."""
    f = str(built_form or "").lower()
    t = str(prop_type or "").lower()
    if any(k in t for k in ("flat", "maisonette", "park home")):
        return True
    return any(k in f for k in ("semi-detached", "semi detached", "mid-terrace",
                                "mid terrace", "end-terrace", "end terrace", "enclosed"))

_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], 1)}


def _parse_dmy(s):
    """'14 March 2026' / '3rd February 2026' -> date."""
    m = re.match(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(\d{4})", (s or "").strip())
    if not m:
        return None
    mon = _MONTHS.get(m.group(2).lower())
    if not mon:
        return None
    try:
        return date(int(m.group(3)), mon, int(m.group(1)))
    except ValueError:
        return None


def _add_months(d0, n):
    t = d0.month - 1 + n
    return date(d0.year + t // 12, t % 12 + 1, 1)


def market_window(dod, notice_iso, today):
    """Estimated time-to-market from probate averages (death->market ~6-12 months;
    Gazette notice is post-grant, so notice->market ~1-6 months). Returns a phrase."""
    lo = hi = None
    if dod:
        lo, hi = _add_months(dod, 6), _add_months(dod, 12)
    elif notice_iso:
        try:
            nd = date.fromisoformat(notice_iso[:10])
            lo, hi = _add_months(nd, 1), _add_months(nd, 6)
        except Exception:
            pass
    if not lo:
        return None
    if today < lo:
        return f"Est. on market {lo:%b %Y}\u2013{hi:%b %Y}"
    if today <= hi:
        return f"Likely to market soon (by ~{hi:%b %Y})"
    return "May be on market now \u2014 check"


def fetch_probate_leads(conn):
    """Deceased Estates notices from The Gazette near home - the legal way to
    see an estate (often an empty house) before it reaches the market.
    One location-filtered query; free, no key, Open Government Licence."""
    if not PROBATE_ENABLED:
        return []
    import requests
    since = (datetime.now(timezone.utc).date()
             - timedelta(days=PROBATE_LOOKBACK_DAYS)).isoformat()
    params = {"location-postcode-1": PROBATE_LOCATION,
              "location-distance-1": PROBATE_RADIUS_MI,
              "start-publish-date": since,
              "results-page-size": 100, "sort-by": "latest-date"}
    url = "https://www.thegazette.co.uk/wills-and-probate/notice/data.json"
    if _dead("gazette"):
        return []
    try:
        r = requests.get(url, params=params, headers={"User-Agent": _UA}, timeout=30)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        print(f"   probate fetch failed: {e}")
        if _throttled(e):
            _kill("gazette", "429/403")   # parks the notice-page fetches too (same host)
        return []

    entries = data.get("entry") or []
    _notice_fetches = [0]
    if isinstance(entries, dict):
        entries = [entries]

    raw = []
    for e in entries:
        content = _strip_tags(e.get("content") or "")
        pc = re.search(r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b", content)
        if not pc:
            continue
        pc_up = pc.group(1).upper()
        if pc_up.split()[0] in EXCLUDE_DISTRICTS:      # drop Aldershot/Fleet before any fetch
            continue
        pid = (e.get("id") or "").rsplit("/", 1)[-1]
        _lnk = e.get("link")
        notice_url = ""
        if isinstance(_lnk, dict):
            notice_url = _lnk.get("@href") or _lnk.get("href") or ""
        elif isinstance(_lnk, list):
            for _L in _lnk:
                if isinstance(_L, dict) and _L.get("@rel", "alternate") == "alternate":
                    notice_url = _L.get("@href") or _L.get("href") or ""
                    if notice_url:
                        break
        elif isinstance(_lnk, str):
            notice_url = _lnk
        if not notice_url:
            notice_url = f"https://www.thegazette.co.uk/notice/{pid}"
        dod = re.search(r"(?:who )?died on\s+(?:the\s+)?"
                        r"(\d{1,2}(?:st|nd|rd|th)?\s+\w+\s+\d{4})", content, re.I)
        # Prefer address-specific anchors; only fall back to a bare "of", which can match
        # too early (e.g. "estate of NAME deceased ... of 43 ...") and swallow the name.
        # Then strip leading noise so the HOUSE NUMBER, not "Deceased", anchors the line.
        addr_line = ""
        _PC = r"[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}"
        for _pat in (r"(?:lately residing at|residing at|late of|formerly of)\s+(.+?),?\s*" + _PC,
                     r"\bof\s+(.+?),?\s*" + _PC):
            _m = re.search(_pat, content, re.I)
            if _m:
                addr_line = _m.group(1).strip(" ,")
                break
        addr_line = re.sub(r"^(?:the\s+)?(?:late|deceased|of|and)\b[\s,]*", "",
                           addr_line, flags=re.I).strip(" ,")
        if _is_carehome(addr_line + " " + content) or _is_known_carehome(pc_up):
            continue
        if _is_excluded_locality(addr_line + " " + content):   # Hale/Badshot Lea/etc - drop pre-fetch
            continue
        if _addr_is_flat(addr_line):
            continue
        paon_m = re.search(r"\b(\d+[A-Za-z]?)\b", addr_line)   # first house number anywhere, not only leading
        contact = _probate_contact(content, pc_up)
        sample = content[:900]
        if not contact.get("name") and _notice_fetches[0] < NOTICE_DETAIL_CAP:
            _notice_fetches[0] += 1
            detail = _fetch_notice_text(notice_url)
            if detail:
                if _is_carehome(detail):        # named as a care home only on the notice page
                    continue
                c2 = _probate_contact(detail, pc_up)
                if c2.get("name"):
                    contact = c2
                sample = detail[:900]
        raw.append({"id": f"gz_{pid}",
                    "name": _probate_name(e.get("title"), content),
                    "postcode": pc_up,
                    "paon": paon_m.group(1) if paon_m else "",
                    "addr_line": addr_line,
                    "contact": contact,
                    "notice_sample": sample,
                    "dod": dod.group(1) if dod else "",
                    "pub": (e.get("published") or "")[:10],
                    "url": notice_url})
    if not raw:
        return []
    _res = sum(1 for x in raw if (x.get("contact") or {}).get("name"))
    print(f"- probate: {len(raw)} notices, {_res} estate contacts resolved, "
          f"{_notice_fetches[0]} notice-page lookups")

    cache = load_geocache(conn)
    need = sorted({x["postcode"] for x in raw if x["postcode"] not in cache})
    fresh = geocode(need) if need else {}
    save_geocache(conn, fresh)
    coords = {**cache, **fresh}

    today = datetime.now(timezone.utc).date().isoformat()
    out = []
    for x in raw:
        ll = coords.get(x["postcode"])
        if not ll:
            continue
        lat, lng = ll
        epc = subject_epc(conn, x["postcode"], x.get("paon"), x.get("addr_line", ""))
        # (No Homedata EPC fallback: Homedata is reserved for LIVE LISTINGS only - its
        #  ~100/month quota is protected. The free EPC register is the enrichment source.)
        # precise UPRN coordinate (from the EPC certificate) beats the postcode centroid,
        # so the plot/footprint match below is this dwelling's own parcel, not the estate's
        _pll = uprn_coord(epc.get("uprn"))
        precise = bool(_pll)
        if _pll:
            lat, lng = _pll
        fa = epc.get("floor_area_m2")
        if _form_is_excluded(epc.get("built_form"), epc.get("property_type")):
            print(f"   dropped {x.get('addr_line') or x['postcode']} "
                  f"- EPC says {epc.get('built_form') or epc.get('property_type')}")
            continue                                   # real semi/terrace/flat - drop it
        _bf = str(epc.get("built_form") or "").lower()
        epc_type = ("detached" if ("detached" in _bf and "semi" not in _bf) else
                    "semi" if "semi" in _bf else
                    "terraced" if "terrace" in _bf else None)
        # THE HUMAN PROCESS: named comparable sales first (same street where
        # possible), own-sale anchor / area band as fallback. Local file - never blocked.
        ctx = value_from_similar(x["postcode"], re.sub(r"^\d+[A-Za-z]?\s+", "", x.get("addr_line", "").split(",")[0]),
                                 epc_type, 0, epc.get("floor_area_m2"), x.get("paon") or "")
        local_comps = ctx.get("comps") or []
        if not ctx.get("est_mid"):
            ctx, local_comps = find_comps(x["postcode"], x.get("paon"), epc_type,
                                          x.get("addr_line", ""),
                                          subject_fa=epc.get("floor_area_m2"), conn=conn)
        if not ctx.get("est_mid"):
            ctx = price_context_local(x["postcode"], x.get("paon"), epc_type)
            local_comps = []
        basis = ctx.get("basis", "postcode")
        # The old live HM Land Registry Price Paid fallbacks (fetch_price_paid /
        # fetch_price_paid_town) were removed here: that API 403-blocks cloud IPs, so it
        # must NEVER be called from GitHub Actions (a reinforced IP block is fatal).
        # price_context_local above already widens sector -> district from the LOCAL
        # price_paid_region.json.gz (the supported bulk route); a postcode with no local
        # history simply stays unpriced (kept as "Long-held" when PROBATE_KEEP_UNKNOWN).
        typ = ctx.get("subject_type")
        est = ctx.get("est_mid")
        # interest filter - only trust micro-local (postcode/house) data to EXCLUDE;
        # a town-wide median is too coarse to reject a specific house on.
        reliable = (basis == "postcode")
        if reliable and typ and PROBATE_TYPES and typ not in PROBATE_TYPES:
            continue
        if est is not None and (est > PROBATE_MAX_PRICE or est < PROBATE_MIN_PRICE):
            continue
        if est is None and not PROBATE_KEEP_UNKNOWN:
            continue
        reasons = []
        win = market_window(_parse_dmy(x["dod"]), x["pub"], date.today())
        if win:
            reasons.append(win)
        if fa:
            reasons.append(f"{(typ or 'home').title()} \u00b7 {fa} m\u00b2")
        if ctx.get("est_mid"):
            lbl = "area est" if basis == "postcode" else f"{PROBATE_LOCATION}-area est"
            reasons.append(f"~\u00a3{ctx['est_low']//1000}k\u2013\u00a3{ctx['est_high']//1000}k {lbl}")
        elif not fa:
            reasons.append("Long-held \u2014 not sold since 1995")
        reasons = reasons[:3]
        out.append({
            "id": x["id"],
            "address": (f"{x['addr_line']} \u2014 {x['postcode']}" if x.get("addr_line")
                        else f"Estate of {x['name']} \u2014 {x['postcode']}"),
            "owner_note": f"Probate \u2014 estate of {x['name']}",
            "estate_contact": x.get("contact") or {},
            "notice_sample": ("" if (x.get("contact") or {}).get("name") else x.get("notice_sample","")),
            "postcode": x["postcode"], "price": ctx.get("est_mid") or 0, "beds": 0,
            "property_type": (epc.get("built_form") or epc.get("property_type")
                              or ctx.get("subject_type") or "property"), "lat": lat, "lng": lng,
            "precise_location": precise,
            "dist_mi": round(_haversine_mi(HOME, (lat, lng)), 1),
            "score": 68, "reasons": reasons[:3], "flags": ["probate"],
            "is_probate": True, "low_comp": False, "comps": [],
            "streetview_url": _streetview_url(lat, lng), "floor_area_m2": fa,
            "built_form": epc.get("built_form", ""), "epc_rating": epc.get("rating", ""),
            "uprn": epc.get("uprn", ""),
            "market_window": win, "est_low": ctx.get("est_low"), "est_high": ctx.get("est_high"),
            "est_mid": ctx.get("est_mid"),
            "local_comps": local_comps[:6],
            "est_basis": ctx.get("basis", ""), "est_n": ctx.get("n_comps"),
            "est_basis_type": ctx.get("basis_type", ""), "est_matched_on": ctx.get("matched_on"),
            "source": {"name": "The Gazette", "url": x["url"], "uprn": ""},
            "source_label": "PROBATE",
            "enrichment": {"market": {}, "plot": {}, "equity": {}},
            "media": {"photo_count": 0, "has_floorplan": False,
                      "thumb_url": _aerial_thumb(lat, lng)},
            "first_seen": today, "last_seen": today, "days_on_market": 0,
        })
    return out


def same_house(a, b):
    """Two entries with the same street and postcode: one home, or neighbours?
    Agents rarely give house numbers, so the words alone can't say. Two adverts from one agent are
    two homes unless price, beds and pin all match. Two agents may share one home, at a similar price."""
    if a.get("is_probate") or b.get("is_probate"):
        return True
    x, y = a.get("price") or 0, b.get("price") or 0
    if a.get("beds") and b.get("beds") and a["beds"] != b["beds"]:
        return False
    pins = all(p.get("pinned") and p.get("lat") is not None for p in (a, b))
    gap = _metres((a["lat"], a["lng"]), (b["lat"], b["lng"])) if pins else None
    sa, sb = a.get("source") or {}, b.get("source") or {}
    if (sa.get("agent") or sa.get("name")) == (sb.get("agent") or sb.get("name")):
        return sa.get("url") == sb.get("url") or (x == y and (gap is None or gap < 5))
    return (not x or not y or abs(x - y) <= 0.10 * max(x, y)) and (gap is None or gap < 60)


def _combine(*lists):
    seen = {}
    for lst in lists:
        for p in (lst or []):
            seen[p["id"]] = p
    # collapse the same physical property to its best-scored entry
    out = {}
    for p in sorted(seen.values(), key=lambda x: -x.get("score", 0)):
        key = re.sub(r"[^a-z0-9]", "", (p.get("address", "") + "|" + p.get("postcode", "")).lower()) or "id:" + p["id"]
        kept = out.setdefault(key, [])
        if not any(same_house(p, k) for k in kept):
            kept.append(p)
    return sorted((p for v in out.values() for p in v), key=lambda x: -x.get("score", 0))


# ===========================================================================
# PRECISE LOCATION (OS Open UPRN, optional local file)
# Postcode-centroid geocoding often lands in the wrong ENCLOSING parcel, which is
# the single biggest plot/footprint accuracy bug. When we can resolve a property's
# UPRN (from its EPC certificate or a portal feed) to a precise coordinate, we snap
# the property onto it so parcel_for matches its OWN plot. Absent file -> no-op:
# everything falls back to centroid geocoding exactly as before.
# ===========================================================================
_UPRN = None


def _load_uprn():
    """Optional OS Open UPRN file: {uprn: [lat, lng]} (built by make_uprn.py, uploaded
    like the other local bulk files). Absent -> {} and the tool degrades gracefully."""
    global _UPRN
    if _UPRN is not None:
        return _UPRN
    try:
        with gzip.open(UPRN_FILE, "rt") as f:
            _UPRN = json.load(f).get("uprns", {})
        print(f"- loaded {len(_UPRN):,} UPRN coordinates for precise location")
    except Exception:
        _UPRN = {}
    return _UPRN


def uprn_coord(uprn):
    """Precise (lat, lng) for a UPRN, or None if unknown / no local file."""
    if not uprn:
        return None
    v = _load_uprn().get(str(uprn))
    if isinstance(v, (list, tuple)) and len(v) == 2:
        return (v[0], v[1])
    return None


_NEAR = {}
# Agents whose pins are always on the house: for them a pin near the postcode's centre is fine too.
PIN_EXACT_AGENTS = {"Andrew Lodge"}


def _address_grid(cell=0.001):
    """Every address point, indexed by small squares so a lookup is instant."""
    if not _NEAR:
        for la, lo in _load_uprn().values():
            _NEAR.setdefault((math.floor(la / cell), math.floor(lo / cell)), []).append((la, lo))
    return _NEAR


def _metres(a, b):
    return math.hypot((a[0] - b[0]) * 111320, (a[1] - b[1]) * 111320 * math.cos(math.radians(a[0])))


def pin_on_house(lat, lng, centre, agent=""):
    """Is an agent's map pin exactly on a real address (within 2 m)?

    A postcode's centre point also sits on an address, just not this home's, so a pin near it
    (or one we can't check, because the agent withholds the postcode) proves nothing.
    Measured Dec 2026 against acreages the agents state: the plot under such a pin was right for
    11 of 12 homes, and for 6 of 13 without it."""
    if lat is None:
        return False
    if agent not in PIN_EXACT_AGENTS and (not centre or _metres((lat, lng), centre) < 12):
        return False
    i, j = math.floor(lat / 0.001), math.floor(lng / 0.001)
    pts = _address_grid()
    return any(_metres((lat, lng), q) < 2 for a in (-1, 0, 1) for b in (-1, 0, 1) for q in pts.get((i + a, j + b), ()))


def _apply_precise_location(p, uprn):
    """Snap a property onto its precise UPRN coordinate and mark it precise, so the
    plot/footprint match is trusted rather than flagged approximate. Re-centres the
    distance-from-home, aerial thumb and Street View link. Returns True if it snapped."""
    ll = uprn_coord(uprn)
    if not ll:
        return False
    lat, lng = ll
    p["lat"], p["lng"] = lat, lng
    p["precise_location"] = True
    p["dist_mi"] = round(_haversine_mi(HOME, (lat, lng)), 1)
    media = p.get("media")
    if isinstance(media, dict):
        media["thumb_url"] = _aerial_thumb(lat, lng)
    if p.get("streetview_url"):
        p["streetview_url"] = _streetview_url(lat, lng)
    return True


def _listing_want_type(portal_type, epc_built_form):
    """Comparable property type for the local Price Paid file. EPC built form is
    authoritative and wins when present; otherwise fall back to the portal label.
    Bungalow / cottage / land stay UNCONSTRAINED (None) - Price Paid has no bungalow
    class, so forcing a type there would wrongly starve the comp pool."""
    bf = str(epc_built_form or "").lower()
    if bf:
        if "detached" in bf and "semi" not in bf:
            return "detached"
        if "semi" in bf:
            return "semi"
        if "terrace" in bf:
            return "terraced"
    t = (portal_type or "").lower()
    if "detached" in t:
        return "detached"
    return None


def _epc_lookup_tier(p):
    """How likely a live EPC lookup is to land the RIGHT certificate, so the limited
    live-EPC budget is spent best-first:
      0 = has a house number  -> exact postcode+number match possible (best)
      1 = has a name/street    -> may match by name
      2 = nothing usable       -> a bare/empty address; a live call can't identify the
                                  dwelling, so we skip it (comps still run without EPC)."""
    addr_line = (p.get("street") or (p.get("address") or "").split(",")[0]).strip()
    if re.search(r"\b\d+[A-Za-z]?\b", addr_line):
        return 0
    return 1 if re.search(r"[A-Za-z]{3,}", addr_line) else 2


def enrich_listings(conn, props, budget):
    """Give public for-sale listings the SAME comps + EPC evidence probate leads get,
    so both stocks compete under one scoring lens (compare-to-home floor area, and
    value-vs-comparables rather than raw cheapness). Comps come from the local Price
    Paid file (free, never blocked); the subject EPC is a live call, budget-capped and
    circuit-broken. Best-effort and safe: a numberless listing that can't be matched to
    a certificate simply gets comps without a floor area - never a neighbour's cert.
    Writes the same keys the frontend already renders for probate leads.

    Budget discipline: NUMBERED listings are served first (they can make an exact
    match), and a listing with nothing to match on skips the live call entirely - so
    the limited EPC budget is never burned on lookups that can't land."""
    enriched = valued = skipped = 0
    for p in sorted(props, key=_epc_lookup_tier):   # numbered first, nameless last
        pc = (p.get("postcode") or "").strip()
        if not pc:
            continue
        addr_line = (p.get("street") or (p.get("address") or "").split(",")[0]).strip()
        paon_m = re.search(r"\b(\d+[A-Za-z]?)\b", addr_line)
        paon = paon_m.group(1) if paon_m else ""
        if _epc_lookup_tier(p) == 2:
            # no house number and no name to match on - a live EPC search can't identify
            # this dwelling, so don't spend a budget slot on it. Comps still run below.
            epc, skipped = {}, skipped + 1
        else:
            epc = subject_epc(conn, pc, paon, addr_line, budget=budget) or {}
        # snap onto the precise UPRN coordinate if we have one (EPC cert or portal feed),
        # so the plot/footprint match is this dwelling's own, not the enclosing parcel
        # An EPC matched on street alone can be a neighbour's, so it only counts when the listing
        # gives a house number. The agent's own wording and map pin come first.
        clean = _FOR_SALE_RE.sub("", p.get("address") or "")
        own_epc = bool(_HOUSE_NO_RE.search(clean))
        if not own_epc:
            epc = {}
        _apply_precise_location(p, epc.get("uprn") or (p.get("source") or {}).get("uprn"))
        fa = epc.get("floor_area_m2")
        kind = dwelling_kind(p.get("property_type") or "", p.get("description_raw") or "")
        if not kind and own_epc:
            kind = _listing_want_type(None, epc.get("built_form"))
        street = re.sub(r"^\d+[A-Za-z]?\s+", "", clean.split(",")[0].strip())
        size = (fa if own_epc else None) or p.get("agent_floor_m2")
        ctx = value_from_similar(pc, street, kind, p.get("beds") or 0, size, paon)
        comps = ctx.get("comps")
        for key in ("est_low", "est_mid", "est_high", "est_basis", "est_n", "est_basis_type",
                    "est_matched_on", "local_comps"):
            p.pop(key, None)
        if size or fa:
            p["floor_area_m2"] = size or fa
        if epc.get("built_form"):
            p["built_form"] = epc["built_form"]
        if epc.get("rating"):
            p["epc_rating"] = epc["rating"]
        if epc.get("uprn"):
            p["uprn"] = epc["uprn"]
        if fa or epc.get("built_form"):
            enriched += 1
        if ctx.get("est_mid"):
            p["est_low"] = ctx.get("est_low")
            p["est_mid"] = ctx.get("est_mid")
            p["est_high"] = ctx.get("est_high")
            p["est_basis"] = ctx.get("basis", "")
            p["est_n"] = ctx.get("n_comps")
            p["est_basis_type"] = ctx.get("basis_type", "")
            p["est_matched_on"] = ctx.get("matched_on")
            p["local_comps"] = (comps or [])[:6]
            valued += 1
    print(f"- listings enriched: {valued} with a comp estimate, {enriched} with EPC "
          f"(EPC budget left {budget[0]}/{LISTING_EPC_CAP}; "
          f"{skipped} numberless skipped to save the budget)")
    return props


_KIND_NOUN = r"(?:\w+\s+){0,3}?(?:house|home|bungalow|cottage|property|residence|villa)"
_KIND_RES = [
    ("flat", re.compile(r"\b(?:flat|apartment|maisonette|penthouse|studio)\b", re.I)),
    ("semi", re.compile(r"\bsemi[\s-]*detached\b", re.I)),          # before bungalow: a semi-detached bungalow is a semi
    ("terrace", re.compile(r"\bterraced?\b|\btown\s?house\b", re.I)),
    ("bungalow", re.compile(r"\b(?:bungalow|chalet)\b", re.I)),
    ("detached", re.compile(r"\bdetached\b", re.I)),
]
_KIND_DESC_RES = [
    ("flat", re.compile(r"\b(?:apartment|maisonette|(?:ground|first|second|top) floor flat)\b", re.I)),
    ("semi", re.compile(r"\bsemi[\s-]*detached\s+" + _KIND_NOUN, re.I)),
    ("terrace", re.compile(r"\b(?:mid|end)[\s-]*(?:of[\s-]*)?terraced?\b|\bterraced\s+" + _KIND_NOUN, re.I)),
    ("bungalow", re.compile(r"\bbungalow\b", re.I)),
    ("detached", re.compile(r"\bdetached\s+" + _KIND_NOUN, re.I)),
]


def dwelling_kind(label, desc=""):
    """'detached' / 'semi' / 'terrace' / 'bungalow' / 'flat', or None if nobody says.
    The heading or type label decides; the description only helps when they are silent, and
    needs a whole phrase so "detached garage" can't make a terrace a detached house."""
    for kind, rx in _KIND_RES:
        if rx.search(label or ""):
            return kind
    for kind, rx in _KIND_DESC_RES:
        if rx.search((desc or "")[:300]):
            return kind
    return None


def full_postcode_for(address, outward):
    """"17 Frensham Road, Lower Bourne, Farnham, GU9" -> its full postcode, from past sales
    of that same numbered house. Only when exactly one postcode fits; otherwise ''."""
    m = re.match(r"\s*(\d+[A-Za-z]?)\s+([^,]+)", address or "")
    if not m or not outward:
        return ""
    num, street = m.group(1).upper(), _norm_addr(m.group(2))
    hits = {r["pc"] for r in _sales_by_district().get(outward.upper(), [])
            if r["n"] == num and _norm_addr(r.get("s")) == street}
    return hits.pop() if len(hits) == 1 else ""


STREET_SPREAD_KM = 1.0                   # a longer road than this can't stand in for one home


def street_postcodes(p):
    """Every postcode on the home's street, from past sales, for a home given only as 'North Avenue, GU9'."""
    outward, street = (p.get("postcode") or "").strip().upper(), _norm_addr(re.sub(r"^\s*\d+[A-Za-z]?\s+", "", (p.get("address") or "").split(",")[0]))
    return sorted({r["pc"] for r in _sales_by_district().get(outward, []) if street and _norm_addr(r.get("s")) == street})


def street_spot(pcs, coords):
    """The middle of a street, if the street is short enough for that to mean something."""
    at = [coords[pc] for pc in pcs if coords.get(pc)]
    if not at or max(_metres(a, b) for a in at for b in at) > STREET_SPREAD_KM * 1000:
        return None
    return sum(a[0] for a in at) / len(at), sum(a[1] for a in at) / len(at)


_STREETS: dict = {}


def street_of(postcode):
    """The street a full postcode sits on, from past sales; '' unless nearly all of them agree."""
    if postcode not in _STREETS:
        n = Counter(_s for r in _sales_by_district().get((postcode or "").split(" ")[0], []) if r["pc"] == postcode and (_s := (r.get("s") or "").strip()))
        top = n.most_common(1)
        _STREETS[postcode] = top[0][0].title().replace("'S", "'s") if top and top[0][1] >= 3 and top[0][1] >= 0.8 * sum(n.values()) else ""
    return _STREETS[postcode]


# Homes only older buyers may live in. The wording is taken from real adverts, Dec 2026.
_AGED_RE = re.compile(r"\bover[- ]?(?:the )?(?:age of )?[\u2018']?(?:55|60)[\u2019']?s\b|\bover[- ](?:the age of )?(?:55|60)[- ](?:only|development|complex|scheme|community)"
                      r"|\b(?:aged|age of) (?:over )?(?:55|60)\b|\b(?:55|60)(?:\s?\+| (?:years )?(?:and|or) over| plus\b)"
                      r"|retirement (?:bungalow|property|home|development|village|flat|apartment|complex|living)", re.I)
_LEFTOVER_RE = re.compile(r'";(?:i:\d+;)?s:\d+:"')     # one agent's page carries raw database text
_TOWN_ONLY = {"farnham", "godalming", "haslemere", "hindhead", "bordon", "alton", "guildford"}


UNAVAILABLE = {"Withdrawn", "Sold", "Sold STC", "Sale Agreed", "Let Agreed", "To Let"}


def agent_to_property(rec):
    """Map a fetch_agents.py record ({address,postcode,price,type,link,...}) into the
    property shape the engine scores, so agent-website listings run through the SAME
    geocode -> gate -> enrich -> score pipeline as everything else (one lens).
    Returns None if there's nothing usable."""
    # decode HTML entities the scrapers leave behind ("St John&#39;s", "Oak &amp; Elm")
    addr = html.unescape((rec.get("address") or "").strip())
    # strip a trailing "<sep> Agent Name" the fetcher's generic rule couldn't catch (a
    # bare agency name with no "Estate Agents" keyword, e.g. "... GU9 7AB - Curchods")
    _src = (rec.get("source") or "").strip()
    if _src:
        addr = re.sub(r"\s*[|\-–—]\s*" + re.escape(_src) + r"\s*$", "", addr, flags=re.I).strip(" ,|-–—")
    postcode = (rec.get("postcode") or "").strip().upper()
    if not addr and not postcode:
        return None
    # drop non-property pages the crawler sometimes grabs (listing indexes, archives,
    # search-result shells) - these have a title but describe no actual home
    _al = addr.lower()
    if (_al in ("property", "properties", "for sale", "search results")
            or "archive" in _al or "search result" in _al or "page not found" in _al):
        return None
    if _outward_only(postcode):
        postcode = full_postcode_for(_FOR_SALE_RE.sub("", addr), postcode) or postcode
    if addr.split(",")[0].strip().lower() in _TOWN_ONLY and street_of(postcode):
        addr = f"{street_of(postcode)}, {addr}"         # the agent leaves the street out; its postcode has only one
    link = rec.get("link") or ""
    price = int(rec.get("price") or 0)
    t = html.unescape((rec.get("type") or "")).lower()
    ptype = ("land" if ("land" in t or "plot" in t) else
             "barn" if "barn" in t else
             "bungalow" if "bungalow" in t else
             "cottage" if "cottage" in t else
             "farm" if "farm" in t else
             "detached" if ("detached" in t and "semi" not in t) else
             "flat" if ("flat" in t or "apartment" in t or "maisonette" in t) else
             "semi" if "semi" in t else
             "terrace" if "terrac" in t else
             "house" if ("house" in t or "home" in t or "residence" in t or "property" in t) else
             "house")   # unrecognised/junk types (webpage, realestatelisting, development) -> house
    # A stated type beats the catch-all "house", so semis, terraces, flats and bungalows are
    # caught by the type gate and valued against the right sales.
    kind = dwelling_kind(" ".join((rec.get("type") or "", addr)), html.unescape(str(rec.get("desc") or "")))
    if kind and ptype not in ("land", "barn", "farm"):
        ptype = kind
    # Garages and strips of land turn up in the agents' "for sale" lists: not homes.
    if not rec.get("beds") and (0 < price < 150_000 or "garage" in t or "parking" in t):
        return None
    facts = rec.get("facts") or {}
    pid = "ag_" + hashlib.sha1((link or (addr + postcode)).lower().encode()).hexdigest()[:10]
    reductions = 1 if rec.get("price_reduced") else 0
    # Distinguish a deliberately-unpriced listing (price on application) from a real
    # figure. Without this a POA listing shows as "£0" and reads as broken.
    price_poa = (not price) and (str(rec.get("price_qualifier") or "").upper() == "POA")
    return {
        "id": pid, "address": addr or postcode, "postcode": postcode,
        "street": addr.split(",")[0].strip() if addr else "",
        "lat": rec.get("lat"), "lng": rec.get("lng"), "pinned": rec.get("lat") is not None, "agent_floor_m2": rec.get("floor_m2"),
        "plot_stated": facts.get("plot_m2"), "tenure": facts.get("tenure"), "built": facts.get("built"),
        "watch": facts.get("watch") or [], "plus": facts.get("plus") or [],
        "said": {k: _LEFTOVER_RE.sub(". ", v) if isinstance(v, str) else v for k, v in (facts.get("said") or {}).items()},
        "aged": bool(_AGED_RE.search(f"{rec.get('desc') or ''} {facts.get('said') or ''}")),
        "facts_read": bool(facts),
        "property_type": ptype, "beds": int(rec.get("beds") or 0), "price": price,
        "price_poa": price_poa,
        "status": "live", "streetview_url": "",
        "source": {"portal": "agent", "name": rec.get("source") or "Local agent",
                   "url": link, "agent": rec.get("source") or "", "uprn": ""},
        "source_label": "AGENT",
        # photo_url = the real listing photo (og:image / JSON-LD) when the scraper found
        # one; kept separate from thumb_url, which is later overwritten with an aerial tile.
        "media": {"photo_count": 1 if rec.get("image") else 0, "has_floorplan": False,
                  "thumb_url": "", "photo_url": rec.get("image") or "", "photos": rec.get("images") or []},
        "description_raw": html.unescape(str(rec.get("desc") or ""))[:600],
        "enrichment": {"market": {"reductions": reductions,
                                  "is_reduced": bool(rec.get("price_reduced")),
                                  "status": rec.get("status") or ("Listed" if rec.get("read_ok") else None),
                                  "dom": None,
                                  "added_date": rec.get("first_seen")}},
        "comps": [],
    }


def fetch_agent_leads():
    """Local estate-agent website listings via fetch_agents.py, converted to the
    engine's property shape. Fully guarded: any import/fetch failure returns [] so an
    agent site can never break the nightly run (fetch_agents has its own robots +
    crawl-delay + per-domain circuit-breaker)."""
    if not AGENTS_ENABLED or USE_MOCK:
        return []
    try:
        from fetch_agents import fetch_agent_listings
        raw = fetch_agent_listings() or []
    except Exception as e:
        print(f"- agent fetcher unavailable/failed: {e}")
        return []
    out = [p for p in (agent_to_property(r) for r in raw) if p]
    print(f"- {len(out)} agent-website listing(s) from {len({p['source'].get('name') for p in out})} agent(s)")
    return out


def fetch_rightmove_leads_safe():
    """All on-market listings via Rightmove (Firecrawl), converted to the engine's shape.
    Guarded: any failure returns [] so it can never break the run. Needs FIRECRAWL_API_KEY;
    returns [] (and prints) when the key is absent. Off unless PS_RIGHTMOVE=1."""
    if not RIGHTMOVE_ENABLED:
        print("- Rightmove is switched off (set PS_RIGHTMOVE=1 to use it)")
        return []
    try:
        from fetch_rightmove import fetch_rightmove_leads
        return fetch_rightmove_leads() or []
    except Exception as e:
        print(f"- Rightmove fetcher unavailable/failed: {e}")
        return []


# The portals write agents' names their own way; use Scout's, so their homes group together.
_ALERT_AGENTS = {"bourne estate agents": "Bourne", "seymours estate agents": "Seymours (Godalming)", "winkworth": "Winkworth (Farnham)",
                 "strutt & parker": "Strutt & Parker (Farnham)", "purplebricks": "Purplebricks (online / ex-Strike)"}


def _alert_agent(name):
    """Scout's own name for an agent, however the portal writes it."""
    if name.lower() in _ALERT_AGENTS:
        return _ALERT_AGENTS[name.lower()]
    bare = lambda n: re.sub(r"\b(estate agents?|property|limited|ltd)\b|\(.*?\)|\binc\b.*|[^a-z& ]", "", n.lower()).strip()
    if not _ALERT_KNOWN:
        try:
            _ALERT_KNOWN.update({bare(x["source"]): x["source"] for x in json.loads(Path(__file__).with_name("agent_listings.json").read_text())})
        except (OSError, ValueError, KeyError):
            _ALERT_KNOWN[""] = ""
    return _ALERT_KNOWN.get(bare(name)) or name


_ALERT_KNOWN: dict = {}


def alert_to_property(h):
    """A home from a Rightmove or Zoopla alert email (fetch_alerts.py) in the shape the engine scores."""
    portal = "Zoopla" if str(h.get("id", "")).startswith("z") else "Rightmove"
    name = h.get("agent") or f"Agent on {portal}"
    p = agent_to_property({
        "address": h.get("address"), "postcode": h.get("postcode"), "price": h.get("price"), "beds": h.get("beds"),
        "type": h.get("type"), "link": h.get("link"), "image": h.get("photo"), "price_reduced": h.get("reduced"),
        "price_qualifier": h.get("price_qualifier"), "first_seen": h.get("first_seen"), "status": "Listed",
        "source": _alert_agent(name)})
    if p:
        p["source"]["portal"], p["source_label"] = "alert", f"{portal.upper()} ALERT"
        p["source"]["seen"] = h.get("seen")
    return p


def fetch_alert_leads():
    """Homes from the portals' own alert emails. Guarded: a failure can never break the run."""
    if USE_MOCK:
        return []
    try:
        from fetch_alerts import fetch_alert_listings
        homes = fetch_alert_listings()
        out = [p for p in (alert_to_property(h) for h in homes if h["id"][0] != "z") if p]
        out += drop_known_alerts([p for p in (alert_to_property(h) for h in homes if h["id"][0] == "z") if p], out)
    except Exception as e:
        print(f"- Property alerts unavailable: {type(e).__name__}")
        return []
    print(f"- {len(out)} home(s) from property alerts")
    return out


def drop_known_alerts(alerts, others):
    """Leave out alert homes Scout already has from the agent's own site, which says far more.
    Same street, bedrooms and district, and either the same price or the same agent within 15%
    (an alert is a snapshot, so the price may have moved since)."""
    def key(p):
        st = re.sub(r"[^a-z ]", "", (p.get("address") or "").split(",")[0].lower())
        return " ".join(st.split()), p.get("beds"), (p.get("postcode") or "").split(" ")[0].upper()
    known = {}
    for p in others:
        known.setdefault(key(p), []).append(p)

    def same(a, b):
        x, y = a.get("price") or 0, b.get("price") or 0
        ours = a["source"].get("agent") == (b.get("source") or {}).get("agent")
        if not ours and ((b.get("enrichment") or {}).get("market") or {}).get("status") in UNAVAILABLE:
            return False                      # another agent's sold home at the same price is a neighbour
        return x == y or (ours and abs(x - y) <= 0.15 * max(x, y))
    return [a for a in alerts if not any(same(a, b) for b in known.get(key(a), []))]


def _source_rank(p):
    # richest-first so dedup keeps the best copy: Rightmove (real coords/type/status/photos)
    # > agent website > Homedata/other.
    return {"rightmove": 0, "agent": 1}.get((p.get("source") or {}).get("portal"), 2)


def _dedup_sources(props):
    """Same house can arrive from Homedata, an agent site AND Rightmove. Keep one copy per
    (price, beds, street-start, outward-postcode), preferring the richest source."""
    best = {}
    order = []
    for p in sorted(props, key=_source_rank):
        st = (p.get("street") or (p.get("address") or "").split(",")[0] or "").lower()
        st = " ".join(re.sub(r"[^a-z0-9 ]", "", st).split()[:2])
        pc = (p.get("postcode") or "").upper().split()[0] if p.get("postcode") else ""
        sig = (p.get("price"), p.get("beds"), st, pc)
        if st and sig not in best:          # only dedup when we have a street to key on
            best[sig] = p
            order.append(p)
        elif not st:
            order.append(p)                 # no street -> can't match, keep it
    return order


def main():
    print("PropertyScout run starting" + ("  [MOCK]" if USE_MOCK else "  [LIVE]"))
    print(f"- keys visible to this run: HOMEDATA={'yes' if HOMEDATA_API_KEY else 'MISSING'}"
          f" | EPC={'yes' if EPC_API_KEY else 'MISSING'}"
          + (f" (len {len(EPC_API_KEY)})" if EPC_API_KEY else ""))
    conn = db_connect()
    # purge any sample/mock records that leaked in before the API key was set
    purged = conn.total_changes
    conn.execute("DELETE FROM properties WHERE id LIKE 'hd\\_%' ESCAPE '\\'")
    conn.execute("DELETE FROM price_history WHERE id LIKE 'hd\\_%' ESCAPE '\\'")
    conn.execute("DELETE FROM geocache WHERE postcode IN ('GU10 4AH','GU35 8PN')")
    conn.commit()
    if conn.total_changes - purged:
        print(f"- purged {conn.total_changes - purged} stale sample record(s)")

    auctions = fetch_auction_lots(conn)
    print(f"- {len(auctions)} auction lot(s) within {AUCTION_RADIUS_MI} mi of home")

    probate = fetch_probate_leads(conn)
    print(f"- {len(probate)} probate lead(s) within {PROBATE_RADIUS_MI} mi of {PROBATE_LOCATION}")

    agent_leads = fetch_agent_leads()
    rightmove_leads = fetch_rightmove_leads_safe()
    alert_leads = fetch_alert_leads()

    rows = fetch_listings(conn)
    print(f"- {len(rows)} Homedata listing(s) fetched")

    props = []
    for row in rows:
        p = listing_to_property(row)
        if p:
            props.append(p)
    props.extend(agent_leads)       # agent-website listings run through the same pipeline
    props.extend(rightmove_leads)   # Rightmove/Firecrawl: complete on-market coverage
    new_alerts = drop_known_alerts(alert_leads, props)
    if alert_leads:
        print(f"- Property alerts: {len(new_alerts)} new to Scout, {len(alert_leads) - len(new_alerts)} already known")
    before = len(props)
    props = _dedup_sources(props) + new_alerts
    print(f"- {len(props)} listing(s) to process "
          f"({before - len(agent_leads) - len(rightmove_leads)} Homedata + {len(agent_leads)} agent "
          f"+ {len(rightmove_leads)} Rightmove; {before - len(props)} cross-source dupes removed)")

    if not props:
        print("  !! 0 listings from any source (Homedata quota + no agent leads).")
        saved = recover_from_db(conn)
        combined = _combine(saved, auctions, probate)
        if combined:
            _publish(combined, conn)
            print(f"  !! Republished {len(saved)} cached + {len(auctions)} auction lot(s).")
        else:
            print("  !! No cached data to fall back to; leaving existing file untouched.")
        conn.close(); return

    # map pins from postcodes (free)
    seed_geocache_from_properties(conn)
    cache = load_geocache(conn)
    need = sorted({p["postcode"] for p in props if p["postcode"] and (p.get("lat") is None or p.get("pinned"))
                   and p["postcode"] not in cache})
    # portal alerts give a street but no postcode: find the street itself, not the middle of the district
    on_street = {p["id"]: street_postcodes(p) for p in props if p.get("lat") is None and _outward_only(p.get("postcode"))}
    need = sorted({*need, *(pc for pcs in on_street.values() for pc in pcs if pc not in cache)})
    fresh = geocode(need) if need else {}
    save_geocache(conn, fresh)
    coords = {**cache, **fresh}
    for p in props:
        if p.get("pinned"):
            # The agent's own map pin puts the home on its street. Drop it if it's nowhere near
            # the postcode (a pin left on the agent's office, or on the middle of the town).
            at = None if _outward_only(p["postcode"]) else coords.get(p["postcode"])
            if at and _haversine_mi(at, (p["lat"], p["lng"])) > 0.75:
                p["lat"], p["lng"], p["pinned"] = at[0], at[1], False
            else:
                p["pin_on_house"] = pin_on_house(p["lat"], p["lng"], at, (p.get("source") or {}).get("agent"))
        if p.get("lat") is not None:
            continue                      # Rightmove gives precise coords -- never overwrite
        spot = street_spot(on_street.get(p["id"]) or [], coords)
        p["street_located"] = bool(spot)
        ll = spot or coords.get(p["postcode"]) or _MOCK_COORDS.get(p["postcode"])
        if ll:
            p["lat"], p["lng"] = ll
    have = sum(1 for p in props if p["lat"] is not None)
    print(f"- coords {have}/{len(props)} (cached {len(cache)}, fresh {len(fresh)})")

    # keep what falls inside the hand-drawn target patch, plus outward-only leads whose
    # district is the home patch (their centroid can miss the fine polygon -- flag approx)
    inside = []
    for p in props:
        if not _area_ok(p["lat"], p["lng"], None if p.get("pinned") else p.get("postcode")):
            continue
        # An outward-only postcode is placed at the DISTRICT CENTROID, so the location is
        # approximate whether or not that centroid happens to fall inside the polygon.
        # Flag it so the parcel/plot lookup is skipped (a 50 m2 parcel at the centroid was
        # binning every Andrew Lodge listing via the plot-size gate).
        # A map pin from the agent is not a guess, so those homes get a true distance.
        if _outward_only(p.get("postcode")) and not p.get("pinned"):
            p["approx_location"] = not p.get("street_located")
            fl = p.setdefault("flags", [])
            if "approx-location" not in fl:
                fl.append("approx-location")
        p["dist_mi"] = round(_haversine_mi(HOME, (p["lat"], p["lng"])), 1)
        p["media"]["thumb_url"] = _aerial_thumb(p["lat"], p["lng"])
        inside.append(p)
    props = inside
    print(f"- {len(props)} inside target area")

    # same lens as probate: comps + subject EPC over the public listings, so both
    # stocks are scored on the same evidence (compare-to-home, value-vs-comparables)
    enrich_listings(conn, props, [LISTING_EPC_CAP])

    # score everything cheaply
    for p in props:
        p["enrichment"].update(_plot_for(p))
        score_property(p)
    props.sort(key=lambda x: -x["score"])

    # spend credits only on the top shortlist that has a uprn (paid reveal flow)
    enriched = 0
    for p in props:
        if enriched >= ENRICH_TOP_N:
            break
        uprn = p["source"].get("uprn")
        if not uprn:
            continue
        extra = enrich_property(uprn)
        p["comps"] = extra.pop("comps", []) or p["comps"]
        p["enrichment"].update(extra)
        score_property(p)
        enriched += 1
    print(f"- enriched {enriched} (uprn needed; free tier withholds it)")

    props.sort(key=lambda x: -x["score"])
    for p in props:
        p["flags"] = detect_flags(p)
        build_reasons(p)
        upsert(conn, p)

    print("- top results:")
    for p in props[:15]:
        m = p["enrichment"].get("market") or {}
        tag = f"{m.get('reductions',0)}red {m.get('dom',0)}d"
        print(f"   {p['score']:>3}  GBP{p['price']:>7,}  {p['address'][:34]:34}  {p['property_type'][:9]:9} {tag}")

    if not props:
        saved = recover_from_db(conn)
        combined = _combine(saved, auctions, probate)
        if combined:
            _publish(combined, conn)
            print(f"  !! 0 fresh after filtering - republished {len(saved)} cached + {len(auctions)} auction.")
        else:
            print("  !! 0 properties and no cache - leaving existing file untouched.")
        conn.close(); return
    final = _combine(props, auctions, probate)
    _publish(final, conn)
    print(f"- published {len(props)} listings + {len(auctions)} auction + {len(probate)} probate = {len(final)} total")
    conn.close()


def _plot_for(p):
    return {"plot": _MOCK_PLOT.get(p["postcode"], {})}


# ===========================================================================
# MOCK DATA
# ===========================================================================
def _mock_listings():
    return [
        {"id": "hd_0001", "street": "Beech Hill Road", "postcode": "GU10 4AH",
         "property_uprn": "100061234567", "latest_price": 649000, "bedrooms": 3,
         "property_type": "Detached Bungalow", "latest_status": "Reduced",
         "days_on_market": 61, "times_reduced": 2, "is_reduced": True,
         "agent_name": "Smiths Estates", "added_date": "2026-04-20"},
        {"id": "hd_0002", "street": "School Lane", "postcode": "GU35 8PN",
         "property_uprn": "100061234890", "latest_price": 795000, "bedrooms": 3,
         "property_type": "Detached", "latest_status": "Reduced",
         "days_on_market": 104, "times_reduced": 3, "is_reduced": True,
         "agent_name": "Rural Property Co", "added_date": "2026-03-08"},
    ]


_MOCK_EPC = {
    "100061234567": {"floor_area_m2": 110, "rating": "E", "age_band": "1950-1966"},
    "100061234890": {"floor_area_m2": 95, "rating": "F", "age_band": "before 1900"},
}
_MOCK_COMPS = {
    "100061234567": [{"price": 790000, "date": "2025-11", "m2": 118, "renovated": True},
                     {"price": 835000, "date": "2025-09", "m2": 132, "renovated": True}],
    "100061234890": [{"price": 1050000, "date": "2025-08", "m2": 160, "renovated": True},
                     {"price": 980000, "date": "2025-10", "m2": 145, "renovated": True}],
}
_MOCK_COORDS = {"GU10 4AH": (51.196, -0.847), "GU35 8PN": (51.115, -0.830)}
_MOCK_PLOT = {
    "GU10 4AH": {"area_acres": 0.45, "source": "inspire"},
    "GU35 8PN": {"area_acres": 1.2, "source": "inspire"},
}

if __name__ == "__main__":
    main()
