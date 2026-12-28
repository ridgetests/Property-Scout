#!/usr/bin/env python3
"""Keep the free public records up to date. Runs before each night's Scout, and asks each source only
when its own copy is old. If a source is down or looks wrong, last time's copy stays.

  price_paid_region.json.gz   sold prices (HM Land Registry Price Paid, monthly)
  flood_region.gz             surface water risk (Environment Agency, every 90 days)
  private/planning.json.gz    refusals, approvals and tree work near Weydon (PlanIt, every 14 days). It goes by
                              address, so like the certificates it lives in the Actions cache, not the repo
  council_news.json           signs that a council is selling something near Weydon (every 7 days)

  python refresh_public.py [prices flood planning council] [--now]
"""
from __future__ import annotations

import csv
import datetime
import gzip
import html
import io
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "public_state.json"
UA = "PropertyScout/1.0 (personal, non-commercial home search; one small request at a time)"
WEYDON = (51.2020, -0.8144)                       # keep in step with run.py
EVERY = {"prices": 7, "flood": 90, "planning": 14, "council": 7}      # days


def get(url, tries=3, wait=90, **kw):
    """One polite request. Asked to slow down, it waits, twice at most, then gives up."""
    import requests
    for go in range(tries):
        r = requests.get(url, headers={"User-Agent": UA}, timeout=120, **kw)
        if r.status_code != 429 or go == tries - 1:
            break
        after = r.headers.get("Retry-After") or ""
        time.sleep(min(240, int(after) + 5 if after.isdigit() else wait * (go + 1)))
    if not r.ok:
        raise ValueError(f"{r.status_code} from {url.split('/')[2]}: {re.sub(chr(10), ' ', r.text)[:300]}")
    return r


