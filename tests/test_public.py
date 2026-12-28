"""The free public records: read properly, and used carefully.   python tests/test_public.py   (no network needed)"""
import datetime
import gzip
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import ground as G  # noqa: E402
import make_sleepers as M  # noqa: E402
import planning_leads as L  # noqa: E402
import refresh_public as R  # noqa: E402
import run  # noqa: E402

fails = []


def check(name, got, want):
    if got != want:
        print(f"FAIL  {name}: got {got!r}, want {want!r}")
        fails.append(name)
    else:
        print("ok    " + name)


row = lambda pc="GU9 8AA", t="D", cat="A", p="500000": f'"{{X}}","{p}","2026-10-01 00:00","{pc}","{t}","N","F","Oak Lodge","","SOME LANE","","FARNHAM","WAVERLEY","SURREY","{cat}","A"'
got = R.read_sales([row(), row(cat="B"), row(t="O"), row(pc="NE63 9ZS"), row(pc="")], {"GU9"})
check("sold prices: ours only, market sales only", got, [{"pc": "GU9 8AA", "p": 500000, "d": "2026-10-01", "t": "detached", "n": "OAK LODGE", "s": "SOME LANE"}])
check("flood map colours, including a blended edge and 'not mapped'",
      [R.band_of(c) for c in ((85, 91, 157, 255), (154, 159, 222, 255), (195, 224, 255, 255), (182, 204, 245, 207), (176, 179, 180, 255), (255, 255, 255, 0), (255, 0, 0, 255))], [3, 2, 1, 1, 4, 0, 9])
today = datetime.date(2026, 12, 28)
check("each source is asked again only when its copy is old",
      [R.due("council", s, today) for s in ({}, {"council": "2026-12-23"}, {"council": "2026-12-21"})], [True, False, True])
land = lambda name, vacant: ["1000", "a", name, "-", "West Street", "Farnham", "GU9 7AA", "1", "2", "Freehold", None, None, None, None, None, vacant, None, None, None, None, None, "Land with Building"]
check("council land: vacant homes near Weydon, not units or car parks",
      [x["what"].split(":")[0] for x in R.read_land([land("Park Lodge", "x"), land("Unit 6 Enterprise Centre", "x"), land("The Cottage", None)])], ["Park Lodge"])
page = '<a title="t" href="/councils/surrey/decisions/1">Disposal of 5 School Lane, Farnham</a><a href="/councils/surrey/decisions/2">DISPOSAL OF THE ACCESS TRACK OFF CHAPEL STREET, WOKING</a><a href="/councils/surrey/decisions/3">Farnham Road Safety Scheme</a>'
check("council decisions: a sale, and near here", [x["id"] for x in R.read_decisions(page)], ["sy1"])

ask = L.is_new_home
check("asks to build a home", [ask(t) for t in ("Erection of a dwelling following demolition of existing dwelling.", "Erection of 2 dwellings and garages with access from longdown road.",
      "Erection of dwelling and garage", "Replacement dwelling", "Outline application for erection of 3 detached dwellings")], [(1, True), (2, False), (1, False), (1, True), (3, False)])
check("asks for something else", [ask(t) for t in ("Erection of extensions and alterations to existing dwelling", "Construction of a pool house", "Certificate of lawfulness for a new dwelling",
      "Change of use of barn to a dwelling", "The erection of a single storey rear extension which would extend beyond the rear wall of the original house by 6m", "Erection of 6 flats")], [None] * 6)


key = R.address_key
check("addresses are filed as postcode and house", [key(*a) for a in (("60, Beldham Road, Farnham, Surrey, GU9 8TP", None), ("12A Some Lane, Farnham", "gu98tp"), ("Land At 5 Some Lane, Farnham, GU9 8TP", None),
      ("Land To The Rear Of Oak Lodge, Some Lane, Farnham, GU9 8TP", ""), ("The Old Coach House Cottage, Some Lane, Farnham", "GU9 8TP"))],
      ["GU9 8TP|60", "GU9 8TP|12A", "GU9 8TP|5", "GU9 8TP|OAK LODGE", "GU9 8TP|THE OLD COACH"])
check("no house, or no postcode: left out", [key(*a) for a in (("Weydon Lane, Farnham, Surrey", "GU9 8TP"), ("5 Some Lane, Farnham", ""))], ["", ""])

NEW, SWAP = "Erection of a dwelling.", "Erection of a dwelling following demolition of existing dwelling."
app = lambda i, d, t=NEW: {"n": f"X/{i}/{d}", "d": d, "t": t, "at": [51.203, -0.81], "u": f"u{i}", "k": f"GU9 8AA|{i}" if i else ""}
data = {"refused": [app(9, "2020-01-01"), app(9, "2023-01-01"), app(1, "2021-01-01"), app(2, "2012-01-01"), app(5, "2024-01-01", "Erection of 14 dwellings."), app(0, "2024-01-01")],
        "approved": [app(1, "2022-01-01"), app(3, "2022-06-01", SWAP), app(4, "2022-06-01"), app(6, "2025-06-01"), app(7, "2018-01-01")],
        "followed": [app(1, "2022-03-01", "Discharge of conditions 3 and 4"), app(4, "2022-09-01", "Approval of condition 2 pursuant to wa/2022/1")]}
