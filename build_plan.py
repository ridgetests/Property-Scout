"""Builds docs/plan.dat: the app's own map, drawn like an architect's plan.

Every building and plot outline Scout already holds, packed small enough for a phone
(about a megabyte). Run it again whenever building_polygons or plots_waverley change:

    python build_plan.py

Layout, little-endian, the whole file gzipped:
    'PLN1', buildings, plots, lat0, lng0  (5 x int32; origin in 1e-5 degrees)
    then for buildings, then plots:
        points per outline   uint16 x n
        first point          uint16 x 2n   (offset from origin)
        steps to next point  int16 x 2(points - n)
    then one byte per plot: 0 small, 1 over 380 m2, 2 over 1,000, 3 a field (over 4,000)
"""
import gzip
import json
import struct
from array import array
from pathlib import Path

ROOT = Path(__file__).parent
Q = 1e5                       # about 1 m of latitude, 0.7 m of longitude


def _simplify(pts, tol):
    """Douglas-Peucker on integer points; tol in the same units."""
    if len(pts) < 5:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (ax, ay), (bx, by) = pts[a], pts[b]
        dx, dy = bx - ax, by - ay
        norm = (dx * dx + dy * dy) ** .5 or 1
        far, at = 0, None
        for i in range(a + 1, b):
            d = abs(dy * (pts[i][0] - ax) - dx * (pts[i][1] - ay)) / norm
            if d > far:
                far, at = d, i
        if at is not None and far > tol:
            keep[at] = True
            stack += [(a, at), (at, b)]
    return [p for p, k in zip(pts, keep) if k]


def _ring(r, lat0, lng0, tol):
    pts = [(round(la * Q) - lat0, round(lo * Q) - lng0) for la, lo in r]
    if pts[0] == pts[-1]:
        pts = pts[:-1]
    out = [pts[0]]
    for p in pts[1:]:
        if p != out[-1]:
            out.append(p)
    half = len(out) // 2            # simplify as two halves, so a closed ring keeps its shape
    if len(out) > 8:
        out = _simplify(out[:half + 1], tol)[:-1] + _simplify(out[half:] + [out[0]], tol)[:-1]
    return out if len(out) >= 3 else None


def _pack(rings):
    counts, starts, steps = array("H"), array("H"), array("h")
    for pts in rings:
        counts.append(len(pts))
        starts.extend(pts[0])
        for (a, b), (c, d) in zip(pts, pts[1:]):
            steps.extend((max(-32767, min(32767, c - a)), max(-32767, min(32767, d - b))))
    return counts.tobytes() + starts.tobytes() + steps.tobytes()


def build(out=ROOT / "docs" / "plan.dat"):
    bld = json.load(gzip.open(ROOT / "building_polygons.json.gz", "rt"))["buildings"]
    plots = json.load(gzip.open(ROOT / "plots_waverley.json.gz", "rt"))["parcels"]
    lat0 = round(min(min(x["b"][0] for x in bld), min(x["b"][0] for x in plots)) * Q) - 10
    lng0 = round(min(min(x["b"][2] for x in bld), min(x["b"][2] for x in plots)) * Q) - 10
    b_rings = [r for r in (_ring(x["r"], lat0, lng0, .6) for x in bld) if r]
    p_rings, p_class = [], bytearray()
    for x in sorted(plots, key=lambda x: -x["a"]):        # fields first, so houses draw on top
        if x["a"] < 25:
            continue
        r = _ring(x["r"], lat0, lng0, 1.6)
        if r and len(r) < 65000:
            p_rings.append(r)
            a = x["a"]
            p_class.append(3 if a >= 4000 else 2 if a >= 1000 else 1 if a >= 380 else 0)
    raw = (b"PLN1" + struct.pack("<4i", len(b_rings), len(p_rings), lat0, lng0)
           + _pack(b_rings) + _pack(p_rings) + bytes(p_class))
    out.write_bytes(gzip.compress(raw, 9, mtime=0))
    return {"buildings": len(b_rings), "plots": len(p_rings),
            "points": sum(map(len, b_rings)) + sum(map(len, p_rings)),
            "kb": round(out.stat().st_size / 1024)}


if __name__ == "__main__":
    print(build())
