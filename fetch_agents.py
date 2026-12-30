#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fetch_agents.py  --  PropertyScout local estate-agent listings fetcher.

WHAT IT DOES
------------
Politely aggregates on-market listings from local estate agents' OWN websites
(NOT Rightmove/Zoopla) and returns them in the shape PropertyScout expects:

    {"address": ..., "postcode": ..., "price": ..., "type": ..., "link": ...}

plus a few extra fields the engine can use or ignore (source, beds, status,
price_reduced, previous_price, lastmod, first_seen).

HOW IT WORKS (and why it is safe)
---------------------------------
For each agent it:
  1. Reads robots.txt and OBEYS it (disallowed paths are skipped; a robots
     Crawl-delay is honoured, with a 10s floor).
  2. Finds the agent's property URLs from their XML sitemap (or a listing page),
     handling sitemap-index files and .gz sitemaps.
  3. Diffs those URLs against a saved snapshot (agents_state.json) so it only
     fetches NEW or CHANGED pages. A daily limit per agent caps even the first run.
  4. Extracts the fields from each detail page: JSON-LD (schema.org) first,
     then OpenGraph/meta tags, then plain-text regex -- so it degrades
     gracefully across different agent website software.
  5. A circuit-breaker parks a whole domain for the rest of the run on the first
     401/403/429 (protects your access -- a throttle heals, a ban is fatal).

The full set of currently-listed properties is emitted every run (read from the
saved snapshot), so downstream scoring always sees the whole book even on days
when nothing new was fetched.

DEPENDENCIES
------------
Standard library + `requests` only (already a PropertyScout dependency).
`beautifulsoup4` is used automatically IF present, but is NOT required.

USE FROM run.py
---------------
    from fetch_agents import fetch_agent_listings
    agent_leads = fetch_agent_listings()          # list of dicts (PropertyScout shape)
    leads.extend(agent_leads)                       # merge into the gather step

Or run standalone to test:
    python3 fetch_agents.py            # full run, writes agent_listings.json
    python3 fetch_agents.py --selftest # one permissive agent, 1 page, to smoke-test
    python3 fetch_agents.py --list     # just print the agent registry

DEPLOY (phone / GitHub web UI)
------------------------------
  * Upload this file to the repo root.
  * Ensure the nightly workflow COMMITS agents_state.json back to the repo
    (same commit step that saves docs/properties.json) so the diff/history
    survives between runs. If it cannot commit, the tool still works -- it just
    re-scans more each run.
  * No new pip packages required.

