"""Homes from Rightmove's and Zoopla's own alert emails.

Both send their alerts to a Gmail account kept only for this. Scout picks out the homes and adds
them to the pool. It never visits either site.

The emails can arrive two ways. Either a daily task saves them as files and runs this with --mail,
or the run opens the inbox itself, read-only, using two repo secrets: GMAIL_USER and
GMAIL_APP_PASSWORD. With neither, it uses the homes already saved.

alert_listings.json is public, so it holds facts about homes and nothing about the person: no email
addresses, names, message ids or tracking links.

    python fetch_alerts.py                 # read the inbox and print what was found
    python fetch_alerts.py --mail a.json   # read saved emails: JSON with sender, date and htmlBody
"""
from __future__ import annotations

import email
import email.message
import html
import imaplib
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
import email.utils
from email.utils import parsedate_to_datetime

OUTPUT_FILE = os.environ.get("ALERTS_FILE", "alert_listings.json")
LOOK_BACK_DAYS = 30
KEEP_DAYS = 45          # an alert never says when a home sells, so old ones are let go

_ID_RE = re.compile(r"https://www\.rightmove\.co\.uk/properties/(\d{6,12})")
_HOME_RE = re.compile(r"^(?:(\d{1,2}) bedroom |(studio) )?(.{3,60}?) for sale$", re.I)
_PRICE_RE = re.compile(r"^£\s?([\d,]{5,11})$")
_OUTWARD_RE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)(?:\s*(\d[A-Z]{2}))?\s*$", re.I)
_QUALIFIER_RE = re.compile(r"^(guide price|offers? (?:in excess of|over|in region of|in the region of|invited)|asking price|from|fixed price|poa|price on application)$", re.I)


def _lines(chunk: str) -> list[str]:
    chunk = re.sub(r"<(style|script)[\s\S]*?</\1>", " ", chunk, flags=re.I)
    chunk = re.sub(r"\s+", " ", chunk)                       # line breaks in the source mean nothing
    chunk = re.sub(r"</?(?:div|td|tr|p|br|table|li|h\d)\b[^>]*>", "\n", chunk, flags=re.I)
    text = re.sub(r"[<>\"`]", "", html.unescape(re.sub(r"<[^>]+>", " ", chunk)))   # text only: no code gets through
    return [x for x in (re.sub(r"[\s\u200b\ufeff]+", " ", ln).strip() for ln in text.split("\n")) if x]


def parse_alert(body: str, sent: str) -> list[dict]:
    """The homes in one alert email (HTML), whether it came straight from Rightmove or was forwarded."""
    marks, seen = [], set()
    for m in _ID_RE.finditer(body or ""):
        if m.group(1) not in seen:
            seen.add(m.group(1))
            marks.append((m.group(1), m.start()))
    out = []
    for i, (rid, start) in enumerate(marks):
        chunk = body[start:marks[i + 1][1] if i + 1 < len(marks) else len(body)]
        ln = _lines(chunk[chunk.find(">") + 1:])
        at = next((j for j, x in enumerate(ln) if _HOME_RE.match(x)), None)
        price = next((_PRICE_RE.match(x) for x in ln if _PRICE_RE.match(x)), None)
        if at is None or not price or at + 1 >= len(ln):
            continue                                          # land and commercial are laid out differently
        beds, studio, kind = _HOME_RE.match(ln[at]).groups()
        address = re.sub(r"\s*,\s*", ", ", ln[at + 1]).strip(" ,")
        pc = _OUTWARD_RE.search(address)
        agent = next((x[12:] for x in ln if x.lower().startswith("marketed by ")), "")
        photo = re.search(r"https://media\.rightmove\.co\.uk/[^\"'\s]*property-photo/[^\"'\s]*/" + rid + r"/[^\"'\s]+", chunk)
        out.append({
            "id": rid, "link": f"https://www.rightmove.co.uk/properties/{rid}",
            "price": int(price.group(1).replace(",", "")),
            "price_qualifier": next((x for x in ln[:at] if _QUALIFIER_RE.match(x)), None),
            "beds": int(beds) if beds else (0 if studio else None),
            "type": kind.strip().capitalize(),
            "address": address[:120],
            "postcode": " ".join(g.upper() for g in pc.groups() if g) if pc else None,
            "agent": agent.split(",")[0].strip()[:60] or None,
            "photo": html.unescape(photo.group(0)) if photo else None,
            "reduced": any(x.lower() == "reduced" for x in ln[:at]),
            "seen": sent,
        })
    return out


