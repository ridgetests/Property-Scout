"""Does Scout still read each agent's page correctly, and does the crawler behave?
Run: python tests/test_agents.py   (no network needed)

tests/pages holds cut-down real pages. When an agent changes their site: save the new page here,
put the right answers in EXPECT, and adjust fetch_agents.py until this passes."""
import datetime
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import fetch_agents as f  # noqa: E402

#   agent: (page's own address, (address, price, beds, type, status, postcode, map pin?))
EXPECT = {
    "trueman_grundy": ("https://truemanandgrundy.co.uk/property/greenfield-road-farnham/",
        ("Greenfield Road, Farnham, GU9 8TQ", 419000, 3, "Semi-Detached", "Sold", "GU9 8TQ", False)),
    "andrew_lodge": ("https://andrewlodge.net/properties/sale/farnham/farnham/clare-mead-rowledge-gu10/",
        ("Clare Mead, Rowledge, GU10", 400000, 2, "Terraced", "Sold STC", "GU10 4BJ", True)),
    "warren_powell_richards": ("https://www.wpr.co.uk/properties/sale/godalming-surrey-31/",
        ("Godalming, Surrey", 350000, 2, "Terraced", None, "GU7 1PL", True)),
    "bridges": ("https://www.bridges.co.uk/property/3-bedroom-property-for-sale-weydon-hill-road-farnham-surrey-hub150484/",
        ("Weydon Hill Road, Farnham, Surrey, GU9", 550000, 3, "Semi-Detached", "For Sale", "GU9 8NX", True)),
    "keats_fearn": ("https://www.keatsfearn.co.uk/properties/22389627/sales",
        ("17 Frensham Road, Lower Bourne, Farnham, GU9", 800000, 3, "Detached", "For Sale", "GU9 8HF", True)),
    "curchods": ("https://curchods.com/display/bwf250220/",
        ("Farnham, GU9 0NL", 175000, 3, "End Terrace", "Sold", "GU9 0NL", True)),
    "mackenzie_smith": ("https://www.mackenziesmith.co.uk/property/sandford-road-farnham-surrey-gu9-0en/",
        ("Sandford Road, Farnham, Surrey, GU9 0EN", 325000, 3, "End Terrace", "Sold STC", "GU9 0EN", True)),
    "clarke_gammon": ("https://www.clarkegammon.co.uk/property/back-lane-elstead-godalming/",
        ("Back Lane, Elstead, Godalming", 875000, 4, "Detached", "Sold", "GU8 6HB", True)),
    "grantley": ("https://grantley.co.uk/property/elstead-road-seale-6/",
        ("Elstead Road, Seale", 500000, 2, "Semi-Detached", "Sold", "GU10 1HX", True)),
    "seymours_godalming": ("https://seymours-estates.co.uk/property/the-meadows-churt-farnham-surrey-gu10-gra250167/",
        ("The Meadows, Churt, Farnham, Surrey, GU10", 685000, 3, "Detached Bungalow", "For Sale", "GU10", True)),
    "winkworth_farnham": ("https://www.winkworth.co.uk/properties/for-sale/boundstone-road-rowledge-farnham-surrey-gu10/FAR240317",
        ("Boundstone Road Rowledge, Farnham, Surrey, GU10", 1250000, 4, None, "Under Offer", "GU10", True)),
    "charters": ("https://chartersestateagents.co.uk/property-for-sale/4-bedroom-detached-house-for-sale-in-weydon-lane-farnham-surrey-gu9/far260055/",
        ("Weydon Lane, Farnham, Surrey, GU9", 625000, 4, "Detached", "For Sale", "GU9 8UN", True)),
    "purplebricks": ("https://www.purplebricks.co.uk/property-for-sale/3-bedroom-detached-house-farnham-2067643",
        ("Chamber Lane, Farnham, GU10 5ES", 950000, 3, "Detached", "For Sale", "GU10 5ES", True)),
    "strutt_parker_farnham": ("https://www.struttandparker.com/properties/FRN130219-woodland-drive",
        ("Woodland Drive, Farnham, Surrey, GU10", 1850000, 4, "Detached", "Under Offer", "GU10 4SG", True)),
    "bridges_plot": ("https://www.bridges.co.uk/property/5-bedroom-property-for-sale-upper-bourne-lane-wrecclesham-farnham-surrey-lan260314/",
        ("Upper Bourne Lane, Wrecclesham, Farnham, Surrey, GU10", 575000, 5, "Land/Plot", "For Sale", "GU10 4RG", True)),
    # Bourne bars page-saving tools, so this one is typed out from what the live page shows
    "bourne": ("https://bourneestateagents.com/property/farnham-surrey-far260113/",
        ("Burnt Hill Way, Wrecclesham, GU10", 700000, 3, "Bungalow", "Sold", "GU10 4RN", False)),
}
URLS = {  # real addresses of homes (True) and pages that are not homes (False)
    "winkworth_farnham": [("https://www.winkworth.co.uk/properties/for-sale/red-lion-lane-farnham-surrey-gu9/FAR260305", True),
                          ("https://www.winkworth.co.uk/properties/for-sale", False)],
    "strutt_parker_farnham": [("https://www.struttandparker.com/properties/FRN260128-shortheath-crest", True),
                              ("https://www.struttandparker.com/services/property/buy-a-property", False)],
    "purplebricks": [("https://www.purplebricks.co.uk/property-for-sale/3-bedroom-detached-house-farnham-2067643", True),
                     ("https://www.purplebricks.co.uk/property-for-sale/surrey/farnham?page=2", False)],
    "curchods": [("https://curchods.com/display/bwf250220/", True), ("https://curchods.com/display/", False)],
    "trueman_grundy": [("https://truemanandgrundy.co.uk/property/greenfield-road-farnham/", True),
                       ("https://truemanandgrundy.co.uk/property/", False)],
    "bourne": [("https://bourneestateagents.com/property/farnham-surrey-far260384/", True),
               ("https://bourneestateagents.com/property/woking-surrey-wok260544/", False)],
}
fails = []
daily_limit = f.MAX_DETAIL_FETCHES_PER_AGENT
f.MAX_DETAIL_FETCHES_PER_AGENT, f.OUTSIDE_SHARE, f.LISTED_SHARE = 40, 0, 40     # the pretend sites below are sized for this


