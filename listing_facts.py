"""Facts an estate agent states about a home, read from the words on their page.

read_facts(text) -> {"plot_m2", "tenure", "built", "watch": [...], "plus": [...], "said": {fact: words}}

Rules:
* only what the page says about THIS home (about_this_home cuts away menus and other homes);
* a fact that isn't stated is left out, never guessed;
* "said" keeps the few words each fact came from, so anyone can check it.

tests/test_facts.py marks this against answers read from the real pages by eye."""
from __future__ import annotations

import re

ACRE = 4046.86
_S = r"[^.!?•*|]"                         # stay inside one sentence

# Where a page stops talking about its own home.
_STOP_RE = re.compile(
    r"our agents for this listing|recent listings|similar properties|similar homes|properties nearby|other properties|"
    r"more properties|related properties|you may also|you might also|recently viewed|contact the branch|contact (?:this )?agent:|"
    r"stamp duty calculator|mortgage calculator|calculate your|back to search results|our offices|find an office|"
    r"register for (?:property )?updates|enquire / book|request a (?:viewing|valuation) form|book a valuation|"
    r"as part of the trusted winkworth|should a purchaser|money laundering|keyboard shortcuts|"
    r"\[location_description\]|\[videoUrl\]|land our land services|new developments property search", re.I)
# The area, not the home: schools, parks, towns.
_AREA_HEAD_RE = re.compile(r"\b(?:Situation|Location|Farnham Town Centre|The Location\.{3}|The Area|Local Area|Travel Links|Schools) (?=[A-Z])")


def about_this_home(body: str, price: int | None = None) -> str:
    """The stretch of page text that describes the home itself."""
    text = re.sub(r"\s+", " ", body or "")
    start = 0
    if price:
        # the same figure often sits in the search box's price list, so skip a run of prices
        for m in re.finditer(re.escape(f"£{price:,}") + r"(?!\s*£)(?!,)", text):
            if not re.search(r"£[\d,]+\s*$", text[max(0, m.start() - 14):m.start()]):
                # some pages repeat the price in the footer: only start where a description follows
                follows = _STOP_RE.search(text, m.end())
                if (follows.start() if follows else len(text)) - m.end() > 250:
                    start = max(0, m.start() - 200)
                    break
    rec = text.find("[summary] =>")       # Curchods prints its record; the description is in there
    if rec >= 0:
        start = rec
    text = text[start:]
    stop = _STOP_RE.search(text, 250)
    out = text[:stop.start()] if stop else text[:12000]
    if rec >= 0:
        # the area write-up opens with the house's own history, and the bullet points come after it
        more = re.search(r"\[location_description\] => Array \( \[0\] => ([^.]{0,500}\.)", text)
        points = re.search(r"\[key_features\] => Array \(.{0,1500}?\[videoUrl\]", text)
        out += " . " + (more.group(1) if more else "") + " . " + (points.group(0) if points else "")
    return out


# ------------------------------------------------------------------ plot
_FRACTION = {"half": .5, "a half": .5, "quarter": .25, "a quarter": .25, "one quarter": .25, "third": 1 / 3, "a third": 1 / 3,
             "one third": 1 / 3, "three quarters": .75, "one": 1.0, "an": 1.0, "two": 2.0, "three": 3.0,
             "1/2": .5, "1/4": .25, "1/3": 1 / 3, "3/4": .75, "½": .5, "¼": .25, "⅓": 1 / 3, "¾": .75}
_ACRE_RE = re.compile(r"(?<![\w.,/£])(\d{0,2}\.\d+|\d{1,2}(?![\d/])|" + "|".join(sorted(map(re.escape, _FRACTION), key=len, reverse=True))
                      + r")[\s-]*(?:of\s+)?(?:an?\s+)?(acre|hectare)s?\b", re.I)
_PLOT_AREA_RE = re.compile(r"\b(?:plot|grounds|gardens?|site)\b(?: size)?" + r"[^.!?•*|\d£]{0,45}?"
                           r"([\d,]{3,7})\s*(sq\.?\s*(?:ft|feet)|sqft|square f(?:ee|oo)t|sq\.?\s*m(?:etres)?\b|sqm|m²|square met)", re.I)
# land that belongs to someone else
_NOT_OURS_RE = re.compile(r"\bparks?\b|forest|common\b|national trust|\bnt\b|nature reserve|country park|public|heath\b|recreation|"
                          r"countryside|estate of|vineyard|school|golf|lake\b|surrounded by|overlook|adjoin|walk", re.I)
_OURS_RE = re.compile(r"\bplot\b|\bgrounds?\b|gardens?\b|set (?:in|within)|sits? (?:in|on|within)|extend|in all|occup|total|approx|circa", re.I)