FIELD-NAME NOTE
---------------
Output keys are address/postcode/price/type/link (+extras). If run.py uses
different keys (e.g. "url" instead of "link", or "property_type"), adjust the
NORMALISED_KEYS mapping near the bottom -- it is a one-line change.
"""

from __future__ import annotations

import argparse
import gzip
import html
import io
import json
import os
import re
import sys
import time
from urllib import robotparser
from urllib.parse import urljoin, urlparse, parse_qsl, urlencode, urlunparse
import xml.etree.ElementTree as ET

import requests

from listing_facts import is_gone, read_facts

# Optional, nicer HTML parsing if available. Not required.
try:
    from bs4 import BeautifulSoup  # type: ignore
    _HAVE_BS4 = True
except Exception:  # pragma: no cover
    _HAVE_BS4 = False


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Town names and districts that mark a home as in the patch, when an address shows them.
PATCH_PREFER = (r"farnham(?!-lane)|\bgu(?:9|10)\b|frensham|tilford|\bchurt\b|rowledge|wrecclesham|dockenfield|"
                r"lower-bourne|badshot|runfold|\bseale\b|crondall|bentley|elstead|thursley|\bgu8\b")

# Be identifiable and honest. Put a real contact in here so an agent can reach
# you rather than block you.
USER_AGENT = os.environ.get(
    "PROPERTYSCOUT_UA",
    "PropertyScoutBot/1.0 (+personal property research)",
)

DEFAULT_CRAWL_DELAY = float(os.environ.get("AGENTS_CRAWL_DELAY", "10"))   # seconds, floor
REQUEST_TIMEOUT = float(os.environ.get("AGENTS_TIMEOUT", "30"))          # seconds (retried x3 w/ backoff)
# Home pages read from one agent in a day, however many times Scout runs. It was 80 a run until
# Trueman & Grundy refused us the day after we read 61 of theirs in 12 minutes.
MAX_DETAIL_FETCHES_PER_AGENT = int(os.environ.get("AGENTS_MAX_FETCHES", "10"))
MAX_URLS_PER_AGENT = int(os.environ.get("AGENTS_MAX_URLS", "600"))        # sitemap safety cap
MAX_LISTING_PAGES = int(os.environ.get("AGENTS_MAX_LISTING_PAGES", "6"))  # listing-mode page cap
# (was 25 -- real local agents stop after ~3 pages via the no-new-links guard; only a
#  national site like Purplebricks ran to the cap, crawling out-of-area stock. 6 = headroom.)

STATE_FILE = os.environ.get("AGENTS_STATE_FILE", "agents_state.json")
OUTPUT_FILE = os.environ.get("AGENTS_OUTPUT_FILE", "agent_listings.json")

# HTTP statuses that mean "back off this whole domain for the rest of the run".
_BREAKER_STATUSES = {401, 403, 429}

# UK postcode (outward+inward). Case-insensitive; we search original-case text.
_POSTCODE_RE = re.compile(
    r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})\b", re.IGNORECASE
)

# Price forms: "£850,000", "Guide Price £1,250,000", "£1.25m", "£850k",
# "Offers in excess of £675,000". We normalise to an int of pounds.
_PRICE_COMMA_RE = re.compile(r"£\s*(\d{1,3}(?:,\d{3})+)")
_PRICE_SHORT_RE = re.compile(r"£\s*(\d+(?:\.\d+)?)\s*([mMkK])")
_PRICE_PLAIN_RE = re.compile(r"£\s*(\d{5,7})(?!\d)")

# Rough sanity band for a residential/land price (pounds). Outside this we treat
# the number as noise (e.g. a service charge or square-footage).
_PRICE_MIN = 40_000
_PRICE_MAX = 15_000_000

# Property-type keywords -> canonical label. Order matters (first hit wins).
_TYPE_KEYWORDS = [
    ("barn conversion", "Barn Conversion"),
    ("barn", "Barn"),
    ("detached bungalow", "Detached Bungalow"),
    ("semi-detached bungalow", "Semi-Detached Bungalow"),
    ("bungalow", "Bungalow"),
    ("chalet", "Bungalow"),
    ("building plot", "Land/Plot"),
    ("development", "Development"),
    ("plot", "Land/Plot"),
    ("land", "Land/Plot"),
    ("smallholding", "Smallholding"),
    ("farmhouse", "Farmhouse"),
    ("farm", "Farm"),
    ("cottage", "Cottage"),
    ("country house", "Country House"),
    ("town house", "Town House"),
    ("townhouse", "Town House"),
    ("end of terrace", "End Terrace"),
    ("end terrace", "End Terrace"),
    ("mid terrace", "Terraced"),
    ("terraced", "Terraced"),
    ("terrace", "Terraced"),
    ("semi-detached", "Semi-Detached"),
    ("semi detached", "Semi-Detached"),
    ("detached", "Detached"),
    ("maisonette", "Maisonette"),
    ("penthouse", "Penthouse"),
    ("apartment", "Apartment/Flat"),
    ("flat", "Apartment/Flat"),
    ("studio", "Apartment/Flat"),
]

# schema.org @types that indicate a property/offer node.
_LD_OFFICE_TYPES = {"organization", "realestateagent", "localbusiness", "corporation",
                    "professionalservice"}
_LD_PROPERTY_TYPES = {
    "product", "realestatelisting", "residence", "singlefamilyresidence",
    "house", "apartment", "accommodation", "place", "offer", "listing",
}


# ---------------------------------------------------------------------------
# Agent registry
#
# Each agent: key, name, and how to find its property URLs.
#   sitemaps      : explicit sitemap URL(s). If omitted, we discover them from
#                   robots.txt.
#   listing_pages : (optional) paginated search pages to scrape detail links
#                   from -- used when there is no clean property sitemap
#                   (e.g. a national franchise whose global sitemap is huge).
#   detail_patterns: regexes; a URL is treated as a property detail page only if
#                    one matches. This filters out blog/area-guide URLs.
#
# Excluded on purpose (see the research report §A6):
#   * Bourne          -- whole site 401s to bots; no compliant automated route.
#   * Masella Coupe   -- portal-only, no own-site listings.
#   * Keats Fearn     -- JavaScript single-page app; needs a headless browser.
#   * Peter Leete     -- structure unverified (paths 404'd); enable once checked.
# ---------------------------------------------------------------------------

AGENTS = [
    {
        "key": "andrew_lodge",
        "name": "Andrew Lodge",
        "sitemaps": ["https://andrewlodge.net/tpj_properties-sitemap.xml"],
        "detail_patterns": [r"/properties/sale/"],
        "expect": 28,
        "enabled": True,
        "notes": "Confirmed clean: robots allows, Crawl-delay 10s, server-rendered. Best single source.",
    },
    {
        "key": "trueman_grundy",
        "name": "Trueman & Grundy",
        "sitemaps": ["https://www.truemanandgrundy.co.uk/wppf_property-sitemap.xml"],
        "discover": True,  # fall back to robots.txt discovery if the explicit one 404s
        "detail_patterns": [r"/property/(?!page/)[^/]+/?$"],
        "enabled": True,
    },
    {
        "key": "warren_powell_richards",
        "name": "Warren Powell Richards",
        "home": "https://www.wpr.co.uk",
        "sitemaps": ["https://www.wpr.co.uk/sitemap_index.xml"],
        "discover": True,  # robots.txt is the authoritative sitemap source; guess is a fallback
        "detail_patterns": [r"/properties/sale/"],
        "prefer": PATCH_PREFER,
        "expect": 23,
        "enabled": True,
    },
    {
        "key": "curchods",
        "name": "Curchods",
        "sitemaps": ["https://www.curchods.com/sitemap.xml"],
        "discover": True,
        "detail_patterns": [r"/display/[a-z]{3}\d+/?$"],
        "ref": r"/bwf(\d\d)(\d+)/?$",
        "prefer": r"/bwf\d",      # 4,390 URLs with no town in them; bwf = the Farnham branch
        "expect": 39,
        "enabled": True,
    },
    {
        "key": "charters",
        "name": "Charters",
        "home": "https://www.chartersestateagents.co.uk",
        "sitemaps": ["https://www.chartersestateagents.co.uk/sitemap_index.xml"],
        "discover": True,
        "detail_patterns": [r"/property-for-sale/"],
        "prefer": PATCH_PREFER,   # 590 URLs, mostly Hampshire: read the patch first
        "expect": 20,
        "enabled": True,
        "notes": "Starberry/Gatsby -- likely emits JSON-LD. Verify view-source once.",
    },
    {
        "key": "mackenzie_smith",
        "name": "Mackenzie Smith",
        "home": "https://www.mackenziesmith.co.uk",
        "sitemaps": ["https://www.mackenziesmith.co.uk/sitemap_index.xml"],
        "discover": True,
        "detail_patterns": [r"/property/(?!page/)[^/]+/?$"],
        "prefer": PATCH_PREFER,
        "enabled": True,
    },
    {
        "key": "seymours_godalming",
        "name": "Seymours (Godalming)",
        "home": "https://www.seymours-estates.co.uk",
        # Split site: WordPress marketing pages vs a /branches/.../sales/ property
        # feed. The WP sitemap may not carry detail pages, so also crawl the branch
        # listing pages directly. Detail-URL shape is unconfirmed -- verify from a run.
        "listing_pages": ["https://www.seymours-estates.co.uk/branches/godalming-sales/sales"],
        "discover": True,
        "detail_patterns": [r"/property/", r"/branches/[^/]+/sales/[^/]", r"/offices/[^/]+/sales/[^/]"],
        "prefer": PATCH_PREFER,
        "enabled": True,
        "notes": "LOW confidence: property subsystem separate from the WP site; may need "
                 "detail-pattern tuning after the first run's log is seen.",
    },
    {
        "key": "clarke_gammon",
        "name": "Clarke Gammon",
        "sitemaps": ["https://www.clarkegammon.co.uk/property-sitemap.xml"],
        "discover": True,
        "detail_patterns": [r"/property/"],
        "prefer": PATCH_PREFER,
        "enabled": True,
        "notes": "Also the best land/plot source in the patch.",
    },
    {
        "key": "homes_ea",
        "name": "Homes Estate Agents",
        "home": "https://homesea.co.uk",
        "sitemaps": ["https://homesea.co.uk/sitemap_index.xml"],
        "discover": True,
        "detail_patterns": [r"/property-for-sale/"],
        "prefer": PATCH_PREFER,
        "enabled": True,
        "notes": "Covers the GU35 Hampshire side (Bordon/Whitehill/Liphook).",
    },
    {
        "key": "winkworth_farnham",
        "name": "Winkworth (Farnham)",
        "home": "https://www.winkworth.co.uk",
        # Global Winkworth sitemap is national/huge, so crawl the branch listing
        # pages instead and pull detail links from them. (Branch path is /branches/;
        # the old /estate-agents/ path returned nothing -- that was the mute cause.)
        "listing_pages": [
            "https://www.winkworth.co.uk/branches/farnham/properties-for-sale",
        ],
        "detail_patterns": [r"/properties/(?:for-sale|sales?)/[^/]+/[A-Z]{3}\d+"],
        "prefer": PATCH_PREFER,
        "enabled": True,
        "notes": "Branch listing-page mode; pagination is automatic (follows next-page link, "
                 "falls back to ?page=N). Large national site -- listing pages may be "
                 "JS-rendered; if so, an XML property sitemap is the fallback to add.",
    },
    {
        "key": "grantley",
        "name": "Grantley",
        "home": "https://grantley.co.uk",
        "sitemaps": ["https://grantley.co.uk/property-sitemap.xml"],  # guess; robots.txt is authoritative
        "discover": True,
        "listing_pages": ["https://grantley.co.uk/sales/"],
        "detail_patterns": [r"/property/", r"/sales/[^/]+/[^/]"],
        "prefer": PATCH_PREFER,
        "enabled": True,
        "notes": "Local independent (Surrey/W.Sussex/Hants); covers Farnham GU9-GU10. Sitemap "
                 "guessed -- verify detail_patterns from the first diagnostic.",
    },
    {
        "key": "hamptons_farnham",
        "name": "Hamptons (Farnham)",
        "home": "https://www.hamptons.co.uk",
        # National franchise -> global sitemap is huge, so crawl the Farnham branch pages.
        "listing_pages": ["https://www.hamptons.co.uk/branches/farnham/sales"],
        "detail_patterns": [r"/properties?/[^?]*\d{5,}"],
        "expect": 30,
        "enabled": True,
        "notes": "~127 Farnham listings; branch pages are server-rendered (page-N pagination). "
                 "If the detail HTML is JS-only this yields little -- confirm from diagnostic.",
    },
    {
        "key": "strutt_parker_farnham",
        "name": "Strutt & Parker (Farnham)",
        "home": "https://www.struttandparker.com",
        "listing_pages": ["https://www.struttandparker.com/properties/for-sale/surrey/farnham"],
        "detail_patterns": [r"/properties/[A-Z]{3}\d{4,}-[^/?]+$"],
        "enabled": True,
        "notes": "High-end GU10 stock (Tilford/Lower Bourne/Churt). Franchise -- may be "
                 "JS-rendered; verify from diagnostic.",
    },
    {
        "key": "purplebricks",
        "name": "Purplebricks (online / ex-Strike)",
        "home": "https://www.purplebricks.co.uk",
        # Online/DIY agent -- the "not a high-street agency" angle. Strike merged into it.
        # NO discover: its national sitemap is ~12k URLs and blew the run out to 1h+. The
        # Farnham search page alone is enough for the handful of genuinely-local listings.
        "listing_pages": ["https://www.purplebricks.co.uk/search/property-for-sale/surrey/farnham"],
        "detail_patterns": [r"/property-for-sale/[^/?]+-\d{5,}$"],
        "prefer": PATCH_PREFER,
        "enabled": True,
        "notes": "Few local listings (~4). National site -> discover OFF and the page cap "
                 "keeps its search pagination from crawling the whole country. Most "
                 "Purplebricks stock also reaches us via Homedata anyway.",
    },
    {
        "key": "bourne",
        "name": "Bourne",
        "home": "https://bourneestateagents.com",
        "sitemaps": ["https://bourneestateagents.com/property-sitemap.xml",
                     "https://bourneestateagents.com/property-sitemap2.xml",
                     "https://bourneestateagents.com/property-sitemap3.xml"],
        # 18 branches share one sitemap; the reference ends in the branch code, so keep
        # the Farnham branch only (…-far260384/). Sales and lettings share the URL shape;
        # lettings are recognised on the page and dropped.
        "detail_patterns": [r"/property/[^/]*-far\d+/?$"],
        "ref": r"-far(\d\d)(\d+)/?$",       # far260384 = 2026, no. 384. Old sold homes stay in the sitemap
        "expect": 65,
        "enabled": True,
        "notes": "Largest Farnham agent (~20% of listings). robots.txt allows '*'. Page reading "
                 "not yet confirmed from a live run -- check the first diagnostic.",
    },
    {
        "key": "bridges",
        "name": "Bridges",
        "home": "https://www.bridges.co.uk",
        "sitemaps": ["https://www.bridges.co.uk/property-sitemap.xml",
                     "https://www.bridges.co.uk/property-sitemap2.xml"],
        # 11 offices in one sitemap; the slug names the town, so keep for-sale homes in the patch.
        "detail_patterns": [r"/property/[^/]*-for-sale-[^/]*(farnham|frensham|tilford|churt|rowledge|"
                            r"wrecclesham|dockenfield|bentley|crondall|elstead|seale|runfold)[^/]*/?$"],
        "expect": 58,
        "enabled": True,
        "notes": "Second-largest Farnham agent (~18%). Gives a full postcode per home.",
    },
    {
        "key": "keats_fearn",
        "name": "Keats Fearn",
        "home": "https://www.keatsfearn.co.uk",
        "listing_pages": ["https://www.keatsfearn.co.uk/branches/farnham/sales"],
        "detail_patterns": [r"/properties/\d+/sales$"],
        "expect": 23,
        "enabled": True,
        "notes": "~7% of Farnham listings. Often gives the house number.",
    },
    {
        "key": "henry_adams",
        "name": "Henry Adams (Haslemere)",
        "discover": True,
        "detail_patterns": [r"/propert"],
        "enabled": False,  # enable once URL structure confirmed
    },
    {
        "key": "peter_leete",
        "name": "Peter Leete & Partners",
        "discover": True,
        "detail_patterns": [r"/propert"],
        "enabled": False,  # structure unverified -- confirm before enabling
    },
]


# ---------------------------------------------------------------------------
# HTTP session with polite defaults + a per-domain circuit-breaker
# ---------------------------------------------------------------------------

class Fetcher:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-GB,en;q=0.9",
        })
        self._dead_domains: set[str] = set()      # circuit-breaker
        self._robots: dict[str, robotparser.RobotFileParser] = {}
        self._last_request_at: dict[str, float] = {}
        self._log: list[str] = []

    # -- logging -----------------------------------------------------------
    def log(self, msg: str):
        line = f"[fetch_agents] {msg}"
        self._log.append(line)
        print(line, file=sys.stderr)

    # -- circuit-breaker ---------------------------------------------------
    def _domain(self, url: str) -> str:
        return urlparse(url).netloc.lower()

    def is_dead(self, url: str) -> bool:
        return self._domain(url) in self._dead_domains

    def kill(self, url: str, why: str):
        dom = self._domain(url)
        if dom not in self._dead_domains:
            self._dead_domains.add(dom)
            self.log(f"circuit-breaker tripped for {dom}: {why}")

    # -- robots.txt --------------------------------------------------------
    def robots(self, url: str) -> robotparser.RobotFileParser:
        dom = self._domain(url)
        if dom in self._robots:
            return self._robots[dom]
        rp = robotparser.RobotFileParser()
        robots_url = f"{urlparse(url).scheme}://{dom}/robots.txt"
        try:
            resp = self.session.get(robots_url, timeout=REQUEST_TIMEOUT)
            if resp.status_code in _BREAKER_STATUSES:
                self.kill(url, f"robots.txt returned {resp.status_code}")
                rp.disallow_all = True  # be conservative
            elif resp.status_code == 200:
                rp.parse(resp.text.splitlines())
            else:
                rp.parse([])  # no robots -> allow
        except requests.RequestException as e:
            self.log(f"robots.txt fetch failed for {dom} ({e}); assuming allow")
            rp.parse([])
        self._robots[dom] = rp
        return rp

    def allowed(self, url: str) -> bool:
        rp = self.robots(url)
        try:
            return rp.can_fetch(USER_AGENT, url)
        except Exception:
            return True

    def crawl_delay(self, url: str) -> float:
        rp = self.robots(url)
        try:
            d = rp.crawl_delay(USER_AGENT)
        except Exception:
            d = None
        return max(DEFAULT_CRAWL_DELAY, float(d) if d else 0.0)

    def sitemaps_from_robots(self, url: str) -> list[str]:
        rp = self.robots(url)
        try:
            sm = rp.site_maps()
            return list(sm) if sm else []
        except Exception:
            return []

    # -- polite GET --------------------------------------------------------
    def get(self, url: str, *, respect_delay: bool = True):
        """Return requests.Response or None. Honours robots, delay, breaker."""
        if self.is_dead(url):
            return None
        if not self.allowed(url):
            self.log(f"robots disallows, skipping: {url}")
            return None
        dom = self._domain(url)
        if respect_delay:
            delay = self.crawl_delay(url)
            last = self._last_request_at.get(dom)
            if last is not None:
                wait = delay - (time.monotonic() - last)
                if wait > 0:
                    time.sleep(wait)
        # A slow-but-alive server (Andrew Lodge times out intermittently) or a dropped
        # connection (Strutt & Parker: RemoteDisconnected) is transient -- retry a couple
        # of times with backoff and a longer timeout before giving up.
        resp = None
        for attempt in range(3):
            try:
                resp = self.session.get(url, timeout=REQUEST_TIMEOUT * (1 + attempt),
                                        allow_redirects=True)
                break
            except (requests.Timeout, requests.ConnectionError) as e:
                self._last_request_at[dom] = time.monotonic()
                if attempt < 2:
                    time.sleep(3 * (attempt + 1))            # 3s, 6s -- polite, brief
                    continue
                self.log(f"GET failed {url} after {attempt + 1} tries: {e}")
                return None
            except requests.RequestException as e:
                self.log(f"GET failed {url}: {e}")
                self._last_request_at[dom] = time.monotonic()
                return None
        self._last_request_at[dom] = time.monotonic()
        if resp.status_code in _BREAKER_STATUSES:
            self.kill(url, f"GET {url} -> {resp.status_code}")
            return None
        if resp.status_code != 200:
            self.log(f"GET {url} -> {resp.status_code}")
            return None
        return resp


# ---------------------------------------------------------------------------
# Sitemap handling
# ---------------------------------------------------------------------------

def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _read_xml_bytes(content: bytes) -> ET.Element | None:
    # Handle gzip (either by content or .gz naming).
    if content[:2] == b"\x1f\x8b":
        try:
            content = gzip.decompress(content)
        except Exception:
            return None
    try:
        return ET.fromstring(content)
    except ET.ParseError:
        # Some sitemaps have a stray BOM / leading whitespace.
        try:
            return ET.fromstring(content.strip())
        except Exception:
            return None


def parse_sitemap(fetcher: Fetcher, url: str, depth: int = 0) -> list[dict]:
    """Return list of {loc, lastmod} entries, recursing into sitemap indexes."""
    if depth > 3:
        return []
    resp = fetcher.get(url)
    if resp is None:
        return []
    root = _read_xml_bytes(resp.content)
    if root is None:
        return []
    tag = _strip_ns(root.tag).lower()
    entries: list[dict] = []
    if tag == "sitemapindex":
        for sm in root:
            loc = None
            for child in sm:
                if _strip_ns(child.tag).lower() == "loc" and child.text:
                    loc = child.text.strip()
            if loc:
                entries.extend(parse_sitemap(fetcher, loc, depth + 1))
    else:  # urlset (or unknown -> try to read <url><loc>)
        for u in root:
            loc, lastmod = None, None
            for child in u:
                t = _strip_ns(child.tag).lower()
                if t == "loc" and child.text:
                    loc = child.text.strip()
                elif t == "lastmod" and child.text:
                    lastmod = child.text.strip()
            if loc:
                entries.append({"loc": loc, "lastmod": lastmod})
    return entries


def _detail_links_in_html(html: str, base: str) -> set[str]:
    out = set()
    for h in set(re.findall(r'href=["\']([^"\']+)["\']', html)):
        out.add(urljoin(base, h.split("#")[0]))
    return out


_PAGE_PARAM_KEYS = ("page", "pn", "pg", "p")


def _find_next_link(html: str, base: str) -> str | None:
    """Find a rel=next pagination link (SEO-standard on most property sites)."""
    for pat in (
        r'<link[^>]+rel=["\']next["\'][^>]+href=["\']([^"\']+)["\']',
        r'<a[^>]+rel=["\']next["\'][^>]*href=["\']([^"\']+)["\']',
        r'<a[^>]+href=["\']([^"\']+)["\'][^>]*rel=["\']next["\']',
    ):
        m = re.search(pat, html, re.IGNORECASE)
        if m:
            return urljoin(base, m.group(1).split("#")[0])
    return None


def _next_path_page(html: str, url: str) -> str | None:
    """Sites that page by path (…/sales/page-2) and give no rel=next: follow the page-N
    link for the next number, only if the page itself links to it."""
    cur = re.search(r"/page-(\d+)/?$", urlparse(url).path)
    n = int(cur.group(1)) + 1 if cur else 2
    root = re.sub(r"/page-\d+/?$", "", url.split("#")[0].split("?")[0]).rstrip("/")
    want = f"{root}/page-{n}"
    for h in re.findall(r'href=["\']([^"\'#?]+)', html):
        if urljoin(url, h).rstrip("/") == want:
            return want
    return None


def _guess_next_page(url: str) -> str | None:
    """Fallback when there's no rel=next: increment (or add) a page parameter."""
    parts = urlparse(url)
    q = dict(parse_qsl(parts.query))
    for k in _PAGE_PARAM_KEYS:
        if k in q:
            try:
                q[k] = str(int(q[k]) + 1)
            except ValueError:
                return None
            return urlunparse(parts._replace(query=urlencode(q)))
    q["page"] = "2"  # no page param yet -> try page 2
    return urlunparse(parts._replace(query=urlencode(q)))


