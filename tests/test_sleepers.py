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
check("long held with a poor rating scores well above the plot alone", (pts - base >= 20, drop, "Energy rating F" in why, "Last sold 2004" in why), (True, False, True, True))
pts2, why2, _ = M.score(c, M.evidence(c, cert(rating="E", date="2026-11-20"), sales, today), True, today)
check("a new certificate is flagged first", why2[0], "New energy certificate, so it may be coming to market")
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
shots = [{"kind": "kitchen", "dated": 0.9}, {"kind": "room", "dated": 0.6}, {"kind": None, "dated": None}, {"kind": "outside", "dated": 0.3}]
check("photos: one answer per home, floor plans ignored", R.summarise(shots), {"v": 1, "n": 3, "dated": 0.6, "seen": ["kitchen looks dated", "room looks dated"]})
check("photos: too few to say", R.summarise(shots[1:3])["dated"], None)
check("photos: agreement with the agents' words", R.agreement([(True, 0.8), (True, 0.4), (False, 0.5), (False, 0.2), (None, 0.9), (True, None)]),
      {"needs_work": 2, "done_up": 2, "ranked_right": 0.75, "avg_needs_work": 0.6, "avg_done_up": 0.35})

print(f"\n{len(fails)} failed" if fails else "\nAll passed")
sys.exit(1 if fails else 0)
