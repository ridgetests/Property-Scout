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

#            price   beds type             status      postcode
EXPECT = {
    "trueman_grundy":         (419000, 3, "Semi-Detached", "Sold", "GU9 8TQ"),
    "andrew_lodge":           (400000, 2, "Terraced", "Sold STC", "GU10 4BJ"),
    "warren_powell_richards": (350000, 2, "Terraced", None, "GU7 1PL"),
    "bridges":                (550000, 3, "Semi-Detached", None, "GU9 8NX"),
    "keats_fearn":            (800000, 3, "Detached", None, "GU9 8HF"),
    "curchods":               (175000, 3, "End Terrace", "Sold", "GU9 0NL"),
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


def check(name, got, want):
    ok = got == want
    print(("ok    " if ok else "FAIL  ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


for agent, want in EXPECT.items():
    with open(os.path.join(ROOT, "tests", "pages", agent + ".html"), encoding="utf-8") as fh:
        r = f.extract_listing(fh.read(), "https://x/" + agent)
    got = (r.get("price"), r.get("beds"), r.get("type"), r.get("status"), r.get("postcode"))
    check("reads " + agent, got, want)

A = {a["key"]: a for a in f.AGENTS}
for agent, urls in URLS.items():
    check("links " + agent, [f._looks_like_detail(u, A[agent]["detail_patterns"]) for u, _ in urls], [w for _, w in urls])
check("sold beats 'for sale' wording", [f.status_from(t) for t in ("3 bed house for sale", "For Sale", "2 Beds - House - For Sale",
      "Sold 3 bed house for sale", "Sold as seen")], [None, "For Sale", "For Sale", "Sold", None])
check("whole words only", [f.guess_type(t) for t in ("Barnstaple, Devon", "Highland Road", "mid-terrace home")],
      [None, None, "Terraced"])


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


agent = {"key": "k", "name": "K", "prefer": "farnham", "detail_patterns": [r"/home/"], "expect": 50}
far = [{"loc": f"https://x/home/woking-{i}", "lastmod": "1"} for i in range(500)]
near = [{"loc": f"https://x/home/farnham-{i}", "lastmod": "1"} for i in range(60)]
f.gather_candidate_urls = lambda *_: far + near
state = {}
site = Site()
f.run_agent(site, agent, state)
check("reads the patch first", all("farnham" in u for u in site.reads) and len(site.reads) == f.MAX_DETAIL_FETCHES_PER_AGENT, True)
site = Site()
f.run_agent(site, agent, state)
check("then finishes the patch, few others", (sum("farnham" in u for u in site.reads), sum("woking" in u for u in site.reads)),
      (60 - f.MAX_DETAIL_FETCHES_PER_AGENT, f.MAX_OUTSIDE_PATCH))
h = f.agent_health(state, [agent])["agents"][0]
check("health: all found and complete", (h["found"], h["unread"], h["verdict"]), (60, 0, "good"))
for r in state["listings"].values():
    r["read_at"] = ago(f.RECHECK_DAYS + 1)
site = Site()
f.run_agent(site, agent, state)
check("re-reads old patch homes", sum("farnham" in u for u in site.reads), f.MAX_DETAIL_FETCHES_PER_AGENT)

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
