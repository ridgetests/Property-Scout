"""The off-market list: does Scout pick the right plots and read the records properly?
Run: python tests/test_sleepers.py   (no network needed; uses made-up plots near Weydon)"""
import datetime
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import make_sleepers as M  # noqa: E402
import sweep_epc as S  # noqa: E402

fails = []


def check(name, got, want):
    if got != want:
        print(f"FAIL  {name}: got {got!r}, want {want!r}")
        fails.append(name)
    else:
        print("ok    " + name)


def plot(lat, lng, side_m, **extra):
    """A square plot of side_m metres with its corner at lat, lng."""
    dy, dx = side_m / 111320, side_m / (111320 * 0.626)
    ring = [[lat, lng], [lat + dy, lng], [lat + dy, lng + dx], [lat, lng + dx]]
    return {"a": side_m * side_m, "b": [lat, lat + dy, lng, lng + dx], "r": ring, **extra}


W = M.WEYDON
good, crowded, shop, tiny, far = (plot(W[0] + 0.004, W[1], 32), plot(W[0] + 0.008, W[1], 32), plot(W[0] + 0.012, W[1], 32),
                                  plot(W[0] + 0.016, W[1], 15), plot(W[0] + 0.09, W[1], 32))
mid = lambda p, k=0.5: [p["b"][0] + (p["b"][1] - p["b"][0]) * k, p["b"][2] + (p["b"][3] - p["b"][2]) * k]
uprns = {"1": mid(good), "2": mid(crowded, .2), "3": mid(crowded, .5), "4": mid(crowded, .8), "5": mid(shop), "6": mid(tiny), "7": mid(far)}
prints = [{"a": 95, "c": mid(p)} for p in (good, crowded, shop, tiny, far)]
shapes = [{"u": "retail", "c": mid(shop)}]
found = M.candidates([good, crowded, shop, tiny, far], uprns, prints, shapes)
check("one home on a big plot within reach, and nothing else", [c["uprn"] for c in found], ["1"])
c = found[0]
check("its measurements", (c["plot_m2"], c["house_m2"], c["cover"], c["km"] < 1), (1024, 95, 9, True))

today = datetime.date(2026, 12, 26)
sales = {"GU9 8AA": [{"pc": "GU9 8AA", "n": "OAK LODGE", "d": "2004-05-01", "p": 400000}, {"pc": "GU9 8AA", "n": "7", "d": "2023-03-01", "p": 900000}]}
cert = lambda **k: {"1": ("GU9 8AA|" + k.pop("paon", "OAK LODGE"), {"uprn": "1", "form": "Detached", "fa": 120, **k})}
ev = M.evidence(c, cert(rating="F", date="2014-02-02"), sales, today)
check("ties the plot to its address and last sale", (ev["address"], ev["band"], ev["sold"]), ("Oak Lodge, GU9 8AA", "F", "2004-05-01"))
base = M.score(c, {}, False, today)[0]
pts, why, drop = M.score(c, ev, True, today)
check("long held with a poor rating scores well above the plot alone", (pts - base >= 20, drop, "Poor energy rating" in why, "No sale on record for 15 years or more" in why), (True, False, True, True))
pts2, why2, _ = M.score(c, M.evidence(c, cert(rating="E", date="2026-11-20"), sales, today), True, today)
old2 = M.score(c, M.evidence(c, cert(rating="E", date="2014-11-20"), sales, today), True, today)
check("a new certificate lifts the score but is never spelled out", (pts2 - old2[0], why2 == old2[1]), (14, True))
check("an annexe's records aren't taken for the house's", M.evidence(c, cert(paon="ANNEXE OAK LODGE"), sales, today), {})
spot = lambda **k: {"lat": W[0], "lng": W[1], "postcode": "GU9 8AA", "price": 1500000, "status": "Sold STC", **k}
seen = lambda L, geo={}: sum(len(v) for v in M.on_market(L, geo).values())
check("sold, under offer and for sale count as on the market; rentals and postcode-centre pins don't",
      [seen([spot(status=s)]) for s in ("Sold STC", "Sold", "Under Offer", "For Sale", None, "To Let")] + [seen([spot()], {"GU9 8AA": W})], [1, 1, 1, 1, 1, 0, 0])
class Prices:                                    # stand-in for run.py's price helpers
    _restate = staticmethod(lambda p, t, y: p * 2)
    value_from_similar = staticmethod(lambda *a, **k: {"est_mid": 1000000})
check("worth: the lower of its own last sale and similar homes", M.worth({"sold_for": 400000, "sold": "2004-05-01", "floor_m2": 120}, "GU9 8AA", "X", {}, Prices), 800000)
check("worth: no records, so the cheaper end of the street", M.worth({}, "GU9 8AA", "X", {("X", "GU9"): [4, 1, 3, 2, 5]}, Prices), 2)
check("worth: too few sales to say", M.worth({}, "GU9 8AA", "X", {("X", "GU9"): [4, 1]}, Prices), None)
check("ids carry no address number", (M.new_id("100061608123"), "100061608123" in M.new_id("100061608123")), ("s1e1c43b9", False))
check("bought recently: left out", M.score(c, M.evidence(c, cert(paon="7", rating="D", date="2023-01-01"), sales, today), True, today)[2], True)
check("a semi on a big plot: left out", M.score(c, {"form": "Semi-Detached"}, True, today)[2], True)
check("no certificate counts only where every certificate was looked at",
      ("No energy certificate, so not sold or let since 2008" in M.score(c, {}, True, today)[1], M.score(c, {}, False, today)[0] == base), (True, True))