leads = L.leads(data, today)
check("leads: refused for good, or allowed long enough ago with no sign of a start; not old, live, begun or big ones",
      sorted((x["k"], x["state"], x["year"], x["replaces"], x["tries"]) for x in leads), [("GU9 8AA|3", "allowed", 2022, True, 0), ("GU9 8AA|9", "refused", 2023, False, 2)])
P = lambda la: {"a": 1200, "b": [la, la + .0003, -0.81, -0.8097], "r": [[la, -0.81], [la + .0003, -0.81], [la + .0003, -0.8097], [la, -0.8097]]}
lots, nine = [P(51.2030), P(51.2040)], next(x for x in leads if x["k"].endswith("9"))
at = lambda certs: M.from_lead(nine, certs, {"77": [51.2041, -0.8099]}, {}, {}, lots, {"GU9 8AA": [51.2031, -0.8099]})
vague, exact = at({}), at({"GU9 8AA|9": {"uprn": "77"}})
check("a lead is never given the plot its postcode pin happens to sit on", (vague["plot_m2"], vague["ring"], exact["plot"] == id(lots[1]), exact["plot_m2"]), (None, None, True, 1200))
check("and no address reaches the public file", "GU9" in M.new_id(vague["uprn"]), False)

c = {"plot_m2": 1200, "house_m2": 100, "cover": 10, "km": 1.0, "lat": 0, "lng": 0}
base = M.score(c, {}, False, today)[0]
plan = lambda s, r: {"s": s, "y": 2022, "n": 1, "r": r, "tries": 1, "u": ""}
check("a refusal lifts the fit; an old permission, which may have been built, doesn't",
      [M.score(c, {}, False, today, plan(*p))[0] - base for p in (("refused", True), ("refused", False), ("allowed", True))], [14, 10, 0])

# a 60 x 60 cell flood map around 51.2, -0.8: dry in the north, high risk in the south, one stray wet cell up north
tmp = Path(tempfile.mkdtemp())
head = {"box": [51.1991, 51.2009, -0.8015, -0.7985], "dlat": 0.00003, "dlng": 0.00005, "rows": 60, "cols": 60}
cells = bytearray(3 if r >= 30 else 0 for r in range(60) for _ in range(60))
cells[10 * 60 + 30] = 3
with gzip.open(tmp / "flood_region.gz", "wb") as f:
    f.write(json.dumps(head).encode() + b"\n" + bytes(cells))
(tmp / "private").mkdir()
with gzip.open(tmp / "private" / "planning.json.gz", "wt") as f:
    json.dump({"at": [51.2, -0.8], "km": 4.6, "zones": [], "trees": [{"d": "2024-05-01", "t": "Works to tree subject of tree preservation order far98", "at": [51.2003, -0.8], "k": "GU9 8AA|3"},
                                                                  {"d": "2025-05-01", "t": "Works to trees in a conservation area", "at": [51.1995, -0.8], "k": "GU9 8AA|4"}]}, f)
G.ROOT, G._F, G._T = tmp, None, None
n = lambda k: 51.2009 - 0.00003 * (k + .5)
check("water: high, very low, one stray cell ignored, and off the map", [(G.water(n(k), -0.8) or {}).get("house") for k in (45, 20, 10)] + [G.water(52, -0.8)], [3, 0, 0, None])
half = [[n(39.5), -0.8005], [n(19.5), -0.8005], [n(19.5), -0.7995], [n(39.5), -0.7995]]
check("water: half the plot", 45 <= G.water(n(22), -0.8, half)["plot"] <= 55, True)
check("trees: this address, only close by, none found, and too far away to say", [G.trees(51.2003, -0.8, "GU9 8AA|3"), G.trees(51.2003, -0.8, "GU9 8AA|5"), G.trees(51.1980, -0.8), G.trees(51.3, -0.8)],
      [{"n": 1, "year": 2024}, {"near": 1}, {}, None])
check("a listing's own house number", [run.tree_key({"address": a, "postcode": p}) for a, p in (("12 Some Lane, Farnham", "GU9 8AA"), ("Some Lane, Farnham", "GU9 8AA"), ("12 Some Lane", "GU9"))], ["GU9 8AA|12", "", ""])

home = lambda **k: {"lat": n(45), "lng": -0.8, "price": 600000, "flags": [], **k}
vague, sure = home(), home(pin_on_house=True)
for p in (vague, sure):
    run.ground_checks(p, None)
    run.score_property(p)
check("water and trees only count where the exact house is known", ("ground" in vague, vague["score_factor"], sure["score_factor"]), (False, 1.0, 0.92))
check("and the score says so", "High surface water risk" in sure["signals"]["Ground"]["note"] and "cut by 8%" in sure["signals"]["Ground"]["note"], True)

print("\nEverything checks out." if not fails else f"\n{len(fails)} failed: {', '.join(fails)}")
sys.exit(1 if fails else 0)