def save(name, data):
    (ROOT / name).parent.mkdir(exist_ok=True)
    raw = data if isinstance(data, bytes) else json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()
    with open(ROOT / name, "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as g:      # same data, same file
        g.write(raw)


# ---- sold prices ----
PRICES = "https://price-paid-data.publicdata.landregistry.gov.uk/pp-{}.csv"
KIND = {"D": "detached", "S": "semi", "T": "terraced", "F": "flat"}


def read_sales(lines, districts):
    """Land Registry's yearly file down to our postcodes, in the shape Scout stores."""
    out = []
    for r in csv.reader(lines):
        if len(r) < 15 or r[3].split(" ")[0] not in districts or r[4] not in KIND or not r[1].isdigit():
            continue
        if r[14] != "A":                          # B: repossessions, bulk buys and other sales that aren't a market price
            continue
        out.append({"pc": r[3], "p": int(r[1]), "d": r[2][:10], "t": KIND[r[4]], "n": r[7].upper()[:14].strip(), "s": r[9].upper()})
    return out


def prices(state, today):
    import requests
    with gzip.open(ROOT / "price_paid_region.json.gz", "rt") as f:
        now = json.load(f)
    head = requests.head(PRICES.format(today.year), headers={"User-Agent": UA}, timeout=60)
    stamp = head.headers.get("Last-Modified")
    if head.ok and stamp and stamp == state.get("prices_stamp"):
        return "nothing new"
    years = range(today.year - 2, today.year + 1)      # sales can take many months to be registered
    fresh = []
    for y in years:
        with requests.get(PRICES.format(y), headers={"User-Agent": UA}, timeout=300, stream=True) as r:
            if r.status_code == 404 and y == today.year:
                continue                          # early January: no file for the new year yet
            r.raise_for_status()
            got = read_sales((ln.decode("utf-8", "replace") for ln in r.iter_lines()), set(now["districts"]))
            if y < today.year and len(got) < 0.9 * sum(s["d"][:4] == str(y) for s in now["sales"]):
                raise ValueError(f"only {len(got)} sales for {y}")
            fresh += got
    seen = {s["d"][:4] for s in fresh}
    merged = [s for s in now["sales"] if s["d"][:4] not in seen] + fresh
    merged.sort(key=lambda s: (s["d"], s["pc"], s["n"]))
    if len(merged) < 0.98 * len(now["sales"]):
        raise ValueError(f"{len(merged)} sales, had {len(now['sales'])}")
    save("price_paid_region.json.gz", {**now, "sales": merged})
    state["prices_stamp"] = stamp
    return f"{len(merged):,} sales, newest {merged[-1]['d']} (had {len(now['sales']):,} to {max(s['d'] for s in now['sales'])})"


# ---- surface water ----
FLOOD = "https://environment.data.gov.uk/spatialdata/nafra2-risk-of-flooding-from-surface-water/wms"
BOX = (51.11, 51.25, -0.90, -0.61)                # south, north, west, east: everywhere Scout lists homes
DLAT, DLNG = 0.00003, 0.00005                     # a cell is about 3.4 m square
BANDS = {(0x55, 0x5B, 0x9D): 3, (0x9A, 0x9F, 0xDE): 2, (0xC3, 0xE0, 0xFF): 1, (0xB0, 0xB3, 0xB4): 4}      # high, medium, low, not mapped


def band_of(px):
    r, g, b, a = px
    if a < 100:
        return 0
    c, d = min(((v, abs(r - k[0]) + abs(g - k[1]) + abs(b - k[2])) for k, v in BANDS.items()), key=lambda x: x[1])
    return c if d < 90 else 9                     # an edge blends two bands: take the nearer. 9: a colour we don't know


def flood(state, today):
    from PIL import Image
    s, n, w, e = BOX
    rows, cols, step = round((n - s) / DLAT), round((e - w) / DLNG), 2000
    grid, odd, strange = bytearray(rows * cols), 0, {}
    for r0 in range(0, rows, step):
        for c0 in range(0, cols, step):
            h, wd = min(step, rows - r0), min(step, cols - c0)
            top, left = n - r0 * DLAT, w + c0 * DLNG
            img = get(FLOOD, params={"service": "WMS", "request": "GetMap", "version": "1.3.0", "crs": "EPSG:4326", "layers": "rofsw", "styles": "",
                                     "bbox": f"{top - h * DLAT:.6f},{left:.6f},{top:.6f},{left + wd * DLNG:.6f}", "width": wd, "height": h,
                                     "format": "image/png", "transparent": "true"})
            im = Image.open(io.BytesIO(img.content)).convert("RGBA")
            if im.size != (wd, h):
                raise ValueError(f"asked for {wd}x{h}, got {im.size}")
            data, known = im.tobytes(), {}
            for y in range(h):
                line = data[y * wd * 4:(y + 1) * wd * 4]
                for x in range(wd):
                    px = line[x * 4:x * 4 + 4]
                    if px[3]:
                        v = known.get(px)
                        if v is None:
                            v = known[px] = band_of(px)
                        if v == 9:
                            odd += 1
                            strange[tuple(px)] = strange.get(tuple(px), 0) + 1
                        grid[(r0 + y) * cols + c0 + x] = 0 if v == 9 else v
            time.sleep(12)
    wet = sum(1 for v in grid if 0 < v < 4)
    if not 0.005 < wet / len(grid) < 0.4 or odd > 0.02 * wet:
        raise ValueError(f"{wet} wet cells of {len(grid)}, {odd} in unknown colours: {sorted(strange.items(), key=lambda x: -x[1])[:6]}")
    head = json.dumps({"box": BOX, "dlat": DLAT, "dlng": DLNG, "rows": rows, "cols": cols, "made": today.isoformat(),
                       "source": "Environment Agency Risk of Flooding from Surface Water"}).encode()
    save("flood_region.gz", head + b"\n" + bytes(grid))
    return f"{rows}x{cols} cells, {100 * wet / len(grid):.1f}% at some risk"


# ---- planning ----
PLANNING = "private/planning.json.gz"
PLANIT = "https://www.planit.org.uk/api/applics/json"
KRAD = 4.6


POSTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})\b", re.I)
AROUND = re.compile(r"^(?:(?:the |part |garden |of )*(?:land|site|plot|garden|area|property|premises)\b[^,\d]*?\b(?:at|of|to|rear|front|side|adjacent|adjoining|between|behind|within)\b|(?:to )?the? ?(?:rear|side|front) of|rear of|adjacent to|adj\.? ?(?:to)?|at|of|to|r/o|part of)\s+", re.I)