def crawl_listing_pages(fetcher: Fetcher, start_url: str, base: str,
                        detail_patterns: list[str]) -> list[dict]:
    """Walk a paginated listing/search area, following the 'next page' link.

    Uses rel=next where present; otherwise increments a ?page= parameter. Stops
    at MAX_LISTING_PAGES, when two pages in a row add no new detail links, or
    when the domain's circuit-breaker trips.
    """
    collected: dict[str, dict] = {}
    visited: set[str] = set()
    queue: list[str] = [start_url]
    pages = 0
    no_new_streak = 0

    while queue and pages < MAX_LISTING_PAGES:
        url = queue.pop(0)
        if url in visited or fetcher.is_dead(url):
            continue
        visited.add(url)
        resp = fetcher.get(url)
        pages += 1
        if resp is None:
            break  # 404/blocked/breaker -> stop paginating this area
        html = resp.text

        new = 0
        for absu in _detail_links_in_html(html, base):
            if _looks_like_detail(absu, detail_patterns) and absu not in collected:
                collected[absu] = {"loc": absu, "lastmod": None}
                new += 1
        no_new_streak = no_new_streak + 1 if new == 0 else 0
        if no_new_streak >= 2:
            break

        nxt = _find_next_link(html, base) or _next_path_page(html, url) or _guess_next_page(url)
        if nxt and nxt not in visited and nxt != url:
            queue.append(nxt)

    fetcher.log(f"listing crawl {start_url}: {pages} page(s), {len(collected)} detail links")
    return list(collected.values())


# ---------------------------------------------------------------------------
# Detail-page extraction
# ---------------------------------------------------------------------------

def _iter_ld_nodes(data):
    """Yield dict nodes from JSON-LD, flattening @graph and lists."""
    if isinstance(data, list):
        for item in data:
            yield from _iter_ld_nodes(item)
    elif isinstance(data, dict):
        if "@graph" in data and isinstance(data["@graph"], list):
            for item in data["@graph"]:
                yield from _iter_ld_nodes(item)
        for k in ("mainEntity", "about", "itemOffered"):      # the home inside the page's record
            if isinstance(data.get(k), (dict, list)):
                yield from _iter_ld_nodes(data[k])
        yield data


def _ld_type_matches(node: dict) -> bool:
    t = node.get("@type")
    if t is None:
        return False
    types = [t] if isinstance(t, str) else (t if isinstance(t, list) else [])
    return any(str(x).lower() in _LD_PROPERTY_TYPES for x in types)


def _price_from_number(raw) -> int | None:
    try:
        val = int(round(float(str(raw).replace(",", "").replace("£", "").strip())))
    except (ValueError, TypeError):
        return None
    return val if _PRICE_MIN <= val <= _PRICE_MAX else None


_LD_WRAPPERS = {"webpage", "website", "realestatelisting", "product", "offer"}
_html_unescape = html.unescape       # extract_jsonld's argument is also called html

# schema.org's "InStock" is left out: sites keep it long after a sale is agreed
_AVAILABILITY = {"for sale": "For Sale", "limitedavailability": "Under Offer", "soldout": "Sold",
                 "under offer": "Under Offer", "sold": "Sold", "sold stc": "Sold STC"}


def _pin(lat, lng) -> dict:
    """A map position, if it is a believable one for southern England."""
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return {}
    return {"lat": round(lat, 6), "lng": round(lng, 6)} if 50.5 < lat < 52 and -2.5 < lng < 0.6 else {}


def extract_jsonld(html: str) -> dict:
    """Pull address/postcode/price/type from any JSON-LD property node."""
    out: dict = {}
    blocks = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html, re.DOTALL | re.IGNORECASE,
    )
    for block in blocks:
        raw = block.strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            # Some sites emit multiple concatenated objects or trailing commas.
            continue
        for node in _iter_ld_nodes(data):
            if not isinstance(node, dict):
                continue
            is_prop = _ld_type_matches(node)
            # address
            addr = node.get("address")
            types = node.get("@type")
            types = {str(t).lower() for t in ([types] if isinstance(types, str) else types or [])}
            if types & _LD_OFFICE_TYPES:
                # the agent's own office: remember its postcode so it's never used for a home
                if isinstance(addr, dict) and addr.get("postalCode"):
                    out.setdefault("_office_pcs", []).append(str(addr["postalCode"]).strip().upper())
                addr = None
                node = {k: v for k, v in node.items() if k != "geo"}
            elif isinstance(addr, dict) and addr.get("postalCode") and "postcode" not in out:
                out["postcode"] = str(addr["postalCode"]).strip().upper()
            if addr and "address" not in out:
                if isinstance(addr, dict):
                    # no street in the address? the home's name usually is the street
                    name = _html_unescape(str(node.get("name") or "")).strip()
                    street = addr.get("streetAddress") or ("" if _POOR_ADDRESS_RE.search(name) or types & _LD_WRAPPERS else name)
                    parts = [street] + [x for x in (addr.get("addressLocality"), addr.get("addressRegion"))
                                        if x and str(x).strip(" ,").split(",")[0].lower() not in street.lower()]
                    parts = [str(x).strip(" ,") for x in parts if x]
                    parts = [p for p in parts if p]
                    if parts:
                        out["address"] = ", ".join(parts)
                    pc = addr.get("postalCode")
                    if pc:
                        out["postcode"] = str(pc).strip().upper()
                elif isinstance(addr, str) and addr.strip():
                    out["address"] = addr.strip()
            geo = node.get("geo")
            if isinstance(geo, dict) and "lat" not in out:
                out.update(_pin(geo.get("latitude"), geo.get("longitude")))
            if is_prop and "ld_beds" not in out and str(node.get("numberOfBedrooms") or "").isdigit():
                out["ld_beds"] = int(node["numberOfBedrooms"])
            for o in (offers_ if isinstance(offers_ := node.get("offers"), list) else [offers_]):
                got = isinstance(o, dict) and _AVAILABILITY.get(str(o.get("availability") or "").split("/")[-1].lower())
                if got:
                    out.setdefault("ld_status", got)
            # name as address fallback
            if is_prop and "address" not in out and node.get("name"):
                out["address"] = str(node["name"]).strip()
            # price (offers may be nested)
            if "price" not in out:
                offers = node.get("offers")
                cand = None
                if isinstance(offers, dict):
                    cand = offers.get("price") or offers.get("lowPrice")
                elif isinstance(offers, list) and offers:
                    first = offers[0]
                    if isinstance(first, dict):
                        cand = first.get("price") or first.get("lowPrice")
                if cand is None:
                    cand = node.get("price")
                p = _price_from_number(cand) if cand is not None else None
                if p:
                    out["price"] = p
            # type
            if is_prop and "type" not in out:
                t = node.get("@type")
                tstr = t if isinstance(t, str) else (t[0] if isinstance(t, list) and t else None)
                # skip container/page @types - they are not dwelling types and only
                # leak as junk labels ("webpage", "realestatelisting", "product").
                if tstr and str(tstr).lower() not in {
                        "product", "offer", "place", "listing", "webpage", "website",
                        "realestatelisting", "organization", "breadcrumblist", "itemlist"}:
                    out["type"] = str(tstr)
            # description (feeds downstream planning-signal detection)
            # only the home's own record: the site's and the agent's slogan are in there too
            if "description" not in out and is_prop and node.get("description"):
                out["description"] = str(node["description"]).strip()
            # main photo (schema.org image: string | list | ImageObject)
            if "image" not in out and node.get("image"):
                img = node["image"]
                if isinstance(img, list) and img:
                    img = img[0]
                if isinstance(img, dict):
                    img = img.get("url") or img.get("contentUrl")
                if isinstance(img, str) and img.strip().startswith("http"):
                    out["image"] = img.strip()
    return out


