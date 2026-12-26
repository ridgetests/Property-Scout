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


def may_fetch(fx, u):
    """Robots as Scout reads them, with one addition: Amazon's file store answers 403 'AccessDenied' for a
    robots file that doesn't exist, which isn't a refusal. A server error on robots means leave it alone."""
    host = u.split("/")[2]
    if host not in ROBOTS:
        try:
            g = f.requests.get(f"https://{host}/robots.txt", timeout=15, headers={"User-Agent": f.USER_AGENT})
            if g.status_code >= 500 or g.status_code == 429:
                ROBOTS[host] = "error"
            elif g.status_code == 403 and "AmazonS3" in (g.headers.get("server") or "") and "AccessDenied" in g.text:
                ROBOTS[host] = "none"
            else:
                ROBOTS[host] = "scout"
        except Exception:
            ROBOTS[host] = "error"
        print(f"-   robots {host}: {ROBOTS[host]}")
    return ROBOTS[host] == "none" or (ROBOTS[host] == "scout" and fx.allowed(u))


ROBOTS = {}


def main():
    H = json.load(open("photo_urls.json"))
    by = defaultdict(list)
    for h in H:
        by[h["src"]].append(h)
    log = Counter()

    def get(item):
        src, hs = item
        fx, out = f.Fetcher(), []
        for h in hs:
            shots = []
            for u in h["urls"]:
                if not may_fetch(fx, u):
                    log[(src, "robots")] += 1
                    continue
                try:
                    g = f.requests.get(u, timeout=20, headers={"User-Agent": f.USER_AGENT})
                    if g.ok and len(g.content) > 5000:
                        shots.append((u, g.content)); log[(src, "ok")] += 1
                    else:
                        log[(src, f"http {g.status_code}")] += 1
                        if g.status_code in (403, 429):
                            break
                except Exception as e:
                    log[(src, type(e).__name__)] += 1
                time.sleep(0.5)
            out.append((h, h["y"], shots))
        return out
    with ThreadPoolExecutor(8) as pool:
        homes = [h for part in pool.map(get, by.items()) for h in part]
    for k, v in sorted(log.items()):
        print("-  ", k, v)

    # why do some live pages show one photo? look at how one Bridges and one Grantley page name theirs
    fx = f.Fetcher()
    for src in ("Bridges", "Grantley"):
        link = next(h["link"] for h in H if h["src"] == src)
        r = fx.get(link)
        if r is not None:
            t = r.text
            found = re.findall(r"""[^"'\\s(,]{8,160}\\.(?:jpe?g|webp|png)""", t, re.I)
            print(f"-   {src}: {len(t)} chars, {len(set(found))} image names, e.g.", list(dict.fromkeys(found))[:14])

    import open_clip
    import torch
    from PIL import Image, ImageDraw
    ims, meta = [], []
    for i, (r, y, shots) in enumerate(homes):
        for u, b in shots:
            try:
                im = Image.open(io.BytesIO(b)).convert("RGB"); im.thumbnail((640, 640)); ims.append(im); meta.append((i, u))
            except Exception:
                pass
    # contact sheets for judging by eye, encrypted so the agents' photos aren't republished
    import os, subprocess, tarfile
    os.makedirs("sheets", exist_ok=True)
    order = sorted(set(i for i, _ in meta))
    for s0 in range(0, len(order), 5):
        rows = order[s0:s0 + 5]
        sheet = Image.new("RGB", (10 * 156 + 4, len(rows) * 134), "white"); d = ImageDraw.Draw(sheet)
        for a, i in enumerate(rows):
            for b, k in enumerate([k for k, (x, _) in enumerate(meta) if x == i][:10]):
                th = ims[k].copy(); th.thumbnail((152, 114)); sheet.paste(th, (b * 156 + 4, a * 134 + 16)); d.text((b * 156 + 6, a * 134 + 3), f"home {i} photo {k}", fill="black")
        sheet.save(f"sheets/s{s0 // 5:02}.jpg", quality=82)
    with tarfile.open("sheets.tar", "w") as t:
        t.add("sheets")
    subprocess.run(["openssl", "smime", "-encrypt", "-binary", "-aes256", "-outform", "DER", "-in", "sheets.tar", "-out", "sheets.enc", "photo_trial_cert.pem"], check=True)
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
               "homes": [{"src": r["src"], "y": y, "link": r["link"]} for r, y, _ in homes]},
              open("photo_trial.json", "w"))


if __name__ == "__main__":
    main()