def address_key(address, postcode):
    """'GU9 8TP|60' for '60, Beldham Road, Farnham, Surrey, GU9 8TP': the way certificates and sales are
    filed. '' when there's no postcode or no house to go by ('Land south of the A31')."""
    from make_epc import _paon
    text = re.sub(r"\s+", " ", address or "").strip()
    m = POSTCODE.search(postcode or "") or POSTCODE.search(text)
    if not m:
        return ""
    for _ in range(4):
        cut = AROUND.sub("", text)
        if cut == text:
            break
        text = cut
    first = text.split(",")[0].strip()
    if not re.match(r"\d", first) and (len(text.split(",")) < 3 or re.search(r"\b(?:road|lane|street|close|avenue|drive|hill|way)$", first, re.I)):
        return ""                                 # only a street
    paon = _paon(re.sub(r"^(\d+[a-z]?),", r"\1", text, flags=re.I))
    return f"{m[1]} {m[2]}|{paon[:14].strip()}".upper() if paon else ""      # Scout's files stop names at 14 letters


def planit(**q):
    out, page = [], 1
    while page < 8:
        time.sleep(25)
        fields = {} if "search" in q else {"select": "name,app_state,app_type,description,decided_date,start_date,location_x,location_y,link,address,postcode"}   # it can't do both
        j = get(PLANIT, params={"lat": WEYDON[0], "lng": WEYDON[1], "krad": KRAD, "pg_sz": 400, "page": page, **fields, **q}).json()
        out += j["records"]
        if not j["records"] or len(out) >= (j.get("total") or 0):
            break
        page += 1
    keep = []
    for a in out:
        try:
            la, lo = round(float(a["location_y"]), 6), round(float(a["location_x"]), 6)
        except (TypeError, ValueError, KeyError):
            continue
        keep.append({"n": a.get("name") or "", "d": (a.get("decided_date") or a.get("start_date") or "")[:10],
                     "k": address_key(a.get("address"), a.get("postcode")),
                     "t": re.sub(r"\s+", " ", a.get("description") or "")[:260], "at": [la, lo], "u": a.get("link") or ""})
    return keep


def tree_zones():
    """East Hampshire's tree orders (Waverley doesn't publish an open copy of its own)."""
    s, n, w, e = 51.150, 51.245, -0.885, -0.745
    out = []
    for kind in ("tree-preservation-zone", "tree"):
        time.sleep(3)
        j = get("https://www.planning.data.gov.uk/entity.json", params={"dataset": kind, "limit": 500, "geometry_relation": "intersects",
                "geometry": f"POLYGON(({w} {s},{e} {s},{e} {n},{w} {n},{w} {s}))"}).json()
        for x in j.get("entities") or []:
            if x.get("end-date"):
                continue
            rings = [[[round(float(b), 6), round(float(a), 6)] for a, b in re.findall(r"(-?[\d.]+) (-?[\d.]+)", part)]
                     for part in re.findall(r"\(([^()]+)\)", x.get("geometry") or "")]
            m = re.search(r"(-?[\d.]+) (-?[\d.]+)", x.get("point") or "")
            out.append({"at": [round(float(m[2]), 6), round(float(m[1]), 6)] if m else None, "r": rings})
    return out


def planning(state, today):
    since = f"{today.year - 14}-01-01"
    data = {"checked": today.isoformat(), "at": list(WEYDON), "km": KRAD,
            "refused": planit(app_state="Rejected", start_date=since),
            "approved": planit(app_state="Permitted,Conditions", start_date=since, search="dwelling or dwellings or bungalow or house"),
            "followed": planit(app_type="Conditions,Amendment", start_date=since),
            "trees": planit(app_type="Trees", start_date="2005-01-01")}
    few = {k: len(v) for k, v in data.items() if isinstance(v, list) and k != "at" and len(v) < 100}
    if few:
        raise ValueError(f"too few records: {few}")
    data["zones"] = tree_zones()
    save(PLANNING, data)
    return ", ".join(f"{len(data[k]):,} {k}" for k in ("refused", "approved", "followed", "trees", "zones"))


# ---- councils ----
LAND = "https://www.waverley.gov.uk/Portals/0/Documents/services/council-information/freedom-of-information-and-data/data%20transparency/land-building-assets.xlsx"
DECISIONS = "https://opencouncil.network/councils/surrey/decisions"     # Surrey's own site turns automated readers away
AUCTIONS = "https://propertyauctions.lsh.co.uk/"                        # Surrey's auctioneer
PLACES = re.compile(r"\b(farnham|wrecclesham|rowledge|boundstone|frensham|tilford|dockenfield|millbridge|churt|weybourne|badshot|heath end|hale|"
                    r"bentley|holt pound|bucks horn oak|runfold|moor park|the sands|seale|GU9|GU10)\b", re.I)
