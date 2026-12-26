"""Does Scout read Rightmove's alert emails correctly?
Run: python tests/test_alerts.py   (no network needed)

tests/alerts/ holds three real alerts from 2026 with everything personal removed."""
import json
import os
import re
import sys
from datetime import date
from email.message import EmailMessage

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import fetch_alerts as a  # noqa: E402
import run  # noqa: E402

fails = []


def check(name, got, want):
    if got != want:
        print(f"FAIL  {name}: got {got!r}, want {want!r}")
        fails.append(name)


def page(n):
    with open(os.path.join(ROOT, "tests", "alerts", n + ".html"), encoding="utf-8") as f:
        return f.read()


KEYS = ("id", "price", "price_qualifier", "beds", "type", "address", "postcode", "agent", "reduced")
got = lambda n: [tuple(h[k] for k in KEYS) for h in a.parse_alert(page(n), "2026-12-01")]
check("reduced alert", got("reduced"), [
    ("94087179", 675000, "Offers in Excess of", 3, "Semi-detached house", "Middle Bourne Lane, Lower Bourne, Farnham, GU10", "GU10", "Keats Fearn", True),
    ("93652992", 390000, "Guide Price", 3, "End of terrace house", "Arthur Close, Farnham, Surrey, GU9", "GU9", "Bourne Estate Agents", True)])
check("new home alert", got("added"), [
    ("96373704", 725000, "Guide Price", 4, "Detached house", "Green Lane, FARNHAM, GU9", "GU9", "Keats Fearn", False)])
check("land and commercial are skipped", got("commercial"), [])
check("photos belong to their home", [h["id"] in h["photo"] for n in ("reduced", "added") for h in a.parse_alert(page(n), "x")], [True] * 3)
check("rubbish is harmless", (a.parse_alert("", "x"), a.parse_alert("<p>hello</p>", "x")), ([], []))

evil = page("added").replace("Keats Fearn, Farnham", "&lt;img src=x onerror=alert(1)&gt;, Farnham")
check("code hidden in an email is made harmless", [c for c in "<>" if c in a.parse_alert(evil, "x")[0]["agent"]], [])

# who sent it, and when
direct, stranger = EmailMessage(), EmailMessage()
direct["From"], direct["Date"] = "Rightmove <property@alert.rightmove.co.uk>", "Sat, 26 Dec 2026 07:10:00 +0000"
stranger["From"] = "x@rightmove.co.uk.example.com"
check("straight from Rightmove", a.is_alert(direct, ""), True)
check("forwarded", a.is_alert(EmailMessage(), page("added")), True)
check("somebody else", a.is_alert(stranger, "<p>see rightmove.co.uk</p>"), False)
check("forwarded date", a.sent_on(direct, page("reduced")), "2026-11-18")
check("direct date", a.sent_on(direct, "<p>hi</p>"), "2026-12-26")

# remembering homes from one run to the next
home = a.parse_alert(page("added"), "2026-12-11")[0]
one = a.merge({}, [home], date(2026, 12, 12))
two = a.merge(one, [{**home, "price": 700000, "reduced": True, "seen": "2026-12-20"}], date(2026, 12, 21))["96373704"]
check("price drop remembered", (two["price"], two["previous_price"], two["first_seen"], two["reduced"]), (700000, 725000, "2026-12-11", True))
late = a.merge({"96373704": two}, [home], date(2026, 12, 21))["96373704"]
check("an old email can't undo it", late["price"], 700000)
check("old homes are let go", a.merge(one, [], date(2027, 3, 1)), {})

# joining Scout's list
al = [run.alert_to_property({**h, "first_seen": "2026-12-01"}) for n in ("reduced", "added") for h in a.parse_alert(page(n), "2026-12-01")]
check("types", [p["property_type"] for p in al], ["semi", "terrace", "detached"])
check("agent names match Scout's", [p["source"]["agent"] for p in al], ["Keats Fearn", "Bourne", "Keats Fearn"])
site = run.agent_to_property({"address": "Arthur Close, GU9", "postcode": "GU9 8PE", "price": 375000, "beds": 3, "type": "End Terrace", "source": "Bourne", "link": "x"})
check("known home is dropped", [p["street"] for p in run.drop_known_alerts(al, [site])], ["Middle Bourne Lane", "Green Lane"])
other = run.agent_to_property({"address": "Green Lane, GU9", "postcode": "GU9 9JJ", "price": 1200000, "beds": 4, "type": "Detached", "source": "Bridges", "link": "y"})
check("a different home on the same road stays", len(run.drop_known_alerts(al, [other])), 3)

# this repo is public: nothing about the person may be in it
saved = os.path.join(ROOT, "alert_listings.json")
text = (open(saved, encoding="utf-8").read() if os.path.exists(saved) else "") + page("reduced") + page("added") + page("commercial")
check("nothing personal is stored", re.findall(r"@(?!example\.com|alert\.rightmove|rightmove)[\w.]+|clicks\.rightmove|csg=|cid=", text), [])

print("all alert checks passed" if not fails else f"{len(fails)} failed")
sys.exit(bool(fails))
