import json
import fetch_agents as f
J=json.load(open("docs/properties.json"));R=json.load(open("docs/photo_read.json"));fx=f.Fetcher();n=0
for p in J["properties"]:
    if any(k in p["address"] for k in ("Latimer","Pickhurst Road","Beck Gardens","Petworth")) and p["source"].get("url"):
        r=fx.get(p["source"]["url"])
        if r is not None:
            p["media"]["photos"]=f.photos(r.text,p["source"]["url"]);print("LIVE",p["address"][:30],R["homes"].pop(p["id"],None),[u[-34:] for u in p["media"]["photos"]][:5])
json.dump(J,open("docs/properties.json","w"));json.dump(R,open("docs/photo_read.json","w"))