got = S.read_search("GU9 8AA", {"data": [
    {"addressLine1": "Oak Lodge, Some Lane", "registrationDate": "2012-01-01", "uprn": 1, "currentEnergyEfficiencyBand": "F"},
    {"addressLine1": "Oak Lodge", "registrationDate": "2026-12-01T00:00:00", "uprn": 1, "currentEnergyEfficiencyBand": "e"},
    {"addressLine1": "7 Some Lane", "registrationDate": "2020-01-01", "uprn": None, "currentEnergyEfficiencyBand": "C"}]})
check("keeps the newest certificate per address", got, {"GU9 8AA|OAK LODGE": {"uprn": "1", "rating": "E", "date": "2026-12-01"},
                                                         "GU9 8AA|7": {"uprn": "", "rating": "C", "date": "2020-01-01"}})
check("copes with an empty answer", (S.read_search("GU9 8AA", None), S.read_search("GU9 8AA", {"data": []})), ({}, {}))
check("promising unseen postcodes first, then the longest unseen",
      S.order({"A": 1, "B": 5, "C": 0, "D": 2}, {"C": "2026-12-01", "D": "2026-11-01"}, 3), ["B", "A", "D"])

import read_photos as R  # noqa: E402
room = lambda s, r="kitchen": {"room": r, "s": s}
check("photos: rooms averaged, gardens ignored", {k: v for k, v in R.summarise([room(1.2), room(.8, "bathroom"), room(.1, "bedroom"), {"room": None, "s": None}]).items() if k != "v"},
      {"n": 3, "s": 0.7, "look": "dated", "rooms": ["bathroom", "kitchen"]})
check("photos: modern, mixed, and too few to say", [R.summarise([room(x)] * n)["look"] for x, n in ((-1, 3), (0.1, 3), (2, 2))], ["modern", "mixed", None])
sims = {**{w: .2 for w in R.INDOORS + R.ELSEWHERE + R.DATED + R.MODERN}, "a kitchen": .3, **{w: .25 for w in R.DATED}}
check("photos: one dated kitchen", R.judge(sims), {"room": "kitchen", "s": 5.0})
check("photos: a garden says nothing", R.judge({**sims, "a back garden": .4}), {"room": None, "s": None})
check("photos: agreement with the agents' words", R.agreement([(True, 0.8), (True, 0.4), (False, 0.5), (False, 0.2), (None, 0.9), (True, None)]), {"needs_work": 2, "done_up": 2, "ranked_right": 0.75})
check("photos: only homes with photos not yet read", [p["id"] for p in R.to_do([{"id": "a", "media": {"photos": ["x"]}}, {"id": "b", "media": {}}, {"id": "c", "media": {"photos": ["x"]}}], {"c": {"v": R.V, "look": "mixed"}})], ["a"])
one = {"id": "a", "media": {"photos": ["x"]}}
check("photos: three tries, then leave it", [len(R.to_do([one], {"a": {"v": R.V, "look": None, "tries": n}})) for n in (1, 2, 3)], [1, 1, 0])
try:
    from PIL import Image
    import io
    def pic(seed, size):
        im = Image.new("RGB", (8, 8)); im.putdata([((i * seed) % 255,) * 3 for i in range(64)]); b = io.BytesIO(); im.resize((160, 120)).resize(size).save(b, "PNG"); return b.getvalue()
    check("photos: the same picture twice counts once", len(R.distinct([pic(37, (160, 120)), pic(37, (80, 60)), pic(91, (160, 120))])), 2)
except ImportError:
    pass

import json  # noqa: E402
pub = json.load(open(os.path.join(ROOT, "docs", "sleepers.json")))["sleepers"]
allowed = {"id", "lat", "lng", "plot_m2", "house_m2", "buildings", "cover", "km", "homes", "score", "why", "street", "checked", "priced", "ring", "plan", "was"}
check("the public file holds no address, record or sign of a sale", (set().union(*pub) - allowed, [w for x in pub for w in x["why"] if "market" in w or "certificate, so it" in w or "Last sold" in w],
                                                                    [x["id"] for x in pub if x["id"].startswith("sl_")]), (set(), [], []))
check("nor any postcode or house from a planning record", [x["id"] for x in pub if __import__("re").search(r"\bGU\d", json.dumps({k: v for k, v in x.items() if k != "plan"})) or set(x.get("plan") or {}) - {"s", "y", "n", "r", "tries", "u"}], [])
git_kept = os.popen(f"git -C {ROOT} ls-files private epc_seen.json.gz").read().strip()
check("certificates by address aren't committed", git_kept, "")

print(f"\n{len(fails)} failed" if fails else "\nAll passed")
sys.exit(1 if fails else 0)
