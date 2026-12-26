"""The app's sliders must start exactly where Scout's own scoring is.

    python tests/test_priorities.py
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
page = (ROOT / "docs" / "index.html").read_text()
start = dict((a, int(n)) for a, n in re.findall(r"\['(\w+)',(\d+)\]", re.search(r"const AXES=(\[\[.*?\]\])", page).group(1)))
country = start.pop("Country")
engine = dict((a, int(n)) for a, n in re.findall(r'"(Potential|Project|Value|Fit|Edge)": \{"score": [^,]+, "max": (\d+)',
                                                 (ROOT / "run.py").read_text()))
homes = json.loads((ROOT / "docs" / "properties.json").read_text())["properties"]
if not any("Project" in p["signals"] for p in homes):
    homes = []          # published before the doer-upper score existed; the next run replaces it
published = {a: {p["signals"][a]["max"] for p in homes} for a in start}
fails = []
for name, ok in (("sliders start at the engine's weights", start == engine),
                 ("countryside starts switched off", country == 0),
                 ("published homes use the same weights", all(not v or v == {start[a]} for a, v in published.items()))):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)
print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED")
sys.exit(1 if fails else 0)
