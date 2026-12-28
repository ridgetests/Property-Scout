"""Owners near Weydon who asked to build a home: refused, or allowed with no sign on record of a start.

Reads private/planning.json.gz (PlanIt, from public council records). Goes by address: most of these records
are pinned to the middle of a postcode, so the map pin can sit on a neighbour. Everything asked for at one
address is looked at together, so a refusal that was later allowed isn't a lead.
"""
from __future__ import annotations

import re

NEW_HOME = re.compile(r"\b(?:erection|construction|provision|building) of (?:an? |the |one |two |three |1 |2 |3 |4 |5 |(?:\w+[- ]){0,5}?)(?:\w+[- ]){0,5}?(?:dwellings?|dwellinghouses?|dwelling houses?|bungalows?|houses?|chalet)\b"
                      r"|\breplacement (?:dwelling|house|bungalow)|\b(?:additional|new|detached) (?:dwelling|house|bungalow)\b|permission in principle|^\W*(?:an? )?(?:\d+|two|three)?\s*(?:new |detached )*(?:dwellings?|houses?|bungalows?)\b", re.I)
NOT_NEW = re.compile(r"screening opinion|pre-application|certificate of lawful|lawful development|prior (?:notification|approval)|general permitted development|section 73|variation of|removal of condition|discharge|amendment to|"
                     r"\bflats?\b|apartments?|maisonette|care home|holiday|agricultural|listed building consent|conservation area consent|erection of (?:(?!dwelling|house|bungalow)\w+[- ]){0,3}(?:extensions?|garage|outbuilding|fence|porch|conservator\w+|dormer)|"
                     r"extensions? (?:and|to|with)|attached dwelling|change of use|conversion|sub-?division|ancillary|annexe?|mobile home|caravan|house of multiple|single dwelling|public house|pool house|play ?house|summer ?house|tree ?house|alterations to (?:existing )?(?:building|dwelling|elevation)", re.I)
WORDS = {"one": 1, "a": 1, "an": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
STARTED = re.compile(r"\bconditions?\b.{0,200}\bpursuant to\b|(?:approval|discharge|follow up on discharge) of conditions?|amendment to|non[- ]material", re.I)   # paperwork you only do once you mean to build
COUNT = re.compile(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:no\.?\s+|x\s+)?(?:\w+[- ]){0,5}?(?:dwellings|dwellinghouses|houses|bungalows|homes)\b", re.I)
REPLACES = re.compile(r"(?:demolition|removal) of (?:the |an )?(?:existing )?(?:\w+ ){0,2}(?:dwelling|house|bungalow|property|chalet|cottage)|replacement (?:dwelling|house|bungalow)", re.I)
REFUSED_YEARS, ALLOWED_YEARS = 10, 6              # older than this and the owner has likely moved on, or built it
MOST = 3                                          # more homes than this is a developer's site


def is_new_home(text):
    """(homes asked for, does it replace the one there), or None when it isn't about building a home."""
    first = re.split(r"\((?:as |amended|amplified|revision)", text, maxsplit=1)[0]
    m = NEW_HOME.search(first)
    if not m:
        return None
    no = NOT_NEW.search(first)
    if no and (no.start() <= m.start() or not re.match(r"extensions?|alterations|erection of (?:\w+[- ]){0,3}(?:extension|garage|outbuilding|fence|porch)", no[0], re.I)):
        return None
    n = COUNT.search(first)
    homes = (WORDS.get(n[1].lower()) or int(n[1])) if n else 2 if re.search(r"\bdwellings\b|\bhouses\b", m[0], re.I) else 1
    return homes, bool(REPLACES.search(first))


def leads(data, today):
    """One entry per address: {k: "GU9 8AA|12", state, year, d, homes, replaces, tries, u, at}."""
    sites = {}
    for kind in ("refused", "approved", "followed"):
        for a in data.get(kind) or []:
            if not a.get("k"):
                continue                          # no house to tie it to
            went_on = kind == "followed" or bool(STARTED.search(a["t"]))
            what = None if went_on else is_new_home(a["t"])
            if went_on or what:
                sites.setdefault(a["k"], {"refused": [], "approved": [], "followed": []})["followed" if went_on else kind].append({**a, "what": what})
    out = []
    for key, s in sites.items():
        for k in ("refused", "approved", "followed"):
            s[k].sort(key=lambda a: a["d"])
        no, yes = s["refused"][-1:], s["approved"][-1:]
        if yes and (not no or yes[0]["d"] >= no[0]["d"]):
            a, age = yes[0], (today - _day(yes[0]["d"])).days / 365.25
            if not 3 <= age <= ALLOWED_YEARS or any(f["d"] > a["d"] for f in s["followed"]):
                continue                          # still live, too old, or conditions were dealt with afterwards: they got on with it
            state = "allowed"
        elif no:
            a, state = no[0], "refused"
            if (today - _day(a["d"])).days / 365.25 > REFUSED_YEARS or any(y["d"][:4] >= str(today.year - 10) for y in s["approved"]):
                continue                          # long ago, or a home was allowed here before that refusal
        else:
            continue
        homes, replaces = a["what"]
        if homes <= MOST:
            out.append({"k": key, "state": state, "year": int(a["d"][:4]), "d": a["d"], "homes": homes, "replaces": replaces,
                        "tries": len(s["refused"]), "u": a["u"], "at": a["at"]})
    return out


def _day(s):
    import datetime
    return datetime.date.fromisoformat(s)