_NOT_PHOTO_RE = re.compile(r"logo|favicon|icon|placeholder|sprite|avatar|homepage|banner|no-?image|coming-?soon|yoast|default|ombudsman|propertymark|/themes/|/plugins/|badge|award|\barla\b|\bnaea\b|\btsi\b", re.I)
_IMG_URL_RE = re.compile(r"https?:\\?/\\?/[^\"'\s)<>]+?\.(?:jpe?g|webp|png)", re.I)
_REF_RE = re.compile(r"[a-z]{3}\d{6}", re.I)


def poor_image(url) -> bool:
    """No photo, or the agent's logo standing in for one."""
    return not url or bool(_NOT_PHOTO_RE.search(str(url).split("//", 1)[-1].partition("/")[2]))


def best_photo(page_html: str, url: str, first=None):
    """The home's own photo. Some sites give their logo as the page's share image, or none at
    all; then take the first photo on the page filed under this home's reference."""
    if not poor_image(first):
        return first
    seen = [u.replace("\\/", "/") for u in _IMG_URL_RE.findall(page_html or "")]
    seen = [html.unescape(u) for u in dict.fromkeys(seen) if not poor_image(u)]
    refs = [m.lower() for m in _REF_RE.findall(url or "")]
    for u in seen:
        if any(ref in u.lower() for ref in refs):
            return u
    return next((u for u in seen if re.search(r"/(?:properties|pictures)/", u, re.I)), None)


_IMG_PATH_RE = re.compile(r"(?<=[\"'(\s,=])/(?!/)[^\"'\s)<>]+?\.(?:jpe?g|webp|png)", re.I)
_SIZE_RE = re.compile(r"[-_/]\d{2,4}x\d{2,4}(?=[-_/.])|_(?:max|hd|sm|md|lg|thumb)\w*(?=\.)|-scaled(?=\.)|@2x(?=\.)", re.I)


def photos(page_html: str, url: str, limit: int = 10) -> list:
    """This home's own photos, one of each (sites list the same picture at several sizes)."""
    from urllib.parse import unquote, urljoin
    page = (page_html or "").replace("\\/", "/")
    found = _IMG_URL_RE.findall(page) + [urljoin(url, u) for u in _IMG_PATH_RE.findall(page)]     # some sites leave their own name off
    seen = list(dict.fromkeys(unquote(html.unescape(u)) for u in found))
    seen = [u for u in seen if not poor_image(u) and "{" not in u and not re.search(r"openstreetmap|/tiles?[/.]|\btile\.|maps\.g|arcgis|staticmap", u, re.I)]
    refs = [m.lower() for m in _REF_RE.findall(url or "")]
    mine = [u for u in seen if any(ref in u.lower() for ref in refs)] \
        or [u for u in seen if re.search(r"/(?:properties|pictures)/", u, re.I)]
    if not mine:                             # no reference in the address: take the page's one big gallery
        groups: dict = {}
        for u in seen:
            groups.setdefault(u.rsplit("/", 2)[0], []).append(u)
        top = max(groups.values(), key=len, default=[])
        mine = top if len(top) >= 4 else []
    out = {}
    for u in mine:
        if not re.search(r"floor[-_ ]?plan|epc|\bmap\b", u, re.I):
            out.setdefault(_SIZE_RE.sub("", "/" + "/".join(u.rsplit("/", 2)[-2:])).lower(), u)
    return list(out.values())[:limit]


def extract_meta(html: str) -> dict:
    """OpenGraph / meta fallback."""
    out = {}
    def meta(prop):
        m = re.search(
            r'<meta[^>]+(?:property|name)=["\']%s["\'][^>]+content=["\']([^"\']+)["\']' % re.escape(prop),
            html, re.IGNORECASE)
        if not m:
            m = re.search(
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']%s["\']' % re.escape(prop),
                html, re.IGNORECASE)
        return m.group(1).strip() if m else None

    title = meta("og:title")
    desc = meta("og:description")
    price_amt = meta("product:price:amount") or meta("og:price:amount")
    if title:
        out["address"] = re.sub(r"\s+", " ", title)
    if price_amt:
        p = _price_from_number(price_amt)
        if p:
            out["price"] = p
    # title tag fallback for address
    if "address" not in out:
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.DOTALL | re.IGNORECASE)
        if m:
            out["address"] = re.sub(r"\s+", " ", m.group(1)).strip()
    if desc:
        out["description"] = desc
    img = meta("og:image") or meta("og:image:secure_url") or meta("twitter:image")
    if img and img.strip().startswith("http"):
        out["image"] = img.strip()
    out["_text_blob"] = " ".join(x for x in (title, desc) if x)
    return out


def _visible_text(page_html: str) -> str:
    if _HAVE_BS4:
        try:
            soup = BeautifulSoup(page_html, "html.parser")
            for s in soup(["script", "style", "noscript"]):
                s.extract()
            return re.sub(r"\s+", " ", soup.get_text(" "))
        except Exception:
            pass
    # stdlib fallback. Crucially, DECODE HTML entities -- otherwise a price
    # written as "&pound;850,000" or "&#163;850,000" keeps its literal entity
    # and the "£" price regex never matches, silently producing a £0 listing.
    txt = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", page_html)
    txt = re.sub(r"(?s)<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt)


# og:title is very often "Property address | Agent Name" (or with a – / — separator).
# Keep only the address half so the agent's name doesn't pollute the address (and the
# postcode/type detectors that read it).
_AGENT_PIPE_RE = re.compile(r"\s*[|–—]\s.*$")
_AGENT_DASH_RE = re.compile(
    r"\s-\s.*\b(estate agents?|property|properties|lettings|sales|homes|& partners|"
    r"residential)\b.*$", re.IGNORECASE)
# an outward code (GU9, GU10, RG29) NOT followed by an inward code
_OUTWARD_RE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\b(?!\s*\d[A-Z]{2})", re.IGNORECASE)


def _strip_agent_suffix(s: str) -> str:
    s = _AGENT_PIPE_RE.sub("", s or "")
    s = _AGENT_DASH_RE.sub("", s)
    return s.strip(" ,|-–—")


def _resolve_postcode(address: str, existing: str, blob: str, not_these=()) -> str:
    """Postcode for a listing, guarding against the agent's OWN office postcode that
    frequently sits in the page footer/schema. Priority:
      1. a FULL postcode written in the address itself (most trustworthy);
      2. a full postcode found elsewhere (JSON-LD, then page text) - but ONLY if its
         outward code matches the address's outward code (else it's likely the office);
      3. the address's outward code alone (correct town, geocoded to its centroid).
    Returns a full or outward-only postcode, or ''."""
    addr = address or ""
    m = _POSTCODE_RE.search(addr)
    if m:
        return f"{m.group(1).upper()} {m.group(2).upper()}"
    ow = _OUTWARD_RE.search(addr)
    addr_outward = ow.group(1).upper() if ow else None
    cand = None
    office = {re.sub(r"\s+", "", p).upper() for p in not_these}
    for src in (existing, blob):
        for mm in _POSTCODE_RE.finditer(src or ""):
            pc = f"{mm.group(1).upper()} {mm.group(2).upper()}"
            if pc.replace(" ", "") not in office:
                cand = pc
                break
        if cand:
            break
    if cand and (addr_outward is None or cand.split()[0] == addr_outward):
        return cand
    return addr_outward or ""


def parse_price_from_text(text: str) -> int | None:
    for m in _PRICE_COMMA_RE.finditer(text):
        p = _price_from_number(m.group(1))
        if p:
            return p
    for m in _PRICE_SHORT_RE.finditer(text):
        num, unit = m.group(1), m.group(2).lower()
        try:
            val = float(num) * (1_000_000 if unit == "m" else 1_000)
        except ValueError:
            continue
        val = int(round(val))
        if _PRICE_MIN <= val <= _PRICE_MAX:
            return val
    for m in _PRICE_PLAIN_RE.finditer(text):
        p = _price_from_number(m.group(1))
        if p:
            return p
    return None


def parse_postcode_from_text(text: str) -> str | None:
    m = _POSTCODE_RE.search(text)
    if m:
        return f"{m.group(1).upper()} {m.group(2).upper()}"
    return None


def guess_type(text: str) -> str | None:
    low = text.lower()
    for kw, label in _TYPE_KEYWORDS:      # whole words: "Barnstaple" is not a barn
        if re.search(r"\b" + re.escape(kw).replace(r"\ ", r"[\s-]+") + r"s?\b", low):
            return label
    return None


def parse_status(text: str) -> str | None:
    low = text.lower()
    for phrase, label in [
        ("under offer", "Under Offer"),
        ("sold stc", "Sold STC"),
        ("sold subject to contract", "Sold STC"),
        ("sale agreed", "Sale Agreed"),
        ("let agreed", "Let Agreed"),
        ("new instruction", "New"),
        ("coming soon", "Coming Soon"),
    ]:
        if phrase in low:
            return label
    return None


_POA_RE = re.compile(
    r"price\s+on\s+application|price\s+on\s+request|poa\b|guide\s+price\s+t\.?b\.?c|"
    r"price\s+guide\s+t\.?b\.?c|offers\s+invited",
    re.IGNORECASE,
)


# Bump when extract_listing learns to read something new: stored listings read by an older
# version are then re-read gradually (see run_agent), within the usual per-run budget.
PARSER_V = 3
# The same for listing_facts.py (plot, warnings and so on). Homes that could make Scout's list are
# re-read for these first; the rest pick them up at their usual re-read.
FACTS_V = 1
FACTS_REREADS = 15       # at most this many of those per agent per run
LISTED_FILE = os.environ.get("LISTED_FILE", "docs/properties.json")   # what Scout is showing now
MAX_REREADS_PER_AGENT = int(os.environ.get("AGENTS_MAX_REREADS", "40"))
MAX_OUTSIDE_PATCH = int(os.environ.get("AGENTS_MAX_OUTSIDE", "10"))  # per agent per run
OUTSIDE_SHARE = 2       # of the day's pages, kept for homes outside the patch when there are any
LISTED_SHARE = 3        # and for homes on Scout's list that are due another look
RECHECK_DAYS = 4        # re-read a patch home this often if the day's pages allow, so "sold" is noticed
KEEP_UNSEEN_DAYS = 7    # drop a home its agent hasn't listed (or let us see) for this long
OFFICE_HOMES = 8        # this many homes on one postcode = the agent's office
BLOCK_REST_DAYS = 3     # after a site refuses us, leave it alone this long

_OTHER_HOMES_RE = re.compile(r"similar|related|other propert|you may also|contact|enquir|arrange", re.I)
_STATUS_RES = [
    (re.compile(r"\bsstc\b|\bsold\s*(?:\(?stc\)?|subject to contract)", re.I), "Sold STC"),
    (re.compile(r"\bunder offer\b", re.I), "Under Offer"),
    (re.compile(r"\bsale agreed\b", re.I), "Sale Agreed"),
    (re.compile(r"\blet agreed\b", re.I), "Let Agreed"),
    (re.compile(r"\bsold\b(?!\s+(?:as seen|via|by|with|right|prices?|on behalf|separately|in\b))(?<!being sold)(?<!be sold)(?<!recently sold)", re.I), "Sold"),
    # only as a label of its own ("For Sale", "… - For Sale"): "3 bed house for sale" often
    # stays in the heading long after the home has sold
    (re.compile(r"(?:^|[|\-–:])\s*(?:for sale|available)\b", re.I), "For Sale"),
]
_BADGE_RE = re.compile(r"flash|status|badge|ribbon|banner-label", re.I)


_BEDLINE_RE = re.compile(
    r"(\d{1,2})\s*bed(?:room)?s?\b[\s,\-–]*(?:\d+\s*bath\w*[\s,]*)?"
    r"((?:(?:semi|link)[\s-]*detached|detached|end[\s-]*(?:of[\s-]*)?terraced?|mid[\s-]*terraced?|terraced?)?\s*"
    r"(?:house|home|bungalow|maisonette|apartment|flat|cottage|chalet|property|studio)"
    r"(?:\s*[-–]\s*(?:semi[\s-]*detached|detached|terraced|end terrace|mid terrace))?)", re.I)
_LET_RE = re.compile(r"\bto (?:let|rent)\b|\bpcm\b|per calendar month|\bpw\b", re.I)
_STOP_HEAD_RE = re.compile(r"similar|sold prices|related|other propert|more propert|nearby propert|you may also"
                           r"|^\s*properties (?:for sale|to let)\s*$", re.I)


def bed_line(*texts):
    """First "N bed <type>" phrase that names a real type. Returns (beds, type label, where)."""
    for i, t in enumerate(texts):
        for m in _BEDLINE_RE.finditer(t or ""):
            label = guess_type(m.group(2))
            if label:
                return int(m.group(1)), label, (i, m.start(), m.end())
    return None, None, None


def main_home_text(page_html: str) -> tuple[str, str, str]:
    """(heading text, status text, body text) for THE home the page is about.

    Agents' pages also carry other homes ("Similar properties"), so matching words anywhere
    on the page labels nearly everything "Sold STC". Read the title and the headings from the
    top, and stop at the first heading that starts another section."""
    if not _HAVE_BS4:
        m = re.search(r"(?is)<h1\b[^>]*>(.*?)</h1>", page_html)
        h1 = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))) if m else ""
        return h1, h1, ""
    soup = BeautifulSoup(page_html, "html.parser")
    title = re.sub(r"\s+", " ", soup.title.get_text(" ")).strip() if soup.title else ""
    for s in soup(["script", "style", "noscript", "select", "nav", "title"]):
        s.extract()
    heads, badges = [], []
    for el in soup.find_all(True):
        if el.name in ("h1", "h2", "h3", "h4"):
            t = re.sub(r"\s+", " ", el.get_text(" ")).strip()
            if heads and _STOP_HEAD_RE.search(t):
                el.insert_before("\x00")      # everything after this belongs to other homes
                break
            if heads and _OTHER_HOMES_RE.search(t):
                break
            if t:
                heads.append(t)
        elif el.name in ("div", "span", "p", "figcaption") and _BADGE_RE.search(" ".join(el.get("class") or [])):
            t = re.sub(r"\s+", " ", el.get_text(" ")).strip()
            if t and len(t) <= 30:
                badges.append(t)
    head = " | ".join(heads[:4])
    body = re.sub(r"[ \t\r\n]+", " ", soup.get_text(" ")).split("\x00")[0]
    # the <title> says "for sale" even once sold, so it never decides the status
    return (head + " | \x01" + title), " | ".join(badges[:2] + heads[:4]), body


