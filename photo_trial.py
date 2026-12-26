"""Trial only: gather photos of homes whose agents call them dated or done up, and turn each photo
into model numbers (embeddings) so different ways of judging them can be compared without fetching
anything again. Saves no photos. Run by photos.yml with mode=gather."""
import html, io, json, re, time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import fetch_agents as f
import read_photos as R
import run

PER_AGENT, PHOTOS = 9, 10
MODELS = [("ViT-B-32", "openai"), ("ViT-L-14", "openai"), ("ViT-B-16-SigLIP", "webli")]
PROMPTS = [d for _, d, _ in R.ROOMS] + [m for _, _, m in R.ROOMS] + R.NOT_PHOTOS + [
    "a kitchen", "a bathroom", "a living room", "a bedroom", "the front of a house", "a back garden", "an empty room", "a hallway", "a street or view", "a floor plan",
    "a 1970s kitchen with old wooden cupboards", "a kitchen that needs replacing", "a sleek modern kitchen with an island", "a newly fitted shaker kitchen",
    "an old bathroom with a pink or green suite", "a bathroom that needs replacing", "a luxury modern bathroom with large tiles", "a new white bathroom",
    "a room with swirly patterned carpet", "a room with woodchip or floral wallpaper", "a room with an old gas fire", "an unmodernised room that needs redecorating",
    "a stylish newly decorated room", "a room with new wooden floors and neutral walls", "an empty dated room", "a house in need of modernisation", "a newly renovated house",
    "a run-down house", "an overgrown garden", "a landscaped modern garden", "a new build house"]


def label(r):
    t, ty = html.unescape(str(r.get("desc") or "")), str(r.get("type") or "")
    if re.search(r"flat|apartment|land|plot", ty, re.I) or not r.get("link"):
        return None
    nw = "needs work" in ((r.get("facts") or {}).get("watch") or []) or bool(run._NEEDS_WORK_RE.search(t))
    du = bool(run._DONE_UP_RE.search(t))
    return None if nw == du else int(nw)


def main():
    pick, n = defaultdict(list), Counter()
    for r in json.load(open("agent_listings.json")):
        y = label(r)
        if y is not None and n[(r["source"], y)] < PER_AGENT:
            n[(r["source"], y)] += 1
            pick[r["source"]].append((r, y))
    print("- homes picked:", dict(Counter(y for v in pick.values() for _, y in v)))

    log = []

    def pages(item):
        src, rows = item
        fx, out = f.Fetcher(), []
        for r, y in rows:                                   # one site at a time, at its own crawl delay
            resp = fx.get(r["link"])
            if resp is None:
                continue
            urls = f.photos(resp.text, r["link"], PHOTOS)
            shots = []
            why = Counter()
            for u in urls:
                if fx.is_dead(u) or not R.allowed(u):
                    why["robots"] += 1
                    continue
                try:
                    g = f.requests.get(u, timeout=20, headers={"User-Agent": R.UA})
                    if g.ok and len(g.content) > 5000:
                        shots.append((u, g.content))
                    else:
                        why[f"http {g.status_code}, {len(g.content)} bytes"] += 1
                except Exception as e:
                    why[type(e).__name__] += 1
                time.sleep(0.5)
            r["_urls"] = urls
            log.append((src, len(urls), len(shots), dict(why), urls[0].split("/")[2] if urls else ""))
            out.append((r, y, shots))
        return out
    with ThreadPoolExecutor(8) as pool:
        homes = [h for part in pool.map(pages, pick.items()) for h in part]
    print("- pages read:", len(homes), "with 3+ photos:", sum(len(s) >= 3 for *_, s in homes), "photos:", sum(len(s) for *_, s in homes))

    seen = defaultdict(lambda: [0, 0, 0, Counter(), ""])
    for src, a, b, why, host in log:
        s = seen[src]; s[0] += 1; s[1] += a; s[2] += b; s[3].update(why); s[4] = s[4] or host
    for src, s in seen.items():
        print(f"-   {src}: {s[0]} pages, {s[1]} photo links, {s[2]} fetched, {dict(s[3])} {s[4]}")
    json.dump([{"src": r["source"], "y": y, "link": r["link"], "urls": r["_urls"]} for r, y, _ in homes], open("photo_urls.json", "w"))

    for host in sorted({u.split("/")[2] for r, *_ in homes for u in r["_urls"][:1]}):
        try:
            g = f.requests.get(f"https://{host}/robots.txt", timeout=15, headers={"User-Agent": R.UA})
            print(f"-   robots {host}: {g.status_code} {g.headers.get('server')} {g.text[:110]!r}")
        except Exception as e:
            print(f"-   robots {host}: {type(e).__name__}")

    import open_clip
    import torch
    from PIL import Image
    ims, meta = [], []
    for i, (r, y, shots) in enumerate(homes):
        for u, b in shots:
            try:
                im = Image.open(io.BytesIO(b)).convert("RGB"); im.thumbnail((640, 640)); ims.append(im); meta.append((i, u))
            except Exception:
                pass
    save = {}
    for name, pre in MODELS:
        t0 = time.time()
        try:
            m, _, prep = open_clip.create_model_and_transforms(name, pretrained=pre); m.eval(); tok = open_clip.get_tokenizer(name)
            with torch.no_grad():
                X = torch.cat([m.encode_image(torch.stack([prep(x) for x in ims[k:k + 16]])) for k in range(0, len(ims), 16)])
                T = m.encode_text(tok(["a photo of " + p for p in PROMPTS]))
            save["X_" + name] = (X / X.norm(dim=-1, keepdim=True)).numpy().astype("float16")
            save["T_" + name] = (T / T.norm(dim=-1, keepdim=True)).numpy().astype("float32")
            print(f"- {name}: {len(ims)} photos in {time.time() - t0:.0f}s")
        except Exception as e:
            print(f"- {name} failed: {type(e).__name__}: {e}")
    np.savez_compressed("photo_trial.npz", home=np.array([i for i, _ in meta]), **save)
    json.dump({"prompts": PROMPTS, "urls": [u for _, u in meta],
               "homes": [{"src": r["source"], "y": y, "link": r["link"], "address": r["address"], "type": r.get("type"), "beds": r.get("beds"), "price": r.get("price")} for r, y, _ in homes]},
              open("photo_trial.json", "w"))


if __name__ == "__main__":
    main()
