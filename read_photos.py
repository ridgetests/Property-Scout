#!/usr/bin/env python3
"""Does a home look dated? A free, open image model looks at each listed home's photos.

The model is OpenAI's CLIP (ViT-B/32) run on the workflow's own machine through open_clip: no
account, no key, nothing sent to anyone. Each photo is compared with plain descriptions. Only photos
taken indoors count: gardens, plans and energy charts say little about the work a house needs.

Tested in December 2026 on 37 homes from 7 agents judged by eye (9 needing work, 11 in between, 17
modern). The first wording ranked a home needing work above a modern one 93% of the time; this one
did every time, and got all 67 pairs from the same agent right. Bigger models were no better.
Then, with nothing changed, on 27 homes it had never seen: 97%. It called 7 dated (4 were part-dated
by eye, 3 needed work), no modern home dated, and no home needing work modern.
It sees decor, not damp or wiring, and a period cottage can look "dated" when it's just old.

Writes docs/photo_read.json. A home whose photos can't be fetched is left for another day.
"""
from __future__ import annotations

import io
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "docs" / "photo_read.json"
PER_HOME, MAX_HOMES, V = 10, 40, 2
MIN_INDOORS = 3
DATED_AT, MODERN_AT = 0.45, -0.45           # set on the 37 homes, before looking at any others

INDOORS = ["a kitchen", "a bathroom", "a living room", "a bedroom", "an empty room", "a hallway"]
ELSEWHERE = ["the front of a house", "a back garden", "a street or view", "a floor plan", "a floor plan drawing", "a map",
             "an aerial photograph from high above", "a company logo", "an energy rating chart"]
DATED = ["a 1970s kitchen with old wooden cupboards", "a kitchen that needs replacing", "an old bathroom with a pink or green suite",
         "a bathroom that needs replacing", "a room with swirly patterned carpet", "a room with woodchip or floral wallpaper",
         "a room with an old gas fire", "an unmodernised room that needs redecorating", "an empty dated room"]
MODERN = ["a sleek modern kitchen with an island", "a newly fitted shaker kitchen", "a luxury modern bathroom with large tiles",
          "a new white bathroom", "a stylish newly decorated room", "a room with new wooden floors and neutral walls"]


def judge(sims: dict) -> dict:
    """One photo. sims: how close it is to each description."""
    inside = max(sims[t] for t in INDOORS) > max(sims[t] for t in ELSEWHERE)
    if not inside:
        return {"room": None, "s": None}
    gap = sum(sims[t] for t in DATED) / len(DATED) - sum(sims[t] for t in MODERN) / len(MODERN)
    return {"room": max(INDOORS, key=sims.get).split(" ", 1)[1], "s": round(100 * gap, 2)}


def summarise(photos: list[dict]) -> dict:
    """One answer for the home. Needs three indoor photos to say anything."""
    rooms = [p for p in photos if p["room"]]
    out = {"v": V, "n": len(rooms), "s": None, "look": None}
    if len(rooms) >= MIN_INDOORS:
        out["s"] = round(sum(p["s"] for p in rooms) / len(rooms), 2)
        out["look"] = "dated" if out["s"] >= DATED_AT else "modern" if out["s"] <= MODERN_AT else "mixed"
        out["rooms"] = sorted({p["room"] for p in rooms if p["s"] >= DATED_AT and p["room"] in ("kitchen", "bathroom")})
    return out


def agreement(rows: list[tuple]) -> dict:
    """rows: (agent says needs work?, dated score). How often does a dated-looking home rank above a done-up one?"""
    yes, no = [d for w, d in rows if w is True and d is not None], [d for w, d in rows if w is False and d is not None]
    pairs = [(a, b) for a in yes for b in no]
    right = sum(a > b for a, b in pairs) + 0.5 * sum(a == b for a, b in pairs)
    return {"needs_work": len(yes), "done_up": len(no), "ranked_right": round(right / len(pairs), 2) if pairs else None}


class Looker:
    """The model, loaded once."""

    def __init__(self):
        import open_clip
        import torch
        self.torch = torch
        self.model, _, self.prep = open_clip.create_model_and_transforms("ViT-B-32", pretrained="openai")
        self.model.eval()
        self.words = INDOORS + ELSEWHERE + DATED + MODERN
        with torch.no_grad():
            t = self.model.encode_text(open_clip.get_tokenizer("ViT-B-32")(["a photo of " + w for w in self.words]))
            self.text = t / t.norm(dim=-1, keepdim=True)

    def look(self, image_bytes: bytes) -> dict:
        from PIL import Image
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        img.thumbnail((640, 640))
        with self.torch.no_grad():
            f = self.model.encode_image(self.prep(img).unsqueeze(0))
            f = f / f.norm(dim=-1, keepdim=True)
            return judge(dict(zip(self.words, (f @ self.text.T)[0].tolist())))