def status_from(text: str) -> str | None:
    for rx, label in _STATUS_RES:
        if rx.search(text or ""):
            return label
    return None


def looks_poa(text: str) -> bool:
    """True when the page says the price is on application / not published, so a
    missing price is intentional (POA), not a failed extraction."""
    return bool(_POA_RE.search(text or ""))


def parse_beds(text: str) -> int | None:
    m = re.search(r"(\d{1,2})\s*(?:bed(?:room)?s?)\b", text, re.IGNORECASE)
    if m:
        try:
            n = int(m.group(1))
            if 0 < n <= 15:
                return n
        except ValueError:
            pass
    return None


_RECORD_RE = re.compile(r"\[([a-z_]+)\]\s*=>\s*Array\s*\(\s*\[0\]\s*=>\s*([^\n)]*)")
_STYLES = {"SEMI": "Semi-Detached", "DET": "Detached", "DETA": "Detached", "DETACHED": "Detached", "LINK": "Detached",
           "TERR": "Terraced", "MID": "Terraced", "EOT": "End Terrace", "FLAT": "Apartment/Flat",
           "MAIS": "Maisonette", "BUNG": "Bungalow"}


def printed_record(page_html: str) -> dict:
    """Curchods prints each home's record into the page: "[status_text] => Array ( [0] => Sold".
    It is exact, so it beats guessing from headings. Only the facts shown to buyers are used."""
    if "[status_text] =>" not in page_html and "[status_text] =&gt;" not in page_html:
        return {}
    raw = {k: v.strip() for k, v in _RECORD_RE.findall(html.unescape(page_html))}
    out = {}
    kind = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", raw.get("type", "")).lower()        # "flatApartment"
    label, style = guess_type(kind), _STYLES.get(raw.get("style", "").upper())
    if re.fullmatch(r"(?:GF|FF|SF|TF|LG)LR|FLAT|MAIS|STUD|PENT", raw.get("style", "").upper()):
        label = label if label in ("Apartment/Flat", "Maisonette") else "Apartment/Flat"    # ground floor flat…
    if _pin(raw.get("latitude"), raw.get("longitude")):
        out.update(_pin(raw.get("latitude"), raw.get("longitude")))
    if label in (None, "Country House", "Cottage"):      # "Country House" is their catch-all
        label = style or label
    if label:
        out["type"] = label
    if raw.get("beds", "").isdigit() and int(raw["beds"]):
        out["beds"] = int(raw["beds"])
    if raw.get("price", "").isdigit() and _PRICE_MIN <= int(raw["price"]) <= _PRICE_MAX:
        out["price"] = int(raw["price"])
    if _POSTCODE_RE.fullmatch(raw.get("postcode", "")):
        out["postcode"] = raw["postcode"].upper()
    st = raw.get("status_text") or ""
    out["status"] = "To Let" if raw.get("department", "").upper() in ("RL", "LETTINGS") else status_from(st)
    out["town"] = raw.get("town") or ""
    out["desc"] = re.sub(r"<[^>]+>|\s+", " ", raw.get("summary") or "").strip()[:600]
    return {k: v for k, v in out.items() if v}


_PH_STATUS = {"for-sale": "For Sale", "available": "For Sale", "under-offer": "Under Offer", "sold": "Sold",
              "sold-stc": "Sold STC", "sold-subject-to-contract": "Sold STC", "sale-agreed": "Sale Agreed",
              "completed": "Sold", "exchanged": "Sold", "to-let": "To Let", "let": "Let Agreed", "let-agreed": "Let Agreed"}


def hidden_record(page_html: str, url: str) -> dict:
    """Facts the site stamps in its own code rather than on the page. The most reliable source
    there is: it can't be confused by other homes further down.

    * Property Hive (Mackenzie Smith, Clarke Gammon, Grantley, Bridges) labels <body> with
      "availability-sold-stc property_type-end-of-terrace-house".
    * Charters, Purplebricks and Keats Fearn embed the home's record as data."""
    out: dict = {}
    m = re.search(r'(?is)<body[^>]*class=["\']([^"\']*)["\']', page_html)
    if m and "department-" in m.group(1):
        cls = m.group(1).split()
        def val(prefix):
            return [c[len(prefix):] for c in cls if c.startswith(prefix)]
        for v in val("availability-"):
            out["status"] = _PH_STATUS.get(v) or status_from(v.replace("-", " "))
        for v in val("property_type-"):
            out["type"] = guess_type(v.replace("-", " ")) or out.get("type")
        if any("letting" in v for v in val("department-")) and out.get("status") != "Let Agreed":
            out["status"] = "To Let"
    data = page_html.replace('\\"', '"')
    slug = [p for p in urlparse(url).path.split("/") if p]
    ref = re.search(r"(\d{6,})", url)
    here = None
    if len(slug) > 1:                                           # Charters
        here = re.search(r'"property_type":"([^"]*)","status":"([^"]*)"[^{}]{0,200}"slug":"'
                         + re.escape(slug[-2]) + '"', data)
        if here:
            out["type"], out["status"] = guess_type(here.group(1)), status_from(here.group(2))
            pc = re.search(r'"postcode":"([^"]*)"', data)
            if pc and _POSTCODE_RE.fullmatch(pc.group(1).strip()):
                out["postcode"] = pc.group(1).strip().upper()
    if slug and not here:                                       # Seymours
        here = re.search(r'"slug":"' + re.escape(slug[-1]) + r'"[^{}]{0,400}\{[^{}]{0,400}\},"availability":"([^"]*)"', data)
        if here:
            out["status"] = status_from(here.group(1))
    if ref and not here:
        pb = re.search(r'"property_id":%s,"sale_type":"[^"]*","status":"([^"]*)"' % ref.group(1), data)
        if pb:                                                  # Purplebricks
            out["status"] = "For Sale" if pb.group(1) == "LIVE" else status_from(pb.group(1).replace("_", " "))
        kf = re.search(r'"lat":([\d.]+),"lng":(-?[\d.]+),"id":%s\b[^{}]*?"status":"([^"]*)"' % ref.group(1), data)
        if kf:                                                  # Keats Fearn
            out.update(_pin(kf.group(1), kf.group(2)), status=status_from(kf.group(3)))
    if "lat" not in out:
        pins = {(p["lat"], p["lng"]) for a, b in
                re.findall(r'"latitude":"?([\d.]+)"?,"longitude":"?(-?[\d.]+)', data, re.I) if (p := _pin(a, b))}
        if len(pins) == 1:                                      # more than one: can't tell which is ours
            out["lat"], out["lng"] = pins.pop()
    return {k: v for k, v in out.items() if v}


