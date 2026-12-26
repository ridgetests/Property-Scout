#!/usr/bin/env python3
"""Does a home look dated? A free, open image model looks at each listed home's photos.

A TRIAL: it runs from its own button (Actions > "Read photos (trial)"), not in the nightly run, and
its answers don't touch the score yet. It writes docs/photo_read.json and prints how well it agrees
with the agents' own words ("in need of modernisation" against "newly refurbished").

The model is OpenAI's CLIP (ViT-B/32) run on the workflow's own machine through open_clip: no
account, no key, nothing sent to anyone. It compares each photo with plain descriptions and says
which it is closest to. Photos are fetched once per home, a second apart, where the site allows it.
"""
from __future__ import annotations

import io
import json
import re
import sys
import time
from pathlib import Path
from urllib import robotparser
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "docs" / "photo_read.json"
PER_HOME, MAX_HOMES, V = 6, 80, 1
UA = "PropertyScout/1.0 (personal, non-commercial; one reader)"

# (kind, dated description, modern description). The model picks the closest of all of these.
ROOMS = [
    ("kitchen", "a dated old-fashioned kitchen with worn cupboards", "a modern newly fitted kitchen"),
    ("bathroom", "a dated bathroom with an old coloured suite", "a modern new bathroom"),
    ("room", "a tired dated room with old carpet and patterned wallpaper", "a freshly decorated modern room"),
    ("outside", "a neglected house with peeling paint and an overgrown garden", "a smart well-kept house and garden"),
]
NOT_PHOTOS = ["a floor plan drawing", "a map", "an aerial photograph from high above", "a company logo", "an energy rating chart"]


def summarise(per_photo: list[dict]) -> dict:
    """One answer for the home from its photos. Needs three real photos to say anything."""
    real = [p for p in per_photo if p["kind"]]
    if len(real) < 3:
        return {"v": V, "n": len(real), "dated": None, "seen": []}
    dated = sum(p["dated"] for p in real) / len(real)
    worst = sorted(real, key=lambda p: -p["dated"])[:2]
    return {"v": V, "n": len(real), "dated": round(dated, 2),
            "seen": [f"{p['kind']} looks {'dated' if p['dated'] >= 0.5 else 'modern'}" for p in worst]}


def agreement(rows: list[tuple]) -> dict:
    """rows: (agent says needs work?, dated score). How often does a dated-looking home rank above a done-up one?"""
    yes, no = [d for w, d in rows if w is True and d is not None], [d for w, d in rows if w is False and d is not None]
    pairs = [(a, b) for a in yes for b in no]
    right = sum(a > b for a, b in pairs) + 0.5 * sum(a == b for a, b in pairs)
    return {"needs_work": len(yes), "done_up": len(no), "ranked_right": round(right / len(pairs), 2) if pairs else None,
            "avg_needs_work": round(sum(yes) / len(yes), 2) if yes else None, "avg_done_up": round(sum(no) / len(no), 2) if no else None}


class Looker:
    """The model, loaded once."""

    def __init__(self):
        import open_clip
        import torch
        self.torch = torch
        self.model, _, self.prep = open_clip.create_model_and_transforms("ViT-B-32", pretrained="openai")
        self.model.eval()
        tok = open_clip.get_tokenizer("ViT-B-32")
        self.labels = [(k, True, d) for k, d, _ in ROOMS] + [(k, False, m) for k, _, m in ROOMS] + [(None, None, t) for t in NOT_PHOTOS]
        with torch.no_grad():
            t = self.model.encode_text(tok(["a photo of " + x[2] for x in self.labels]))
            self.text = t / t.norm(dim=-1, keepdim=True)

    def look(self, image_bytes: bytes) -> dict:
        from PIL import Image
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        with self.torch.no_grad():
            f = self.model.encode_image(self.prep(img).unsqueeze(0))
            f = f / f.norm(dim=-1, keepdim=True)
            p = (100.0 * f @ self.text.T).softmax(dim=-1)[0].tolist()
        best = max(range(len(p)), key=p.__getitem__)
        kind = self.labels[best][0]
        if kind is None:
            return {"kind": None, "dated": None}
        old = sum(x for x, l in zip(p, self.labels) if l[1] is True)
        new = sum(x for x, l in zip(p, self.labels) if l[1] is False)
        return {"kind": kind, "dated": round(old / (old + new), 3)}


_robots: dict = {}


def allowed(url: str) -> bool:
    host = urlparse(url).scheme + "://" + urlparse(url).netloc
    if host not in _robots:
        rp = robotparser.RobotFileParser(host + "/robots.txt")
        try:
            rp.read()
        except Exception:
            rp = None                                   # no robots file to read: treat as allowed
        _robots[host] = rp
    return _robots[host] is None or _robots[host].can_fetch(UA, url)


def main():
    import requests
    import run
    homes = json.loads((ROOT / "docs" / "properties.json").read_text())["properties"]
    try:
        done = json.loads(OUT.read_text())["homes"]
    except (OSError, ValueError, KeyError):
        done = {}
    todo = [p for p in homes if (p.get("media") or {}).get("photos") and p.get("in_reach") is not False
            and done.get(p["id"], {}).get("v") != V][:MAX_HOMES]
    print(f"- photos: {len(todo)} home(s) to look at, {len(done)} already done")
    if todo:
        eye = Looker()
    for p in todo:
        seen = []
        for u in p["media"]["photos"][:PER_HOME]:
            if not allowed(u):
                continue
            try:
                r = requests.get(u, timeout=20, headers={"User-Agent": UA})
                if r.ok and len(r.content) > 5000:
                    seen.append(eye.look(r.content))
            except Exception as e:
                print(f"   photo skipped ({type(e).__name__})")
            time.sleep(1.0)
        done[p["id"]] = summarise(seen)
    rows = []
    for p in homes:
        got = done.get(p["id"])
        if not got:
            continue
        desc = p.get("description_raw") or ""
        says = True if "needs work" in (p.get("watch") or []) or run._NEEDS_WORK_RE.search(desc) else \
            False if run._DONE_UP_RE.search(desc) or (p.get("built") or 0) >= 2010 else None
        rows.append((says, got["dated"]))
        print(f"   {got['dated']}  {'needs work' if says else 'done up' if says is False else '-':10}  {p['address'][:44]}  {got['seen']}")
    score = agreement(rows)
    print(f"- photos against the agents' words: {score}")
    OUT.write_text(json.dumps({"v": V, "agreement": score, "homes": done}, separators=(",", ":")))


if __name__ == "__main__":
    main()