_ZID_RE = re.compile(r"https://www\.zoopla\.co\.uk/(?:for-sale|new-homes)/details/(\d{6,12})")
_ZHOME_RE = re.compile(r"^(?:(\d{1,2}) bed |(studio) )?(.{3,40}?) for sale$", re.I)
_ZBEDS_RE = re.compile(r"^(\d{1,2}) beds?\b.*\bbath", re.I)
_ZPRICE_RE = re.compile(r"^(?:([A-Za-z ]{4,30}) )?£\s?([\d,]{5,11})$")


def parse_zoopla(body: str, sent: str) -> list[dict]:
    """The homes in one Zoopla alert, "similar properties nearby" included. A developer's house types
    ("The Braxton" at Waverley Lane) are left out: they're new builds, listed once per design."""
    marks = []
    for m in _ZID_RE.finditer(body or ""):
        if not marks or marks[-1][0] != m.group(1):
            marks.append((m.group(1), m.start()))
    out, done = [], set()
    for i, (zid, start) in enumerate(marks):
        if zid in done:
            continue
        chunk = body[start:marks[i + 1][1] if i + 1 < len(marks) else len(body)]
        raw = html.unescape(re.sub(r"<[^>]+>", " ", chunk))
        ln = _lines(chunk[chunk.find(">") + 1:])
        price = next((_ZPRICE_RE.match(x) for x in ln if _ZPRICE_RE.match(x)), None)
        at = next((j for j, x in enumerate(ln) if _ZHOME_RE.match(x) or _ZBEDS_RE.match(x)), None)
        if at is None or not price or at + 1 >= len(ln) or re.search(r'"[^"]{2,40}"\s+at\s', raw):
            continue
        full, brief = _ZHOME_RE.match(ln[at]), _ZBEDS_RE.match(ln[at])
        beds = (full or brief).group(1)
        address = re.sub(r"\s*,\s*", ", ", ln[at + 1]).strip(" ,")
        pc = _OUTWARD_RE.search(address)
        if not pc:
            continue
        agent = next((x[12:].rstrip(".") for x in ln if x.lower().startswith("marketed by ")), "")
        photo = re.search(r"https://lid\.zoocdn\.com/\d+/\d+/[0-9a-f]{20,64}\.jpe?g", chunk)
        done.add(zid)
        out.append({
            "id": "z" + zid, "link": f"https://www.zoopla.co.uk/for-sale/details/{zid}/",
            "price": int(price.group(2).replace(",", "")), "price_qualifier": price.group(1),
            "beds": int(beds) if beds else (0 if full and full.group(2) else None),
            "type": full.group(3).strip().capitalize() if full else None,       # the weekly round-up doesn't say
            "address": address[:120], "postcode": " ".join(g.upper() for g in pc.groups() if g),
            "agent": re.split(r"\s+[-–]\s+|,", agent)[0].strip()[:60] or None,
            "photo": photo.group(0) if photo else None,
            "reduced": any(x.lower().startswith("reduced by") for x in ln), "seen": sent,
        })
    return out


def parse_any(sender: str, body: str, sent: str) -> list[dict]:
    """Only mail that really comes from one of the two is read."""
    if re.search(r"@(?:[\w-]+\.)*zoopla\.co\.uk>?\s*$", (sender or "").lower()):
        return parse_zoopla(body, sent)
    m = email.message.Message()
    m["From"] = sender or ""
    return parse_alert(body, sent) if is_alert(m, body) else []


def merge(saved: dict, found: list[dict], today: date | None = None) -> dict:
    """Newest alert wins; remember when a home first appeared and what it cost before."""
    today = today or date.today()
    homes = {k: dict(v) for k, v in saved.items()}
    for h in sorted(found, key=lambda x: x["seen"]):
        old = homes.get(h["id"])
        new = {k: v for k, v in h.items() if k != "id"}
        for k in ("type", "agent", "photo"):                  # a round-up says less than the first alert did
            new[k] = new.get(k) or (old or {}).get(k)
        new["type"] = new["type"] or "House"
        new["first_seen"] = min(old["first_seen"], h["seen"]) if old else h["seen"]
        if old and old["seen"] > h["seen"]:
            old["first_seen"] = new["first_seen"]             # an older email arriving late
            continue
        if old and old["price"] != h["price"]:
            new["previous_price"] = old["price"]
        elif old and old.get("previous_price"):
            new["previous_price"] = old["previous_price"]
        new["reduced"] = h["reduced"] or bool(old and old.get("reduced"))
        homes[h["id"]] = new
    cut = (today - timedelta(days=KEEP_DAYS)).isoformat()
    return {k: v for k, v in sorted(homes.items()) if v["seen"] >= cut}


