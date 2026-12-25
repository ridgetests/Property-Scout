"""The app's own map (docs/plan.dat) must be readable and in step with the data it is made from.

    python tests/test_plan.py
"""
import gzip
import os
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import build_plan  # noqa: E402

fails = []


def check(name, got, want=True):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"\n       got  {got!r}\n       want {want!r}"))
    if not ok:
        fails.append(name)


packed = (ROOT / "docs" / "plan.dat").read_bytes()
raw = gzip.decompress(packed)
check("starts with the plan's marker", raw[:4], b"PLN1")
n_b, n_p, lat0, lng0 = struct.unpack("<4i", raw[4:20])
check("has the buildings and plots", n_b > 40000 and n_p > 25000)
check("is anchored near Farnham", 51.0 < lat0 / 1e5 < 51.3 and -1.0 < lng0 / 1e5 < -0.5)
check("small enough for a phone (under 2 MB)", len(packed) < 2_000_000)
counts = struct.unpack(f"<{n_b}H", raw[20:20 + 2 * n_b])
check("every building has at least three corners", min(counts) >= 3)
with tempfile.TemporaryDirectory() as d:
    build_plan.build(Path(d) / "plan.dat")
    check("matches the building and plot files (run build_plan.py if not)",
          gzip.decompress((Path(d) / "plan.dat").read_bytes()) == raw)   # packing differs by machine; contents must not
page = (ROOT / "docs" / "index.html").read_text()
check("the app loads it, and falls back to a stock map", "plan.dat?v=" in page and "basemaps.cartocdn.com" in page)
check("the app keeps it for offline", "/plan.dat" in (ROOT / "docs" / "sw.js").read_text())

print("\n" + ("ALL PASSED" if not fails else f"{len(fails)} FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