SELLING = re.compile(r"\b(dispos|surplus|sale\b|sell|auction|vacant|freehold)", re.I)
NOT_A_HOME = re.compile(r"\b(unit|enterprise|industrial|trading estate|garage|shop|store|scout|car park|office|youth|high street)\b", re.I)
NEWS_DAYS = 120


def read_land(rows):
    """Waverley's register of its own land: freehold places near Weydon it marks as vacant."""
    out = []
    for r in rows:
        r = [str(x).strip() if x is not None else "" for x in r] + [""] * 22
        if r[0].isdigit() and r[15] and PLACES.search(" ".join((r[2], r[4], r[5], r[6]))) and not NOT_A_HOME.search(r[2]):
            out.append({"id": "wv" + r[0], "who": "Waverley", "what": f"{r[2]}: marked vacant on the council's land register", "u": "https://www.waverley.gov.uk/about-waverley-borough-council/assets-and-property"})
    return out


def read_decisions(page):
    out = {}
    for ref, title in re.findall(r'href="/councils/surrey/decisions/(\d+)"[^>]*>\s*([^<]+?)\s*<', page):
        title = html.unescape(title)
        if PLACES.search(title) and SELLING.search(title):
            out[title.lower().strip(". ")] = {"id": "sy" + ref, "who": "Surrey County Council", "what": title, "u": f"{DECISIONS}/{ref}"}
    return list(out.values())


def read_auction(page):
    out = []
    for ref, body in re.findall(r'(?s)<a href="/lot/details/([\w-]+)">.*?class="grid-address[^"]*">(.*?)</h4>', page):
        where = re.sub(r"\s+", " ", html.unescape(body)).strip()
        if re.search(r"\bGU(9|10)\s", where):
            out.append({"id": "ls" + ref, "who": "LSH, Surrey's auctioneer", "what": f"Coming to auction: {where}", "u": f"{AUCTIONS}lot/details/{ref}"})
    return out


def council(state, today):
    import openpyxl
    rows = [row for ws in openpyxl.load_workbook(io.BytesIO(get(LAND).content), read_only=True) for row in ws.iter_rows(values_only=True)]
    page = get(DECISIONS).text
    time.sleep(6)
    ahead, lots = get(DECISIONS + "/upcoming").text, get(AUCTIONS).text
    counts = len(rows), len(re.findall(r"/surrey/decisions/\d+", page)), len(set(re.findall(r"/lot/details/[\w-]+", lots)))
    if counts[0] < 200 or not counts[1]:
        raise ValueError(f"pages look wrong: {counts}")
    f = ROOT / "council_news.json"
    was = {x["id"]: x for x in json.loads(f.read_text())} if f.exists() else {}
    found = read_land(rows) + read_decisions(page) + read_decisions(ahead) + read_auction(lots)
    now = {x["id"]: {**x, "seen": was.get(x["id"], {}).get("seen", today.isoformat())} for x in found}
    old = (today - datetime.timedelta(days=NEWS_DAYS)).isoformat()
    keep = {k: x for k, x in was.items() if x["seen"] > old and k[:2] == "sy"}      # decisions scroll off the page; the rest is as it stands today
    f.write_text(json.dumps(list({**keep, **now}.values()), indent=1, ensure_ascii=False) + "\n")
    return f"{len(now)} near Weydon, from {counts[0]} council sites, {counts[1]} decisions and {counts[2]} auction lots"


JOBS = {"prices": prices, "flood": flood, "planning": planning, "council": council}


def due(name, state, today):
    last = state.get(name)
    if name == "planning" and not (ROOT / PLANNING).exists():
        return True                               # the cache was cleared
    return not last or (today - datetime.date.fromisoformat(last)).days >= EVERY[name]


def main(args):
    today = datetime.date.today()
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        state = {}
    for name in [a for a in args if a in JOBS] or list(JOBS):
        if "--now" not in args and not due(name, state, today):
            continue
        try:
            print(f"- {name}: {JOBS[name](state, today)}", flush=True)
            state[name] = today.isoformat()
        except Exception as e:                    # one source down never stops the rest, or Scout
            print(f"- {name}: kept the last copy ({type(e).__name__}: {str(e)[:200]})", flush=True)
    STATE.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    main(sys.argv[1:])