# ------------------------------------------------------------------ the inbox
def sent_on(msg, body: str) -> str:
    """The day Rightmove sent it. A forwarded email carries the original date in its text."""
    m = re.search(r"Date:\s*(?:</b>)?\s*(\d{1,2} \w+ 20\d\d)", re.sub(r"<[^>]+>|\s+", " ", body[:6000]).replace("  ", " "))
    if m:
        try:
            return datetime.strptime(m.group(1), "%d %B %Y").date().isoformat()
        except ValueError:
            pass
    try:
        return parsedate_to_datetime(msg["Date"]).astimezone(timezone.utc).date().isoformat()
    except Exception:
        return date.today().isoformat()


def is_alert(msg, body: str) -> bool:
    sender = (msg.get("From") or "").lower()
    return bool(re.search(r"@(?:[\w-]+\.)*rightmove\.co\.uk>?\s*$", sender)) or "property@alert.rightmove.co.uk" in body[:6000].lower()


def _html_part(msg) -> str:
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            return part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
    return ""


def read_inbox(user: str, password: str) -> tuple[list[dict], int]:
    """(homes, emails read). Opens the mailbox read-only: nothing is marked, moved or deleted."""
    box = imaplib.IMAP4_SSL("imap.gmail.com", timeout=30)
    try:
        box.login(user, password.replace(" ", ""))
        box.select("INBOX", readonly=True)
        since = (date.today() - timedelta(days=LOOK_BACK_DAYS)).strftime("%d-%b-%Y")
        _, data = box.search(None, f'(SINCE {since} OR TEXT "rightmove.co.uk" TEXT "zoopla.co.uk")')
        homes, n = [], 0
        for num in data[0].split()[-200:]:
            _, got = box.fetch(num, "(BODY.PEEK[])")
            msg = email.message_from_bytes(got[0][1])
            body = _html_part(msg)
            got_homes = parse_any(msg.get("From"), body, sent_on(msg, body))
            n += bool(got_homes)
            homes += got_homes
        return homes, n
    finally:
        try:
            box.logout()
        except Exception:
            pass


def read_files(paths: list[str]) -> list[dict]:
    """Homes from emails saved by the daily task: one JSON object, or a list of them, per file."""
    homes = []
    for path in paths:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        for m in data if isinstance(data, list) else data.get("messages") or [data]:
            msg = email.message.Message()
            msg["Date"] = email.utils.format_datetime(datetime.fromisoformat(m["date"].replace("Z", "+00:00")))
            body = m.get("htmlBody") or ""
            homes += parse_any(m.get("sender"), body, sent_on(msg, body))
    return homes


def fetch_alert_listings(files: list[str] | None = None) -> list[dict]:
    """Every home from recent alerts. A failure here never stops the run or loses saved homes."""
    try:
        with open(OUTPUT_FILE, encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    user, password = os.environ.get("GMAIL_USER"), os.environ.get("GMAIL_APP_PASSWORD")
    found: list[dict] = []
    if files:
        found = read_files(files)
        print(f"- Property alerts: {len({h['id'] for h in found})} home(s) in {len(files)} saved file(s)")
    elif user and password:
        try:
            found, n = read_inbox(user, password)
            print(f"- Property alerts: read {n} email(s), {len({h['id'] for h in found})} home(s)")
        except Exception as e:                                # the message can repeat the login: print its type only
            print(f"- Property alerts: couldn't open the inbox ({type(e).__name__}); using saved homes")
    else:
        print("- Property alerts: using the homes already saved")
    homes = merge(saved, found)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(homes, f, ensure_ascii=False, indent=1)
    return [{"id": k, **v} for k, v in homes.items()]


if __name__ == "__main__":
    import sys
    for home in fetch_alert_listings(sys.argv[2:] if sys.argv[1:2] == ["--mail"] else None):
        print(f"  {home['seen']}  £{home['price']:,}  {home['beds']} bed {home['type']}  {home['address']}  ({home['agent']}, {'Zoopla' if home['id'][0] == 'z' else 'Rightmove'})")