_NUM = {w: i for i, w in enumerate("one two three four five six seven eight nine ten".split(), 1)}
_WORD_BEDS_RE = re.compile(r"\b(%s)[\s-]+(?:double[\s-]+)?bed(?:room)?(?:ed)?\b" % "|".join(_NUM), re.I)
# "generous detached family home", "semi-detached Grade II listed cottage" -- but not "detached garage"
# "terrace" alone doesn't count: "a broad terrace adjoins the house" is a patio
_PROSE_RE = re.compile(r"\b((?:semi[\s-]*|link[\s-]*)?detached|end[\s-]+(?:of[\s-]+)?terraced?|mid[\s-]+terraced?|terraced)"
                       r"((?:[\s,]+(?!garage|garden|office|studio|annexe|outbuilding|barn|workshop|and\b|with\b)[\w-]+){0,5}?)"
                       r"[\s,]+(bungalow|house|home|cottage|residence|property|chalet)s?\b", re.I)
_VAGUE = {"", "residence", "house", "accommodation", "singlefamilyresidence", "property", "place"}
_POOR_ADDRESS_RE = re.compile(r"^\s*(?:\d+\s*bed|local area|house for|apartment for|flat for|bungalow for|property for|"
                              r"land for|property\s*$)|\bfor sale\b", re.I)


def tidy_address(rec: dict, h1: str, title: str) -> str:
    """The street and place, when the site's own field is a headline or misses the town."""
    addr = (rec.get("address") or "").strip()
    in_title = re.search(r"\b(?:for sale|to rent|bedrooms?)\b[^|]*?\bin (.+?)(?: at £| \||\s*\(ref|$)", title or "", re.I)
    place = in_title.group(1).strip(" ,") if in_title else ""
    if _POOR_ADDRESS_RE.search(addr):
        h1 = re.sub(r"\s*\d+\s*bed(?:room)?s?\b.*$", "", h1 or "", flags=re.I).strip(" ,|")
        if h1 and "," in h1 and not _POOR_ADDRESS_RE.search(h1):
            return re.sub(r"\s+,", ",", h1)
        return place if "," in place else addr
    # "High Street, Surrey" -> "High Street, Rowledge, GU10"
    if re.fullmatch(r"[^,]+(?:,\s*(?:Surrey|Hampshire))?", addr) and place.lower().startswith(addr.split(",")[0].lower()) \
            and place.count(",") > addr.count(",") - 1 and "," in place:
        return place
    return addr


# A plot with permission for a 5-bed house is listed as "5 bedroom Land": not a cheap house.
_PLOT_RE = re.compile(r"\d\s*bed(?:room)?s?\s+(?:land|plot)\b|\bland \(residential\)|\bland for sale\b"
                      r"|\b(?:single|individual|a|an) (?:building|development|self[- ]build) plot\b(?! (?:to|at) the)", re.I)
_ABOUT_HOME_RE = re.compile(r"\b(?:bed(?:room)?s?|bungalow|cottage|garden|kitchen|reception|cul[- ]de[- ]sac|"
                            r"detached|terraced|apartment|family home|period home)\b", re.I)
_AREA_RE = re.compile(r"(\d{1,2},?\d{3}|\d{2,3}(?:\.\d+)?)\s*(?:[-–]\s*[\d,.]+\s*)?"
                      r"(sq\.?\s*(?:ft|feet)|sqft|square f(?:ee|oo)t|ft²|sq\.?\s*m\b|sqm|m²|square met)", re.I)
_NOT_FLOOR_RE = re.compile(r"plot|garden|garage|land|grounds|outbuilding|office|studio|annexe|barn|workshop|potential", re.I)


def floor_area(body: str) -> int | None:
    """Floor area in square metres, when the agent states it for the house itself."""
    for m in _AREA_RE.finditer(body):
        if _NOT_FLOOR_RE.search(body[max(0, m.start() - 45):m.start()]):
            continue
        n = float(m.group(1).replace(",", ""))
        m2 = n if re.search(r"m\b|m²|met|sqm", m.group(2), re.I) and "f" not in m.group(2).lower() else n * 0.0929
        if 35 <= m2 <= 700:
            return round(m2)
    return None


def extract_listing(page_html: str, url: str) -> dict:
    """Combine JSON-LD -> meta -> text heuristics into one record."""
    rec: dict = {"link": url}
    ld = extract_jsonld(page_html)
    rec.update({k: v for k, v in ld.items() if v})

    meta = extract_meta(page_html)
    for k in ("address", "price", "image"):
        if not rec.get(k) and meta.get(k):
            rec[k] = meta[k]
    rec["image"] = best_photo(page_html, url, rec.get("image"))
    rec["images"] = photos(page_html, url)

    text = _visible_text(page_html)
    # decode entities in the combined blob too: og:title/description come through raw, so
    # a price written "&pound;650,000" in the description would otherwise be missed.
    blob = html.unescape((meta.get("_text_blob", "") + " " + text)).strip()

    # Clean the address first: drop the "| Agent Name" tail and decode entities, so the
    # address (and the postcode/type read from it) isn't polluted by the agent's branding.
    if rec.get("address"):
        rec["address"] = _strip_agent_suffix(html.unescape(rec["address"]))

    head, status_text, body = main_home_text(page_html)
    h1, title = head.split(" | ")[0], head.split(" | ", 1)[-1] if not _HAVE_BS4 else head.split("\x01")[-1]
    head = head.replace("\x01", "")
    rec["address"] = tidy_address(rec, h1.replace("\x01", ""), title)

    if not rec.get("price"):
        p = parse_price_from_text(blob)
        if p:
            rec["price"] = p
    # Postcode: address-first, and never silently adopt the agent's office postcode.
    # The home's own postcode from its schema is trusted as it stands. Otherwise look in the
    # page's own summary first, and never accept the agent's office postcode.
    office_pcs = rec.pop("_office_pcs", [])
    rec["postcode"] = _resolve_postcode(rec.get("address", ""), rec.get("postcode", ""),
                                        meta.get("_text_blob", "") + " " + blob, office_pcs)
    if not rec.get("type"):
        # match the type on the address + the property description only, NOT the whole
        # page: nav/footer words like "New Developments" were mis-typing normal homes.
        t = guess_type(rec.get("address", "") + " " + (meta.get("description") or ""))
        if t:
            rec["type"] = t

    # "3 bed semi-detached house": agents put it in a heading, a label or the summary.
    summary = " ".join((meta.get("description") or "", rec.get("description") or ""))
    slug = re.sub(r"[-/_]+", " ", urlparse(url).path)          # "4-bedroom-detached-house-for-sale-in-…"
    line_beds, line_type, where = bed_line(head, meta.get("_text_blob", ""), body, slug)
    words = _WORD_BEDS_RE.search(summary) or _WORD_BEDS_RE.search(body)
    beds = (line_beds or rec.pop("ld_beds", None) or parse_beds(head)
            or (_NUM[words.group(1).lower()] if words else None) or parse_beds(body or blob))
    rec.pop("ld_beds", None)
    if beds is not None:
        rec["beds"] = beds
    # That line beats schema.org's vague "Residence".
    head_type = line_type or guess_type(head)
    if head_type and head_type not in ("Land/Plot", "Development", "Farm"):
        rec["type"] = head_type
    status = status_from(status_text)
    if not status:
        # some agents print "Sold" as a small label beside the price or the bed line
        spots = [(m.start() - 160, m.end() + 160) for m in [_BEDLINE_RE.search(body)] if m]
        if rec.get("price"):
            spots += [(m.start() - 40, m.end() + 40) for m in
                      [re.search(r"£\s*" + re.escape(f"{rec['price']:,}"), body)] if m]
        for a, b in spots:
            near_line = status_from(body[max(0, a):b])
            if near_line and near_line != "For Sale":
                status = near_line
                break
    if _LET_RE.search(head) or (m_ := _BEDLINE_RE.search(body)) and _LET_RE.search(body[m_.start():m_.end() + 60]):
        status = "To Let"
    status = status or rec.get("ld_status")
    rec.pop("ld_status", None)
    if status:
        rec["status"] = status
    rec.update(hidden_record(page_html, url))
    at = body.find(f"£{rec['price']:,}") if rec.get("price") else -1
    if _PLOT_RE.search(head + " " + (body[max(0, at - 120):at + 900] if at >= 0 else "")):
        rec["type"] = "Land/Plot"
    if str(rec.get("type") or "").lower() in _VAGUE:
        # nothing says what it is outright: use the agent's own opening words
        m = _PROSE_RE.search(summary) or _PROSE_RE.search(body[max(0, body.find("£")):][:3000])
        kind = guess_type(m.group(1) + " " + ("bungalow" if m.group(3).lower() in ("bungalow", "chalet") else "")) if m else None
        lead = re.search(r"\b(bungalow|maisonette|apartment|flat|garage|parking space|paddock|woodland)s?\b", summary[:200], re.I)
        rec["type"] = kind or (guess_type(lead.group(1)) or "Land/Plot" if lead else None)
        if not rec["type"]:
            rec.pop("type")
    known = printed_record(page_html)
    town = known.pop("town", "")
    rec.update(known)
    blurb_known = known.get("desc")
    if known and (rec.get("address") or "").strip().lower() in ("", "property"):
        rec["address"] = ", ".join(x for x in (town, rec.get("postcode")) if x)
    size = floor_area(body)
    if size:
        rec["floor_m2"] = size
    rec["v"] = PARSER_V
    rec["facts"], rec["fv"] = read_facts(body, rec.get("price")), FACTS_V
    if is_gone(body):
        rec["status"] = "Withdrawn"        # the page is still up, the home isn't for sale
    # Mark deliberately-unpriced listings so downstream shows "POA" instead of £0.
    if not rec.get("price") and looks_poa(blob):
        rec["price_qualifier"] = "POA"
    # A short description snippet -- feeds the engine's planning-potential detection
    # (barn conversion / prior approval / development opportunity). Capped to keep the
    # committed JSON small; keyword detection needs the gist, not the full brochure.
    # Some agents put a slogan in the page summary, so prefer whichever text talks about a home.
    start = max(0, body.find(f"£{rec['price']:,}")) if rec.get("price") else 0
    blurb = re.search(r"(?:full (?:property )?description|about the property|utilities info the property|"
                      r"property details)\W*", body[start:start + 4000], re.I)
    start += blurb.end() if blurb else 0
    desc = next((d for d in (rec.get("description"), meta.get("description")) if d and _ABOUT_HOME_RE.search(d) and "=> Array" not in d
                 and not re.search(r"\(ref\b|for sale in\b.{0,80}$", d, re.I)),
                body[start:start + 900] or meta.get("description") or text)
    desc = blurb_known or desc
    if desc:
        rec["desc"] = re.sub(r"\s+", " ", desc).strip()[:600]
    rec.pop("description", None)
    return rec


# ---------------------------------------------------------------------------
# State (snapshot) -- powers diffing + price-reduction signal
# ---------------------------------------------------------------------------

def load_state(path: str = STATE_FILE) -> dict:
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"listings": {}}  # url -> record


def save_state(state: dict, path: str = STATE_FILE):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Per-agent run
# ---------------------------------------------------------------------------

def _looks_like_detail(url: str, patterns: list[str]) -> bool:
    if not patterns:
        return True
    return any(re.search(p, url) for p in patterns)