def _plot(text: str):
    found = []
    for m in _ACRE_RE.finditer(text):
        n = m.group(1).lower()
        size = (_FRACTION[n] if n in _FRACTION else float(n)) * (ACRE if m.group(2).lower() == "acre" else 10000)
        before = re.split(r"[.!?•*|](?!\d)", text[max(0, m.start() - 90):m.start()])[-1]
        after = re.split(r"[.!?•*|](?!\d)", text[m.end():m.end() + 45])[0]
        if n == "an" or not 40 <= size <= 12 * ACRE:
            continue
        ours = bool(_OURS_RE.search(before) or re.match(r"\s*(?:plot|garden|grounds?|site|corner)", after, re.I))
        if _NOT_OURS_RE.search(before + " # " + after) and not re.search(r"\bplot\b", before + after, re.I):
            continue
        if n in ("one", "two", "three") and not ours:
            continue
        found.append((not ours, m.start(), size, m))
    for m in _PLOT_AREA_RE.finditer(text):
        n = float(m.group(1).replace(",", "") or 0)
        size = n if re.search(r"m\b|²|met|sqm", m.group(2), re.I) and "f" not in m.group(2).lower() else n * 0.0929
        if 80 <= size <= 12 * ACRE:
            found.append((False, m.start(), size, m))
    if not found:
        return None, None
    found.sort(key=lambda x: x[:2])
    _, _, size, m = found[0]
    return round(size), text[max(0, m.start() - 40):m.end() + 6].strip()


# ------------------------------------------------------------------ the rest
_NO = r"\b(?:no|not|without|isn't|doesn't|does not|never)\b"
_WATCH = [
    ("no vehicle access", r"(?:does not|doesn't|do not|no|without)\s+(?:have\s+|benefit from\s+)?(?:any\s+)?(?:direct\s+)?vehic\w+ access|only be accessed on foot|pedestrian access only"),
    ("permit parking", r"permit parking|parking permits?\b|residents'? permit|on[- ]street parking (?:only|is available|available)"),
    ("needs work", r"(?:requir\w+|need(?:s|ing)?|in need of|benefit from|undergo\w*)\s+(?:of\s+)?(?:an?\s+)?(?:and\s+)?" + _S + r"{0,35}?(?:modernis|updat|refurbish|renovat|restor)"
                   r"|(?:full|complete) (?:programme of )?(?:refurbishment|renovation|modernisation) (?:is |would be |project)?(?:required|needed)?"
                   r"|requires modernisation|(?:final )?degree of work to complete|project in need|renovation project|(?:scope|potential|opportunity) (?:for|to) (?:(?:some|further|general) )?(?:moderni[sz]\w*|improve\w*|update|refurbish\w*|renovat\w*)"),
    ("listed building", r"grade\s*(?:ii\*?|i|2|1|two)[\s-]*listed|listed building"),
    ("conservation area", r"(?:in|within)\s+(?:a|the)\s+" + _S + r"{0,30}conservation area"),
    ("leasehold", r"\btenure\W{0,20}(?:array \( \[0\] => )?(?:share of |shared )?leasehold\b|\bleasehold\b(?=[^.]{0,30}(?:years|apartment|flat|property|with))"),
    ("estate charge", r"(?:service|maintenance|estate|management) charge" + r"[^•*|]{0,90}?£\s?[\d,.]+|£\s?[\d,.]+[^.•*|]{0,40}(?:service|maintenance|estate|management) (?:charge|fee)|residents'? management company|managed freehold"),
    ("private road", r"\bprivate (?:road|lane|drive|estate|driveway shared)\b(?! parking)|unadopted (?:road|lane)|unmade (?:road|lane|track)"),
    ("auction", r"\bauction\b|secure sale|modern method"),
    ("covenant", r"\bcovenants?\b|right of way (?:over|across|through)|\beasement"),
    ("cash buyers only", r"cash (?:buyers?|purchasers?|offers?)(?: only)?\b"),
    ("non-standard build", r"non[- ]standard construction|concrete (?:panel|frame|construct)|prefab|steel[- ]fram|timber[- ]framed? construction|woolaway|airey|cornish unit"),
    ("subsidence", r"subsidence|underpinn"),
    ("flood risk", r"(?:history of|previously|prone to|risk of)\s+flood"),
    ("Japanese knotweed", r"japanese knotweed"),
    ("spray foam or structural", r"spray foam|structural (?:movement|defect|issue|problem)"),
    ("link-detached", r"\blink(?:ed)?[\s-]*(?:detached|house|home)\b"),
    ("tied or restricted", r"agricultural (?:tie|occupancy)|occupancy (?:restriction|condition)|over[- ]?(?:55|60)s?\b|aged (?:55|60)|retirement (?:home|property|flat|development)"),
    ("private drainage", r"septic tank|cesspit|private drainage|cess pool|treatment plant"),
]
_PLUS = [
    ("no chain", r"no (?:onward|forward|upper) chain|chain[- ]free|no chain|vacant possession"),
    ("could extend", r"(?:scope|potential|opportunit\w+|room to|space to)\s" + _S + r"{0,60}?\b(?<!an )(?<!the )(?:extend|enlarge\w*|extensions?)\b(?! (?:to|over) (?:over |approx\w* )?\d)|extension potential|extend(?:ed)? \(?stpp"
                     r"|exten\w+ (?:above|to the (?:side|rear)|into the loft)[^.]{0,40}(?:stpp|subject to)"),
    ("planning granted", r"planning (?:permission |consent |permit )?(?:has been |already |is |was )?(?:granted|approved|passed)|(?:with|full|outline|approved|granted) planning (?:permission|consent)(?! (?:is |would be )?(?:required|needed))|permission has been granted|planning in place"),
    ("annexe", r"\bannexe?\b"),
    ("annexe potential", r"\bannexe?\b"),
    ("corner plot", r"corner plot"),
    ("generous plot", r"(?:generous|large|substantial|impressive|extensive|good[- ]sized?|sizeable|wonderful|mature)\s(?:\w+\s){0,2}plot\b"),
    ("solar panels", r"solar (?:panels|pv)"),
]
_WATCH = [(n, re.compile(p, re.I)) for n, p in _WATCH]
_PLUS = [(n, re.compile(p, re.I)) for n, p in _PLUS]
_TENURE_RE = re.compile(r"(share of freehold|leasehold|freehold)\b", re.I)
_BUILT_RE = re.compile(r"\b(?:built|constructed|dating|dates back|originally|build(?:ing)? date|year built)\b[^.•*|]{0,40}?\b(1[6-9]\d\d|20[0-2]\d)(s?)\b"
                       r"|\b(1[89]\d0|20[012]0)[’']?s?[\s-](?:built|constructed|style|detached|home|house|chalet|family|semi|bungalow|character)", re.I)
