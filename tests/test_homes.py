"""Mistakes found by checking the live list by hand, 28 Dec 2026.   python tests/test_homes.py   (no network needed)"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import run  # noqa: E402

fails = []


def check(name, got, want):
    if got != want:
        print(f"FAIL  {name}: got {got!r}, want {want!r}")
        fails.append(name)
    else:
        print("ok    " + name)


run.fetch_constraints = run.fetch_planning_history = lambda *a, **k: None
sale = lambda pc, street, n=1: {"pc": pc, "s": street, "n": str(n), "p": 500000, "d": "2020-01-01", "t": "detached"}
SALES = [sale("GU9 8PG", "AVON ROAD", i) for i in range(5)] + [sale("GU9 0RE", "NORTH AVENUE", i) for i in range(4)] + [
    sale("GU9 0RF", "NORTH AVENUE"), sale("GU9 1AA", "HIGH STREET"), sale("GU9 1AA", "LOW STREET"), sale("GU9 1AA", "LOW STREET", 2), sale("GU9 1AB", "SOLO ROAD")]
run._sales_by_district = lambda: {"GU9": SALES}


def rec(**k):
    return run.agent_to_property({"address": "Farnham, GU9 0RE", "postcode": "GU9 0RE", "price": 750000, "beds": 4, "type": "Detached", "source": "Curchods",
                                  "link": "https://x/" + str(k), "status": "For Sale", "desc": "", **k})


check("the street is filled in only when its postcode has one", [rec(address="Farnham, " + pc, postcode=pc)["address"] for pc in ("GU9 0RE", "GU9 1AA", "GU9 1AB")],
      ["North Avenue, Farnham, GU9 0RE", "Farnham, GU9 1AA", "Farnham, GU9 1AB"])
alert = lambda **k: run.alert_to_property({"id": "z1", "address": "North Avenue, Farnham GU9", "postcode": "GU9", "price": 750000, "beds": 4, "type": "Detached", "agent": "Curchods", "link": "z", **k})
check("a portal alert for a home the agent lists without its street isn't counted twice", run.drop_known_alerts([alert()], [rec()]), [])
sold = rec(address="North Avenue, GU9", source="Bourne", status="Sold")
check("but another agent's sold home at the same price doesn't hide a new one", len(run.drop_known_alerts([alert(agent="Romans")], [sold])), 1)
check("while the same agent's sold home does", run.drop_known_alerts([alert(agent="Bourne")], [sold]), [])

wording = {"bungalow, available to the over 55s, situated": True, "exclusively for the over 60s": True, "Bungalow For Over 55's": True, "a popular retirement development": True,
           "built over 60 years ago": False, "plot of over 550 m2": False, "over 55 acres": False, "aged 55 and over": True, "55+ only": True, "an over-55s development": True, "over 60 metres of frontage": False, "ideal for retirement": False}
check("homes for over 55s, by their adverts", {t: rec(desc=t)["aged"] for t in wording}, wording)
check("raw database text is tidied out of quotes", rec(facts={"said": {"leasehold": 'NO ONWARD CHAIN";i:1;s:57:"Leasehold property'}})["said"], {"leasehold": "NO ONWARD CHAIN. Leasehold property"})

spots = {"Upper Hale Road": (51.2329, -0.7926), "Beck Gardens": (51.2339, -0.8050), "Whitmore Green": (51.2300, -0.7836), "Badshot Lea": (51.2278, -0.7615),
         "Farnham Park Close": (51.2321, -0.8022), "Armsworth Way, Folly Hill": (51.2286, -0.8087), "Odiham Road": (51.2354, -0.8199), "Crondall": (51.2358, -0.8607), "St James Avenue": (51.2199, -0.7897), "Weydon": run.WEYDON}
check("all of north Farnham is left out by map; the town and Crondall stay", [n for n, at in spots.items() if run.on_north_side(*at)], list(spots)[:7])
at = {"lat": 51.2, "lng": -0.8, "pinned": True}
names = lambda homes: [p["beds"] for p in run.apply_gates([{**p, **at, "enrichment": {"market": {"status": "For Sale"}}} for p in homes])]
bung = lambda beds, desc="": rec(address="Avon Road, GU9", postcode="GU9 8PG", type="Detached bungalow", beds=beds, desc=desc)
kept = run.apply_gates([{**p, **at} for p in (bung(2, "for the over 55s"), bung(2), bung(4))])
check("over-55s homes go; a small one in the same postcode is only doubted", [(p["beds"], "may be over 55s only" in p["watch"], p["score_factor"]) for p in kept], [(2, True, 0.5), (4, False, 1.0)])
check("a home whose price hasn't been read waits; price on application doesn't", names([rec(price=None), rec(price=None, price_qualifier="POA", beds=5)]), [5])


def box(size, homes, la=51.2, lo=-0.8):
    d = 0.0004
    run._NEAR.clear()
    run._load_uprn = lambda: {str(i): (la + d * (i + 1) / (homes + 1), lo + d / 2) for i in range(homes)}
    return {"a": size, "b": [la, la + d, lo, lo + d], "r": [[la, lo], [la + d, lo], [la + d, lo + d], [la, lo + d]]}


check("a plot isn't the home's own if it's tiny or shared", [bool(run.not_its_plot({}, box(*a))) for a in ((61, 1), (800, 1), (800, 2), (2609, 8))], [True, False, False, True])
coords = {"GU9 0RE": (51.230, -0.800), "GU9 0RF": (51.232, -0.801), "GU9 8PG": (51.2, -0.8)}
check("a street-only home is placed on its street", run.street_postcodes(alert()), ["GU9 0RE", "GU9 0RF"])
check("if the street is short enough", [run.street_spot(["GU9 0RE", "GU9 0RF"], coords) and True, run.street_spot(["GU9 0RE", "GU9 8PG"], coords), run.street_spot([], coords)], [True, None, None])
lease = {**rec(), **at, "watch": ["leasehold"]}
run.score_property(lease)
check("leasehold lowers the score, and says so", (lease["score_factor"], lease["signals"]["Limits"]["note"]), (0.85, "Leasehold, so the score is cut by 15%"))

print("\nEverything checks out." if not fails else f"\n{len(fails)} failed: {', '.join(fails)}")
sys.exit(1 if fails else 0)