def gather_candidate_urls(fetcher: Fetcher, agent: dict) -> list[dict]:
    """Return [{loc, lastmod}] candidate property URLs for one agent."""
    candidates: list[dict] = []
    seen: set[str] = set()

    def add(entry):
        loc = entry.get("loc")
        if loc and loc not in seen:
            seen.add(loc)
            candidates.append(entry)

    # 1) explicit sitemaps
    for sm in agent.get("sitemaps", []) or []:
        for e in parse_sitemap(fetcher, sm):
            add(e)

    # 2) discovery via robots.txt (only if asked, or nothing found yet)
    if agent.get("discover") or (not candidates and not agent.get("listing_pages")):
        # Derive a homepage to read robots.txt from. An explicit "home" is used
        # first -- this is the ONLY anchor a discover-only agent has (no sitemap,
        # no listing page), so without it discovery silently does nothing.
        home = (agent.get("home")
                or next(iter((agent.get("sitemaps") or [])
                             + (agent.get("listing_pages") or [])), None))
        if not home:
            fetcher.log(f"{agent.get('name','?')}: discover set but no home/sitemap/"
                        f"listing_pages anchor -- cannot find robots.txt, skipping")
        else:
            sms = fetcher.sitemaps_from_robots(home)
            if not sms:
                fetcher.log(f"{agent.get('name','?')}: robots.txt lists no sitemap at "
                            f"{urlparse(home).netloc}")
            for sm in sms:
                for e in parse_sitemap(fetcher, sm):
                    add(e)

    # 3) listing-page mode (auto-paginated: follows the 'next page' link)
    lp_patterns = agent.get("detail_patterns", [])
    for lp in agent.get("listing_pages", []) or []:
        base = f"{urlparse(lp).scheme}://{urlparse(lp).netloc}"
        for e in crawl_listing_pages(fetcher, lp, base, lp_patterns):
            add(e)

    # filter to detail pages
    patterns = agent.get("detail_patterns", [])
    filtered = [e for e in candidates if _looks_like_detail(e["loc"], patterns)]
    if agent.get("prefer"):          # stable: patch homes first, so the cap never cuts them
        filtered.sort(key=lambda e: not re.search(agent["prefer"], e["loc"], re.I))
    if len(filtered) > MAX_URLS_PER_AGENT:
        fetcher.log(f"{agent['name']}: {len(filtered)} URLs, capping to {MAX_URLS_PER_AGENT}")
        filtered = filtered[:MAX_URLS_PER_AGENT]
    return filtered


def in_patch(url: str, rec: dict | None = None) -> bool:
    """Is this home in or next to the patch? The postcode decides once we have read it."""
    pc = str((rec or {}).get("postcode") or "").upper()
    if pc:
        return bool(re.match(r"GU(?:9|10)\b", pc))
    return bool(re.search(PATCH_PREFER, f"{url} {(rec or {}).get('address') or ''}", re.I))


def could_list(rec: dict) -> bool:
    """Could this home make Scout's list? Detached (or unstated), and inside the budget."""
    return (rec.get("price") or 0) <= 850_000 and not re.search(
        r"semi|terrace|flat|apartment|maisonette|land|plot|development", str(rec.get("type") or ""), re.I)


def _days_since(iso: str | None) -> float:
    import datetime
    try:
        then = datetime.datetime.fromisoformat(str(iso).replace("Z", ""))
        return (datetime.datetime.utcnow() - then).total_seconds() / 86400
    except (TypeError, ValueError):
        return 9999.0


def listed_now() -> frozenset:
    """Pages of the homes Scout is showing. They are read first, wherever they are."""
    try:
        with open(LISTED_FILE, encoding="utf-8") as fh:
            return frozenset(u for p in json.load(fh)["properties"] if (u := (p.get("source") or {}).get("url")))
    except (OSError, ValueError, KeyError, TypeError):
        return frozenset()


def run_agent(fetcher: Fetcher, agent: dict, state: dict, listed: frozenset = frozenset()) -> tuple[int, int]:
    """Fetch/refresh one agent. Returns (new_or_changed_fetched, total_live)."""
    listings = state.setdefault("listings", {})
    note = state.setdefault("agents", {}).setdefault(agent["key"], {})
    name, now = agent["name"], _now_iso()
    fetcher.log(f"--- {name} ---")
    # homes stored before we recorded this: start their clock now
    for rec in listings.values():
        if rec.get("agent") == agent["key"]:
            rec.setdefault("seen_at", now)

    if _days_since(note.get("blocked_at")) < BLOCK_REST_DAYS:
        note["outcome"] = "blocked"
        fetcher.log(f"{name}: refused us on {note['blocked_at'][:10]}; resting {BLOCK_REST_DAYS} days")
        return (0, 0)

    candidates = gather_candidate_urls(fetcher, agent)
    if not candidates:
        blocked = bool(fetcher._dead_domains)
        note["outcome"] = "blocked" if blocked else "nothing found"
        if blocked:
            note["blocked_at"] = now
        fetcher.log(f"{name}: no candidate URLs found")
        return (0, 0)
    note.update(outcome="ok", last_ok=now)
    note.pop("blocked_at", None)

    live = {e["loc"]: e for e in candidates}
    for url, rec in listings.items():
        if rec.get("agent") == agent["key"]:
            rec["active"] = url in live
            if rec["active"]:
                rec["seen_at"] = now

    # What to read, most useful first. The patch always comes before anywhere else, and the
    # longest-unread home comes first, so a site that touches every date nightly (Trueman)
    # still gets all its homes read in turn.
    prefer = agent.get("prefer")
    def near(e):
        rec = listings.get(e["loc"])
        if rec and rec.get("postcode"):
            return in_patch(e["loc"], rec)
        return bool(re.search(prefer, e["loc"], re.I)) if prefer else True
    def ref(e):
        """(year, number) from the agent's reference, where their references carry the year."""
        m = re.search(agent["ref"], e["loc"], re.I) if agent.get("ref") else None
        return (int(m.group(1)), int(m.group(2))) if m else None
    this_year = int(now[2:4])
    def old(e):       # listed over two years ago: almost certainly sold, so read it last
        return bool(ref(e)) and ref(e)[0] < this_year - 2
    ranked, extra = [], 0
    for e in candidates:
        rec = listings.get(e["loc"])
        close = near(e)
        gone = (rec or {}).get("status") in _DONE
        if rec is None:
            rank = 0 if close and not old(e) else 5
        elif e["loc"] in listed and (rec.get("v", 1) < PARSER_V or rec.get("fv", 0) < FACTS_V
                                     or _days_since(rec.get("read_at")) >= RECHECK_DAYS
                                     or ((poor_image(rec.get("image")) or rec.get("images") is None) and _days_since(rec.get("read_at")) >= 0.9)):
            rank = -1                         # on Scout's list: get these right before anything else
        elif rec.get("v", 1) < PARSER_V:
            rank = 7 if gone else 1 if close else 6
        elif close and not gone and rec.get("fv", 0) < FACTS_V and could_list(rec) and extra < FACTS_REREADS:
            rank, extra = 1, extra + 1
        elif e.get("lastmod") and e["lastmod"] != rec.get("lastmod"):
            rank = 2 if close and not gone else 7
        elif close and not gone and _days_since(rec.get("read_at")) >= RECHECK_DAYS:
            rank = 3
        else:
            continue
        ranked.append((rank, (rec or {}).get("read_at") or "", [-n for n in ref(e) or ()], e))   # newest first
    ranked.sort(key=lambda x: x[:3])
    today = now[:10]
    if note.get("day") != today:
        note.update(day=today, day_tried=0)
    budget = max(0, MAX_DETAIL_FETCHES_PER_AGENT - note["day_tried"])

    outside = [e for r, _, _, e in ranked if r >= 5][:MAX_OUTSIDE_PATCH]
    # New homes first, then the ones on Scout's list, then the rest; neither can crowd the other out.
    shown = [e for r, _, _, e in ranked if r == -1]
    new = [e for r, _, _, e in ranked if r == 0]
    first = max(0, budget - min(LISTED_SHARE, len(shown)) - min(OUTSIDE_SHARE, len(outside)))
    patch_q = new[:first] + shown + new[first:] + [e for r, _, _, e in ranked if 0 < r < 5]
    note["queue"] = len(patch_q)
    room = max(0, budget - min(OUTSIDE_SHARE, len(outside)))
    queue = patch_q[:room] + outside + patch_q[room:]
    fetched = tried = 0
    for e in queue:
        if fetcher.is_dead(e["loc"]):
            break
        if tried >= budget:
            fetcher.log(f"{name}: read its {MAX_DETAIL_FETCHES_PER_AGENT} pages for today; the rest wait")
            break
        tried += 1
        resp = fetcher.get(e["loc"])
        if resp is None:
            continue
        rec = extract_listing(resp.text, e["loc"])
        rec.update(agent=agent["key"], agent_name=name, lastmod=e.get("lastmod"),
                   active=True, seen_at=now, read_at=now)
        prev = listings.get(e["loc"])
        # price-reduction signal
        if prev:
            if prev.get("price") and rec.get("price") and rec["price"] < prev["price"]:
                rec["price_reduced"] = True
                rec["previous_price"] = prev["price"]
            rec["first_seen"] = prev.get("first_seen")
        rec["first_seen"] = rec.get("first_seen") or now
        listings[e["loc"]] = rec
        fetched += 1
    note.update(tried=tried, read=fetched, day_tried=note["day_tried"] + tried)
    if fetcher._dead_domains:
        note.update(outcome="blocked", blocked_at=now)

    total_live = sum(1 for u in live if listings.get(u))
    note["patch_unread"] = sum(1 for e in candidates if near(e) and not old(e) and e["loc"] not in listings)
    fetcher.log(f"{name}: fetched {fetched} new/changed; {total_live} live listings tracked")
    return (fetched, total_live)


def unplaceable(state: dict) -> set[str]:
    """Homes read by the old reader that can't be shown yet:
    * their agent now refuses us, so nobody can check them; or
    * their postcode is shared by many of the agent's homes. That is the agent's own office,
      so a house in Horsham would appear in the middle of Farnham.
    Each comes back by itself once it has been read again."""
    old = {u: r for u, r in state.get("listings", {}).items() if r.get("v", 1) < PARSER_V}
    per: dict = {}
    for u, r in old.items():
        pc = str(r.get("postcode") or "")
        if " " in pc:
            per.setdefault((r.get("agent"), pc), set()).add(u)
    out = set()
    for u, r in old.items():
        note = state.get("agents", {}).get(r.get("agent"), {})
        if note.get("outcome") == "blocked" or len(per.get((r.get("agent"), r.get("postcode")), ())) >= OFFICE_HOMES:
            out.add(u)
    return out


def is_current(rec: dict) -> bool:
    """On the agent's site when last seen, and seen recently enough to believe."""
    return bool(rec.get("active")) and _days_since(rec.get("seen_at") or _now_iso()) < KEEP_UNSEEN_DAYS


HEALTH_FILE = os.environ.get("AGENTS_HEALTH_FILE", "docs/agent_health.json")
_DONE = ("Withdrawn", "Sold", "Let Agreed", "To Let")


