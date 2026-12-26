"""Weydon distance and the doer-upper score.   python tests/test_weydon.py   (no network needed)"""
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


W = run.WEYDON
at = lambda km_north, **k: {"lat": W[0] + km_north / 111.2, "lng": W[1], **k}
near, edge, past, far, vague = at(0.5), at(4.2), at(4.6), at(9), at(1, approx_location=True)
fits = [run.school_fit(p)[0] for p in (near, edge, past, far, vague)]
check("closer to Weydon scores higher, and beyond reach drops sharply", fits[0] > fits[1] > 0.6 > 0.45 > fits[2] > fits[3] == 0, True)
check("inside or beyond last year's reach", [p["in_reach"] for p in (near, edge, past, far)], [True, True, False, False])
check("district-only homes: distance not claimed", (vague["school_km"], vague["in_reach"], fits[4]), (None, None, 0.45))

sig = lambda **p: run.project_signal(p)
check("needs work, from the agent's page", sig(watch=["needs work"])[0] >= 0.85, True)
check("needs work, from the summary", sig(description_raw="A detached home now in need of modernisation.")[1], "needs work, says the agent")
check("'fully refurbished' is not a project", sig(description_raw="A fantastic opportunity to purchase a fully refurbished cottage")[0] < 0.2, True)
check("a new build is not a project", sig(built=2019)[1], "built 2019")
check("probate leans towards a project", 0.5 < sig(flags=["probate"])[0] < 0.85, True)
check("a poor energy rating adds to it", sig(watch=["needs work"], epc_rating="F")[0] > sig(watch=["needs work"])[0] - 1e-9 and "energy rating F" in sig(epc_rating="F")[1], True)
check("nothing known sits in the middle", sig()[0], 0.35)

check("a detached bungalow is kept, a semi-detached one isn't",
      (run._excluded_type(run.dwelling_kind("Detached Bungalow")), run._excluded_type(run.dwelling_kind("Semi-Detached Bungalow"))), (False, True))

p = {"lat": near["lat"], "lng": near["lng"], "price": 600000, "watch": ["needs work"], "plot_m2": 1200, "plot_source": "agent", "flags": []}
run.score_property(p)
check("the parts add up to the score", abs(sum(p["signals"][a]["score"] for a in ("Potential", "Project", "Value", "Fit", "Edge")) * p.get("feasibility", 1.0) - p["score"]) <= 3, True)
q = dict(p, watch=["needs work", "no vehicle access"]); q.pop("signals"); run.score_property(q)
check("no vehicle access lowers the score by 15%, and says so", (abs(q["score"] - p["score"] * 0.85) <= 1, "cut by 15%" in q["signals"]["Access"]["note"]), (True, True))
check("the weights total 105", sum(p["signals"][a]["max"] for a in ("Potential", "Project", "Value", "Fit", "Edge")), 105)

print(f"\n{len(fails)} failed" if fails else "\nAll passed")
sys.exit(1 if fails else 0)
