"""Trial only: how do live agent pages name their photos? Prints patterns, saves nothing."""
import json, re
from collections import Counter
import fetch_agents as f
P = [p for p in json.load(open("docs/properties.json"))["properties"] if (p.get("source") or {}).get("url")]
fx = f.Fetcher()
for a in ("Bridges", "Grantley", "Winkworth", "Clarke"):
    u = next((p["source"]["url"] for p in P if a in p["source"].get("agent", "")), None)
    r = u and fx.get(u)
    if r is None or not r:
        print("DIAG", a, "no page"); continue
    t = r.text.replace("\\/", "/")
    al = re.findall(r"[^\"'\s(<>]{6,220}\.(?:jpe?g|webp|png)[^\"'\s)<>]{0,60}", t, re.I)
    print("DIAG", a, len(t), "image strings", len(al), "photos()", len(f.photos(r.text, u)))
    for x in list(dict.fromkeys(al))[:12]:
        print("DIAG    ", x[:200])
    print("DIAG     scripts/links:", list(dict.fromkeys(re.findall(r"(?:gallery|photos?|images?|media)[\w/-]{0,40}(?:ajax|json|api|\?)[^\"'\s]{0,60}", t, re.I)))[:8], Counter(re.findall(r"data-[\w-]*(?:src|image|bg|photo)[\w-]*", t)).most_common(6))