def agent_health(state: dict, agents: list[dict]) -> dict:
    """Scout marking its own homework. For each agent: could we get in, how many patch homes
    did it find against what we'd expect, and how complete is each one?"""
    rows, hidden = [], unplaceable(state)
    for a in agents:
        note = state.setdefault("agents", {}).setdefault(a["key"], {})
        homes = [r for u, r in state.get("listings", {}).items()
                 if r.get("agent") == a["key"] and u not in hidden and is_current(r) and in_patch(u, r)
                 and _looks_like_detail(u, a.get("detail_patterns", []))]
        sale = [r for r in homes if r.get("status") not in _DONE]
        read = [r for r in sale if r.get("v", 1) >= PARSER_V]
        def pct(ok):
            return round(100 * sum(1 for r in read if ok(r)) / len(read)) if read else None
        full = {
            "price": pct(lambda r: r.get("price") or r.get("price_qualifier") == "POA"),
            "beds": pct(lambda r: r.get("beds") or r.get("type") == "Land/Plot"),
            "type": pct(lambda r: str(r.get("type") or "").lower() not in
                        ("", "residence", "house", "accommodation", "singlefamilyresidence")),
            "status": pct(lambda r: r.get("status")),
            "location": pct(lambda r: r.get("lat") or " " in str(r.get("postcode") or "")),
        }
        found, unread = len(homes), note.get("patch_unread") or 0
        past = [h["found"] for h in note.get("history", [])[-7:]]
        usual = sorted(past)[len(past) // 2] if len(past) >= 3 else None
        problems = []
        outcome = note.get("outcome", "not run")
        if outcome == "blocked":
            problems.append("The site refused Scout")
        elif outcome != "ok":
            problems.append("No homes found on the site")
        else:
            if usual and found < usual * 0.5:
                problems.append(f"Found {found}, usually {usual}")
            if a.get("expect") and found + unread < a["expect"] * 0.5:
                problems.append(f"Found {found + unread}, expected about {a['expect']}")
            if unread:
                problems.append(f"{unread} still to read")
            stale = sum(1 for r in sale if r.get("v", 1) < PARSER_V)
            if stale:
                problems.append(f"{stale} to re-read")
            for field, label in (("price", "price"), ("beds", "bedrooms"), ("type", "type"), ("location", "exact location")):
                if full[field] is not None and full[field] < 80:
                    problems.append(f"{label} on only {full[field]}%")
        verdict = ("blocked" if outcome == "blocked" else "broken" if outcome != "ok" else
                   "catching up" if problems and all("read" in p for p in problems) else
                   "patchy" if problems else "good")
        rows.append({"key": a["key"], "name": a["name"], "verdict": verdict, "problems": problems,
                     "found": found, "for_sale": len(sale), "expect": a.get("expect"), "unread": unread,
                     "complete": full, "last_ok": note.get("last_ok")})
        today = _now_iso()[:10]
        hist = [h for h in note.get("history", []) if h["date"] != today]
        if outcome == "ok":
            hist.append({"date": today, "found": found})
        note["history"] = hist[-30:]
    order = {"broken": 0, "patchy": 1, "blocked": 2, "catching up": 3, "good": 4}
    rows.sort(key=lambda r: (order[r["verdict"]], -r["found"]))
    return {"generated_at": _now_iso(), "agents": rows}


def print_health(h: dict):
    print("\nAGENT HEALTH (GU9 and GU10 homes)")
    print(f"{'agent':34}{'verdict':13}{'found':>6}{'sale':>5}{'expect':>7}  price beds type status where  problems")
    for r in h["agents"]:
        c = r["complete"]
        cells = " ".join(f"{'-' if c[k] is None else str(c[k]) + '%':>5}" for k in ("price", "beds", "type", "status", "location"))
        print(f"{r['name'][:33]:34}{r['verdict']:13}{r['found']:>6}{r['for_sale']:>5}{str(r['expect'] or '-'):>7}  {cells}  {'; '.join(r['problems'])}")


def print_samples(state: dict, per_agent: int = 3):
    """What Scout believes about a few homes per agent, to compare by eye with the live page."""
    print("\nSAMPLES")
    by: dict[str, list] = {}
    for u, r in state.get("listings", {}).items():
        if r.get("v") == PARSER_V and r.get("active"):
            by.setdefault(r.get("agent_name") or "?", []).append((not in_patch(u, r), u, r))
    for name, rows in sorted(by.items()):
        for _, u, r in sorted(rows, key=lambda x: (x[0], x[1]))[:per_agent]:
            print(f"[{name}] {u}\n    {r.get('address')} | {r.get('postcode')} | {r.get('price')} | "
                  f"{r.get('beds')} bed {r.get('type')} | {r.get('status')} | {'pin' if r.get('lat') else 'no pin'}")


def _now_iso() -> str:
    # Local-import safe timestamp (avoids issues in restricted runners).
    import datetime
    return datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

# If run.py uses different field names, remap here.
NORMALISED_KEYS = ("address", "postcode", "price", "type", "link")


def _to_output(rec: dict) -> dict:
    # Clean at EMIT time, not just at extraction: listings fetched before this logic
    # existed are served from state unchanged, so re-clean here every run. Stripping the
    # "| Agent Name" tail reveals the address's own outward code, which lets us reject a
    # previously-stored agent-office postcode (e.g. GU7 1HR) without re-fetching the page.
    addr = _strip_agent_suffix(html.unescape(rec.get("address") or ""))
    pc = _resolve_postcode(addr, rec.get("postcode") or "", "")
    out = {
        "address": addr or None,
        "postcode": pc or None,
        "price": rec.get("price"),
        "price_qualifier": rec.get("price_qualifier"),  # "POA" when deliberately unpriced
        "type": rec.get("type"),
        "link": rec.get("link"),
        "image": rec.get("image"),                      # main listing photo (og:image / JSON-LD)
        "images": rec.get("images") or [],              # up to ten of the home's own photos
        "desc": rec.get("desc"),                        # short snippet for planning-signal detection
        # extras (safe to ignore downstream)
        "source": rec.get("agent_name"),
        "beds": rec.get("beds"),
        # a status read by the old whole-page match can't be trusted, so don't pass it on
        "status": rec.get("status") if rec.get("v", 1) >= 2 else None,
        "lat": rec.get("lat"), "lng": rec.get("lng"),   # the agent's own map pin, when they publish one
        "floor_m2": rec.get("floor_m2"),                # stated by the agent
        "facts": rec.get("facts"),                      # plot, tenure, warnings: see listing_facts.py
        "read_ok": rec.get("v", 1) >= PARSER_V,       # read by the current reader
        "price_reduced": rec.get("price_reduced", False),
        "previous_price": rec.get("previous_price"),
        "first_seen": rec.get("first_seen"),
        "lastmod": rec.get("lastmod"),
    }
    return out


def fetch_agent_listings(agents: list[dict] | None = None,
                         state_file: str = STATE_FILE,
                         write_output: bool = True) -> list[dict]:
    """Main entry point. Returns active listings in PropertyScout shape."""
    agents = agents if agents is not None else [a for a in AGENTS if a.get("enabled")]
    state = load_state(state_file)
    state.setdefault("listings", {})
    state.setdefault("agents", {})

    # Agents run side by side; each has its own Fetcher, so every SITE still sees one request
    # at a time at its own crawl delay.
    from concurrent.futures import ThreadPoolExecutor

    listed = listed_now()

    def work(agent):
        mine = {"listings": {u: r for u, r in state["listings"].items() if r.get("agent") == agent["key"]},
                "agents": {agent["key"]: dict(state["agents"].get(agent["key"], {}))}}
        fetcher = Fetcher()
        try:
            run_agent(fetcher, agent, mine, listed)
        except Exception as e:  # never let one agent kill the run
            fetcher.log(f"{agent.get('name','?')}: unexpected error {e!r}")
            mine["agents"][agent["key"]]["outcome"] = "error"
        return mine

    with ThreadPoolExecutor(max_workers=int(os.environ.get("AGENTS_PARALLEL", "6"))) as pool:
        for mine in pool.map(work, agents):
            state["listings"].update(mine["listings"])
            state["agents"].update(mine["agents"])
            save_state(state, state_file)  # persist after each agent (crash-safe)
    fetcher = Fetcher()

    health = agent_health(state, agents)
    save_state(state, state_file)
    print_health(health)
    if write_output:
        try:
            with open(HEALTH_FILE, "w", encoding="utf-8") as f:
                json.dump(health, f, ensure_ascii=False, indent=1)
        except OSError as e:
            fetcher.log(f"could not write {HEALTH_FILE}: {e}")

    # Emit only ACTIVE listings that have at least a link + (price or address).
    enabled = {a["key"]: a.get("detail_patterns", []) for a in agents}
    results = []
    hidden = unplaceable(state)
    fetcher.log(f"{len(hidden)} old record(s) held back until they are read again")
    for url, rec in state.get("listings", {}).items():
        if url in hidden or not is_current(rec) or rec.get("agent") not in enabled:
            continue
        if not _looks_like_detail(url, enabled[rec["agent"]]):
            continue                      # an index or menu page stored as a home by mistake
        if not (rec.get("price") or rec.get("address")):
            continue
        results.append(_to_output(rec))

    # Stable order: reduced first, then newest.
    results.sort(key=lambda r: (not r.get("price_reduced"), r.get("first_seen") or ""),
                 reverse=False)

    if write_output:
        try:
            with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
                json.dump(results, f, ensure_ascii=False, indent=1)
            fetcher.log(f"wrote {len(results)} listings -> {OUTPUT_FILE}")
        except Exception as e:
            fetcher.log(f"could not write {OUTPUT_FILE}: {e}")

    if os.environ.get("AGENTS_SAMPLES"):
        print_samples(state, int(os.environ["AGENTS_SAMPLES"]))
    return results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description="PropertyScout local-agent fetcher")
    ap.add_argument("--selftest", action="store_true",
                    help="Fetch ONE permissive agent, 1 page, to smoke-test extraction")
    ap.add_argument("--list", action="store_true", help="List the agent registry and exit")
    ap.add_argument("--agent", help="Run a single agent by key")
    args = ap.parse_args(argv)

    if args.list:
        for a in AGENTS:
            flag = "on " if a.get("enabled") else "off"
            print(f"[{flag}] {a['key']:24s} {a['name']}")
        return 0

    if args.selftest:
        global MAX_DETAIL_FETCHES_PER_AGENT
        MAX_DETAIL_FETCHES_PER_AGENT = 1
        agent = next(a for a in AGENTS if a["key"] == "andrew_lodge")
        res = fetch_agent_listings(agents=[agent], state_file="selftest_state.json",
                                   write_output=False)
        print(json.dumps(res[:3], ensure_ascii=False, indent=2))
        print(f"\n{len(res)} listing(s) tracked; showing up to 3.")
        return 0

    if args.agent:
        agent = next((a for a in AGENTS if a["key"] == args.agent), None)
        if not agent:
            print(f"no such agent: {args.agent}", file=sys.stderr)
            return 2
        res = fetch_agent_listings(agents=[agent])
        print(f"{len(res)} listings")
        return 0

    res = fetch_agent_listings()
    print(f"{len(res)} listings")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