_GONE_RE = re.compile(r"no longer hold details|no longer (?:available|on the market|listed)|property (?:has been |is )?(?:withdrawn|not found)"
                      r"|this (?:property|listing) (?:has been removed|is unavailable)", re.I)


def is_gone(body: str) -> bool:
    """The agent has taken the home down but left the page up."""
    return bool(_GONE_RE.search(re.sub(r"\s+", " ", body or "")))


# "Potential for an annexe" and "could make an ideal annexe room" are not an annexe.
_MAYBE_RE = re.compile(r"\b(?:potential|scope|could|would|might|may|ideal|suitable|possib\w+|perfect (?:for|as)|convert\w*|conversion|create)\b", re.I)


def _hits(rules, text):
    out = []
    for name, rx in rules:
        for m in rx.finditer(text):
            lead = re.split(r"[.!?•*|]", text[max(0, m.start() - 28):m.start()])[-1]
            if name not in ("no vehicle access", "no chain") and re.search(_NO + r"\s(?!onward|forward|chain)(?:\w+\s){0,2}$", lead, re.I):
                continue                                   # "no covenants", "not listed"
            if name.startswith("annexe"):
                before = re.split(r"[.!?•*|]", text[max(0, m.start() - 60):m.start()])[-1]
                if bool(_MAYBE_RE.search(before)) != (name == "annexe potential") or (out and out[-1][0] == "annexe"):
                    continue
            out.append((name, text[max(0, m.start() - 25):m.end() + 25].strip()))
            break
    return out


def read_facts(body: str, price: int | None = None) -> dict:
    text = about_this_home(body, price)
    house = _AREA_HEAD_RE.split(text)[0] if _AREA_HEAD_RE.search(text, 1500) else text
    out: dict = {"said": {}}
    size, words = _plot(text)
    if size:
        out["plot_m2"], out["said"]["plot"] = size, words
    t = re.search(r"\[tenure\] => Array \( \[0\] => (share of freehold|leasehold|freehold)", re.sub(r"\s+", " ", body or ""), re.I) \
        or _TENURE_RE.search(text)
    if t:
        out["tenure"] = t.group(1).capitalize()
    b = _BUILT_RE.search(house)
    if b:
        out["built"] = int(b.group(1) or b.group(3))
        out["said"]["built"] = text[max(0, b.start() - 10):b.end() + 15].strip()
    for key, rules in (("watch", _WATCH), ("plus", _PLUS)):
        got = _hits(rules, text)
        if got:
            out[key] = [n for n, _ in got]
            out["said"].update(dict(got))
    if out.get("tenure") == "Leasehold" and "leasehold" not in out.get("watch", []):
        out.setdefault("watch", []).append("leasehold")
    return out
