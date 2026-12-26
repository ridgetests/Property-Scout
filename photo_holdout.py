"""Trial only: read the current list's photos now, before the nightly run has collected any, and bring
them back encrypted so the answers can be checked by eye on homes the reader was not tuned on."""
import io, json, os, subprocess, tarfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import fetch_agents as f
import read_photos as R
J = json.load(open("docs/properties.json"))
by = defaultdict(list)
for p in J["properties"]:
    if (p.get("source") or {}).get("portal") == "agent" and p["source"].get("url"):
        by[p["source"]["agent"]].append(p)
def pages(a):
    if a in ("Bourne", "Curchods", "Mackenzie Smith"):         # their photo store has no usable robots file today
        return
    fx = f.Fetcher()
    for p in by[a]:
        r = fx.get(p["source"]["url"])
        if r is not None:
            p["media"]["photos"] = f.photos(r.text, p["source"]["url"], 10)
with ThreadPoolExecutor(8) as x:
    list(x.map(pages, by))
print("- photo links:", {a: [len(p["media"].get("photos") or []) for p in v] for a, v in by.items()})
json.dump(J, open("docs/properties.json", "w"))
keep, real = [], R.fetch_photo
def grab(fx, u):
    b = real(fx, u)
    if b: keep.append((u, b))
    return b
R.fetch_photo = grab
R.main()
from PIL import Image, ImageDraw
got = dict(keep); os.makedirs("sheets", exist_ok=True)
hs = [p for v in by.values() for p in v if any(u in got for u in p["media"].get("photos") or [])]
json.dump([p["id"] for p in hs], open("sheets/ids.json", "w"))
for s in range(0, len(hs), 5):
    im = Image.new("RGB", (1564, 5 * 134), "white"); d = ImageDraw.Draw(im)
    for a, p in enumerate(hs[s:s + 5]):
        for b, u in enumerate([u for u in p["media"]["photos"] if u in got][:10]):
            t = Image.open(io.BytesIO(got[u])).convert("RGB"); t.thumbnail((152, 114)); im.paste(t, (b * 156 + 4, a * 134 + 16)); d.text((b * 156 + 6, a * 134 + 3), f"H{s + a}", fill="black")
    im.save(f"sheets/h{s // 5:02}.jpg", quality=82)
with tarfile.open("sheets.tar", "w") as t: t.add("sheets")
subprocess.run(["openssl", "smime", "-encrypt", "-binary", "-aes256", "-outform", "DER", "-in", "sheets.tar", "-out", "sheets2.enc", "photo_trial_cert.pem"], check=True)