def check(name, got, want):
    ok = got == want
    print(("ok    " if ok else "FAIL  ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


for agent, (url, want) in EXPECT.items():
    with open(os.path.join(ROOT, "tests", "pages", agent + ".html"), encoding="utf-8") as fh:
        r = f.extract_listing(fh.read(), url)
    check("reads " + agent, tuple(r.get(k) for k in ("address", "price", "beds", "type", "status", "postcode"))
          + (bool(r.get("lat")),), want)

A = {a["key"]: a for a in f.AGENTS}
for agent, urls in URLS.items():
    check("links " + agent, [f._looks_like_detail(u, A[agent]["detail_patterns"]) for u, _ in urls], [w for _, w in urls])
check("sold beats 'for sale' wording", [f.status_from(t) for t in ("3 bed house for sale", "For Sale", "2 Beds - House - For Sale",
      "Sold 3 bed house for sale", "Sold as seen")], [None, "For Sale", "For Sale", "Sold", None])
check("whole words only", [f.guess_type(t) for t in ("Barnstaple, Devon", "Highland Road", "mid-terrace home")],
      [None, None, "Terraced"])


check("a garden terrace isn't a terraced house", [bool(f._PROSE_RE.search(t)) for t in
      ("A broad terrace adjoins the rear of the house", "a substantial detached garage beside the house",
       "this terraced house features views", "an end of terrace home")], [False, False, True, True])
check("floor area is the house's own", [f.floor_area(t) for t in ("4 3 4 2935 sq ft | 272 sq m", "1451–1648 sq ft",
      "a plot of 5,000 sq ft", "Circa 1,651 sq ft", "no size given")], [273, 135, None, 153, None])
old = {f"u{i}": {"agent": "k", "postcode": "GU9 7PD", "address": f"{i} Any Road", "v": 1} for i in range(9)}
old["fine"] = {"agent": "k", "postcode": "GU9 8AA", "address": "A Road", "v": 1}
old["reread"] = {"agent": "k", "postcode": "GU9 7PD", "address": "B Road", "v": f.PARSER_V}
check("office postcodes are held back", sorted(set(old) - f.unplaceable({"listings": old, "agents": {}})), ["fine", "reread"])
check("unchecked homes of an agent that refuses us are held back",
      sorted(set(old) - f.unplaceable({"listings": old, "agents": {"k": {"outcome": "blocked"}}})), ["reread"])
import run  # noqa: E402
run._load_epc_local = lambda: {f"GU9 1AA|{i}": {"rooms": 6} for i in range(8)}
run._restate = lambda price, *_: price
def sales(*prices): return {"GU9": [{"d": "2025-01-01", "t": "detached", "pc": "GU9 1AA", "n": str(i), "s": "A RD", "p": p} for i, p in enumerate(prices)]}
run._sales_by_district = lambda: sales(475000, 610000, 800000, 1135000, 1415000, 1650000)
check("no value when similar sales vary wildly", run.value_from_similar("GU9 1AB", "B RD", "detached", 4), {})
run._sales_by_district = lambda: sales(600000, 610000, 620000, 630000, 640000, 650000)
check("a value when they agree", run.value_from_similar("GU9 1AB", "B RD", "detached", 4).get("est_mid"), 630000)
check("guide prices aren't judged", run.judge_price({"price": 300000, "est_mid": 500000, "est_low": 450000, "est_matched_on": "bedrooms",
      "description_raw": "To be sold by online auction 30th September"}), None)
check("a street's sold prices don't mark a home sold", [f.status_from(t) for t in
      ("Sold prices nearby", "Your home, sold right", "Recently sold", "Guide Price Sold £700,000")], [None, None, None, "Sold"])

# --- the crawler, against a pretend site
class Page:
    def __init__(self, url):
        where = "Farnham GU9 8AA" if "farnham" in url else "Woking GU22 7AA"
        self.text = f"<title>{where}</title><h1>For Sale</h1><h2>3 bed detached house</h2><p>£500,000 {where}</p>"


class Site:
    def __init__(self, refuse=False):
        self.reads, self._dead_domains = [], {"x"} if refuse else set()

    def log(self, _): pass
    def is_dead(self, _): return False

    def get(self, url):
        self.reads.append(url)
        return Page(url)


def ago(days):
    return (datetime.datetime.utcnow() - datetime.timedelta(days=days)).replace(microsecond=0).isoformat() + "Z"


def next_day(st):
    st["agents"]["k"].pop("day", None)


agent = {"key": "k", "name": "K", "prefer": "farnham", "detail_patterns": [r"/home/"], "expect": 50}
far = [{"loc": f"https://x/home/woking-{i}", "lastmod": "1"} for i in range(500)]
near = [{"loc": f"https://x/home/farnham-{i}", "lastmod": "1"} for i in range(60)]
f.gather_candidate_urls = lambda *_: far + near
state = {}
site = Site()
f.run_agent(site, agent, state)
check("reads the patch first", all("farnham" in u for u in site.reads) and len(site.reads) == f.MAX_DETAIL_FETCHES_PER_AGENT, True)
next_day(state)
site = Site()
f.run_agent(site, agent, state)
check("then finishes the patch, few others", (sum("farnham" in u for u in site.reads), sum("woking" in u for u in site.reads)),
      (60 - f.MAX_DETAIL_FETCHES_PER_AGENT, f.MAX_OUTSIDE_PATCH))
refs = dict(agent, prefer=None, ref=r"far(\d\d)(\d+)$")
f.gather_candidate_urls = lambda *_: [{"loc": f"https://x/home/farnham-far{y}{n:04}"} for y in (18, 25, 26) for n in range(30)]
f._now_iso, keep = lambda: "2026-12-25T00:00:00Z", f._now_iso
site, st = Site(), {}
f.run_agent(site, refs, st)
f._now_iso = keep
check("newest references first", (site.reads[0][-6:], site.reads[29][-6:], site.reads[30][-6:]), ("260029", "260000", "250029"))
check("old sold homes don't count as unread", st["agents"]["k"]["patch_unread"], 60 - f.MAX_DETAIL_FETCHES_PER_AGENT)
h = f.agent_health(state, [agent])["agents"][0]
check("health: all found and complete", (h["found"], h["unread"], h["verdict"]), (60, 0, "good"))
for r in state["listings"].values():
    r["read_at"] = ago(f.RECHECK_DAYS + 1)
next_day(state)
site = Site()
f.run_agent(site, agent, state)
check("re-reads old patch homes", sum("farnham" in u for u in site.reads), f.MAX_DETAIL_FETCHES_PER_AGENT)

# photos: a logo is not a photo
page = '<meta property="og:image" content="https://a.co/uploads/agent-logo-blue.jpeg"><img src="https://a.co/img/homepage-mobile.webp">' \
       '<img src="https://cdn.co/pictures/XYZ/26/OTH260001_01.jpg"><img src="https://cdn.co/pictures/BWF/26/BWF260343_23.jpg">'
check("skips the logo, finds this home's photo", f.best_photo(page, "https://a.co/display/bwf260343/", "https://a.co/uploads/agent-logo-blue.jpeg"),
      "https://cdn.co/pictures/BWF/26/BWF260343_23.jpg")
check("keeps a good share image", f.best_photo(page, "https://a.co/x", "https://a.co/uploads/HUB212181_19.jpg"), "https://a.co/uploads/HUB212181_19.jpg")
check("no reference: first photo filed as a property", f.best_photo(page, "https://a.co/house-in-farnham", None), "https://cdn.co/pictures/XYZ/26/OTH260001_01.jpg")
check("nothing usable", f.best_photo("<p>hi</p>", "https://a.co/x", None), None)
short = "".join(f'<a href="/content/uploads/HUB212181_{n:02}.jpg">' for n in (6, 16, 7)) + '<img src="/content/uploads/HUB999999_01.jpg">'
check("photos given without the site's name", f.photos(short, "https://www.bridges.co.uk/sale/hub212181/"),
      [f"https://www.bridges.co.uk/content/uploads/HUB212181_{n:02}.jpg" for n in (6, 16, 7)])
many = "".join(f'<img src="https://cdn.co/i/properties/FAR260055/images/{s}/FAR260055_{n:02}.webp">' for n in (6, 14, 2) for s in ("952x620", "448x314")) \
       + '<img src="https://cdn.co/i/properties/FAR260055/images/952x620/FAR260055_floorplan.webp"><img src="https://cdn.co/i/properties/OTH111111/images/952x620/OTH111111_01.webp">'
check("this home's photos, one of each size, no floor plan", [u[-10:] for u in f.photos(many, "https://a.co/sale/far260055/")], ["55_06.webp", "55_14.webp", "55_02.webp"])

# new homes come first, then those on Scout's own list, even outside the patch; known sold ones come last
f.gather_candidate_urls = lambda *_: far + near + [{"loc": "https://x/home/farnham-new", "lastmod": "1"}]
shown, sold = "https://x/home/woking-3", "https://x/home/farnham-5"
state["listings"][shown].update(read_at=ago(0), fv=0) if shown in state["listings"] else state["listings"].update({shown: {**state["listings"][sold], "read_at": ago(0), "fv": 0}})
state["listings"][sold].update(status="Sold", v=1)
next_day(state)
site = Site()
f.run_agent(site, agent, state, frozenset([shown]))
check("new homes are read first", site.reads[0], "https://x/home/farnham-new")
check("homes on Scout's list come next, sold ones last", (site.reads[1], sold in site.reads[:50]), (shown, False))
state["listings"].pop("https://x/home/farnham-new", None)

check("the limit is 10 homes per agent per day", daily_limit, 10)
# the daily limit: shared between new homes, homes on the list and homes further out, however often Scout runs
f.MAX_DETAIL_FETCHES_PER_AGENT, f.OUTSIDE_SHARE, f.LISTED_SHARE = 10, 2, 3
f.gather_candidate_urls = lambda *_: far + near
on_list = [e["loc"] for e in near[:5]]
day = {"listings": {u: {"agent": "k", "postcode": "GU9 8AA", "status": "For Sale", "v": f.PARSER_V, "fv": f.FACTS_V,
                        "lastmod": "1", "read_at": ago(f.RECHECK_DAYS + 1)} for u in on_list}}
site = Site()
f.run_agent(site, agent, day, frozenset(on_list))
check("ten pages: five new, three on the list, two further out",
      (len(site.reads), sum(u in on_list for u in site.reads[5:8]), sum("woking" in u for u in site.reads), site.reads[0] in on_list), (10, 3, 2, False))
site = Site()
f.run_agent(site, agent, day, frozenset(on_list))
check("a second run the same day reads no more", len(site.reads), 0)
next_day(day)
f.run_agent(site, agent, day, frozenset(on_list))
check("the next day carries on", len(site.reads), 10)

f.gather_candidate_urls = lambda *_: []
site = Site(refuse=True)
f.run_agent(site, agent, state)
check("health: blocked", f.agent_health(state, [agent])["agents"][0]["verdict"], "blocked")
f.gather_candidate_urls = lambda *_: (_ for _ in ()).throw(AssertionError("asked a site that refused us"))
f.run_agent(Site(), agent, state)
check("leaves a site alone after a refusal", state["agents"]["k"]["outcome"], "blocked")
for r in state["listings"].values():
    r["seen_at"] = ago(f.KEEP_UNSEEN_DAYS + 1)
check("drops homes it can't confirm", sum(f.is_current(r) for r in state["listings"].values()), 0)
state["agents"]["k"] = {}
f.gather_candidate_urls = lambda *_: []
f.run_agent(Site(), agent, state)
check("health: broken", f.agent_health(state, [agent])["agents"][0]["verdict"], "broken")

print(f"\n{len(fails)} failed" if fails else "\nAll passed")
sys.exit(1 if fails else 0)