_hosts: dict = {}


def may_fetch(fx, u: str) -> bool:
    """Robots, as Scout reads them everywhere else, with one addition: Amazon's file store answers
    "AccessDenied" for a robots file that doesn't exist, which isn't a refusal. A server error on
    the robots file means leave the site alone and try another day."""
    import fetch_agents as f
    host = u.split("/")[2]
    if host not in _hosts:
        try:
            g = f.requests.get(f"https://{host}/robots.txt", timeout=15, headers={"User-Agent": f.USER_AGENT})
            _hosts[host] = ("error" if g.status_code >= 500 or g.status_code == 429 else
                            "none" if g.status_code == 403 and "AmazonS3" in (g.headers.get("server") or "") and "AccessDenied" in g.text else "ask")
        except Exception:
            _hosts[host] = "error"
        if _hosts[host] == "error":
            print(f"   {host}: no usable robots file today, so left alone")
    return _hosts[host] == "none" or (_hosts[host] == "ask" and fx.allowed(u))


def fingerprint(image_bytes: bytes) -> int:
    """The same picture at another size gives the same number, or very nearly."""
    from PIL import Image
    px = list(Image.open(io.BytesIO(image_bytes)).convert("L").resize((8, 8)).getdata())
    mid = sum(px) / 64
    return sum(1 << i for i, v in enumerate(px) if v > mid)


def distinct(photos: list[bytes]) -> list[bytes]:
    out, marks = [], []
    for b in photos:
        try:
            m = fingerprint(b)
        except Exception:
            continue
        if all(bin(m ^ k).count("1") > 3 for k in marks):
            marks.append(m)
            out.append(b)
    return out


def fetch_photo(fx, u: str):
    import fetch_agents as f
    if fx.is_dead(u) or not may_fetch(fx, u):
        return None
    try:
        g = f.requests.get(u, timeout=20, headers={"User-Agent": f.USER_AGENT})
        time.sleep(0.5)
        if g.status_code in (403, 429):
            fx.kill(u, f"photo returned {g.status_code}")
            return None
        return g.content if g.ok and len(g.content) > 5000 else None
    except Exception:
        return None


def to_do(homes: list[dict], done: dict) -> list[dict]:
    """Homes with photos and no answer yet. One that couldn't be judged gets three tries."""
    def settled(d):
        return d.get("v") == V and (d.get("look") or d.get("tries", 1) >= 3)
    return [p for p in homes if (p.get("media") or {}).get("photos") and not settled(done.get(p["id"], {}))][:MAX_HOMES]


def main():
    homes = json.loads((ROOT / "docs" / "properties.json").read_text())["properties"]
    try:
        done = json.loads(OUT.read_text())["homes"]
    except (OSError, ValueError, KeyError):
        done = {}
    todo = to_do(homes, done)
    if "--count" in sys.argv:                            # so the nightly run only installs the model when there's work
        print(len(todo))
        return
    import fetch_agents as f
    import run
    print(f"- photos: {len(todo)} home(s) to look at, {len(done)} already done")
    eye, fx = (Looker() if todo else None), f.Fetcher()
    for p in todo:
        got = distinct([b for b in (fetch_photo(fx, u) for u in p["media"]["photos"][:PER_HOME]) if b])
        seen = []
        for b in got:
            try:
                seen.append(eye.look(b))
            except Exception as e:
                print(f"   photo skipped ({type(e).__name__})")
        if got:
            done[p["id"]] = {**summarise(seen), "tries": done.get(p["id"], {}).get("tries", 0) + 1}
    rows = []
    for p in homes:
        d = done.get(p["id"])
        if not d:
            continue
        desc = p.get("description_raw") or ""
        says = True if "needs work" in (p.get("watch") or []) or run._NEEDS_WORK_RE.search(desc) else \
            False if run._DONE_UP_RE.search(desc) or (p.get("built") or 0) >= 2010 else None
        rows.append((says, d["s"]))
        print(f"   {str(d['s']):>6} {str(d['look']):7} {d['n']} indoors  agent: {'needs work' if says else 'done up' if says is False else '-':10} {p['address'][:44]}")
    print(f"- photos against the agents' words: {agreement(rows)}")
    ids = {p["id"] for p in homes}
    OUT.write_text(json.dumps({"v": V, "homes": {k: v for k, v in done.items() if k in ids}}, separators=(",", ":")))


if __name__ == "__main__":
    main()
