"""Does Scout read plot sizes, warnings and selling points correctly?
Run: python tests/test_facts.py   (no network needed)

tests/facts_key.json is the answer key. In December 2026 the live pages of 72 homes from 13 agents
were read by eye; the key holds the right answers with the few words that matter from each page,
including the traps (parks, other homes, "room extends to 20 ft"). 16 of those homes were kept
back until the reader was finished, to prove it copes with pages it wasn't built on.

When Scout gets one wrong: add the words and the right answer to the key, then fix listing_facts.py."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import fetch_agents as f  # noqa: E402
import listing_facts as L  # noqa: E402
import run  # noqa: E402

fails = []


def check(name, got, want):
    ok = got == want
    if not ok:
        print(f"FAIL  {name}: got {got!r}, want {want!r}")
        fails.append(name)
    return ok


with open(os.path.join(ROOT, "tests", "facts_key.json"), encoding="utf-8") as fh:
    KEY = json.load(fh)
right = total = 0
for k in KEY:
    got = L.read_facts(k["text"])
    for fact in ("plot_m2", "built", "watch", "plus"):
        g, w = got.get(fact), k.get(fact)
        if isinstance(g, list) or isinstance(w, list):
            g, w = sorted(g or []), sorted(w or [])
        total += 1
        right += check(f"{k['home']}: {fact}", g, w)
    total += 1
    right += check(f"{k['home']}: gone", L.is_gone(k["text"]), bool(k.get("gone")))
print(f"answer key: {right} of {total} facts right, across {len(KEY)} homes")

# the ways a plot can be worded, and the ways a number of acres can be somebody else's
for text, want in (
        ("set in approximately half an acre", 2023), ("grounds of just over a third of an acre", 1349),
        ("sits on a 0.45 acre plot", 1821), ("in all about 1.25 acres", 5059), ("a plot of 5,000 sq ft", 464),
        ("plot of approximately 650 sq m", 650), ("gardens extending to 0.2 hectares", 2000), ("a quarter acre plot", 1012),
        ("close to Farnham Park's 320 acres", None), ("Alice Holt Forest covering over 2,000 acres", None),
        ("on the development known as Little Acres", None), ("bordering 5 acres of woodland owned by the National Trust", None),
        ("a garden of 100 feet", None), ("extends to 1,850 sq ft", None), ("", None)):
    check(f"plot: {text!r}", L.read_facts(text).get("plot_m2"), want)
other = "£500,000 A lovely home with a garden." + " Words about the home." * 20 + " Recent Listings A country house in 3 acres. Grade II listed."
check("another home's facts are ignored", L.read_facts(other, 500000), {"said": {}})
check("'no' means no", L.read_facts("There are no covenants. The house is not listed. Never been at auction.").get("watch"), None)

# Curchods' printed record: a flat must not pass as a house, and its map pin is used
rec = lambda **kw: "<pre>[status_text] => Array ( [0] => For Sale )" + "".join(f"\n[{k}] => Array ( [0] => {v} )" for k, v in kw.items()) + "</pre>"
r = f.printed_record(rec(type="flatApartment", style="GFLR", beds="3", latitude="51.205693", longitude="-0.782369"))
check("ground floor flat is a flat", (r.get("type"), r.get("lat")), ("Apartment/Flat", 51.205693))
check("detached house stays one", f.printed_record(rec(type="house", style="DET")).get("type"), "Detached")
gone = f.extract_listing("<h1>Petworth Road, Witley</h1><p>£525,000</p><p>Sorry, we no longer hold details for this property</p>", "https://x/y")
check("a home the agent took down is withdrawn", gone.get("status"), "Withdrawn")
check("and never listed", "Withdrawn" in run.UNAVAILABLE, True)

# whose plot is it?
run._NEAR.update({(51200, -801): [(51.2005, -0.8005)]})
house, centre = (51.2005, -0.8005), (51.2010, -0.8010)
check("pin on an address counts", run.pin_on_house(*house, centre), True)
check("pin 10 m off doesn't", run.pin_on_house(51.20059, -0.8005, centre), False)
check("pin on the postcode's centre doesn't", run.pin_on_house(*house, house), False)
check("pin with no full postcode doesn't", run.pin_on_house(*house, None), False)
check("unless that agent's pins are always right", run.pin_on_house(*house, house, "Andrew Lodge"), True)
par = {"a": 1829}
check("the agent's own figure wins", run.own_plot({"plot_stated": 1821}, par), (1821, "agent", par))
check("a parcel that disagrees isn't used", run.own_plot({"plot_stated": 1133}, {"a": 2428}), (1133, "agent", None))
check("a good pin confirms the plot", run.own_plot({"pin_on_house": True}, par), (1829, "pin", par))
check("otherwise it's only a maybe", run.own_plot({}, par), (1829, None, par))
check("street-only address isn't proof", run.own_plot({"precise_location": True, "address": "Aveley Close, Farnham"}, par)[1], None)

check("the daily check counts agreement", run.plot_check([
    {"plot_stated": 1821, "plot_measured": 1829, "plot_m2": 1821, "plot_source": "agent"},
    {"plot_stated": 1133, "plot_measured": 2428, "plot_m2": 1133, "plot_source": "agent"}, {"plot_m2": 400}]),
    {"checked": 2, "agree": 1, "sources": {"agent": 2, "not confirmed": 1}})
print(f"\n{len(fails)} failed" if fails else "\nAll passed")
sys.exit(1 if fails else 0)
