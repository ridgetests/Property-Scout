# PropertyScout — Operational learnings & gotchas

*Hard-won notes from the Aug 2026 audit + build sessions. Read this before touching
the data pipelines, the GitHub Actions workflows, the git/PR flow, or anything that
fetches from an external service. Every item here cost real debugging time.*

---

## GitHub Actions & workflows

- **An unset secret arrives as an empty string, not "absent".** In a workflow,
  `env: FOO: ${{ secrets.FOO }}` sets `FOO=""` when the secret doesn't exist. So in
  Python, `os.environ.get("FOO", default)` returns `""`, **not** the default. Use
  `os.environ.get("FOO") or default`. *(This silently made the EPC build query zero
  councils and return 0 rows — the single most confusing bug of the session.)*
- **`continue-on-error: true` shows a green tick even when the step failed.** A broken
  sub-step can look successful. If a step can "succeed with nothing", make it print
  loud diagnostics and `exit 1` on empty output, so failures are visible.
- **"Works in my browser / robots.txt allows it" ≠ "works from GitHub's servers".**
  Government and anti-bot sites block or redirect **data-centre IPs**. Symptoms seen:
  HM Land Registry live API returns 403; the EPC bulk API returned an HTTP 200 GOV.UK
  **HTML sign-in page** instead of JSON. Always verify a source is reachable *from
  Actions*, not just from a phone, before building on it. **Prefer download-once,
  query-a-local-file** (INSPIRE, OS, Price Paid, UPRN, EPC bulk — none of these ever
  failed).
- **Diagnostics-first when a call "returns nothing".** Print HTTP status, Content-Type,
  and the first ~200 chars of the body. That one line ("body starts: `<!DOCTYPE html>…
  govuk-template`") is what finally revealed the EPC service had moved.

## External data sources (current state Aug 2026)

- **The EPC bulk service moved.** `epc.opendatacommunities.org` (Basic-auth email+key,
  bulk CSV/JSON) appears retired/redirected. The current service is
  **`get-energy-performance-data.communities.gov.uk`**:
  - *Per-property API* (Bearer token = `EPC_API_KEY`) — what `run.py`'s live lookups use.
    Its `/api/domestic/search` does **not** return floor area (you must fetch each
    certificate), so it **cannot** do bulk efficiently.
  - *Bulk download* — sits behind **GOV.UK One Login** (interactive), so it can't be
    fetched automatically. **`epc_region.json.gz` must be built by a manual download +
    upload** (see `epc_upload/README.md` + the "Build house-size file from upload"
    workflow).
- **The two EPC keys are different services.** `EPC_API_KEY` (Bearer, per-property,
  proven nightly) is **not** interchangeable with an opendatacommunities bulk key.
  Don't assume one works for the other.
- **HM Land Registry Price Paid live API 403s cloud IPs** — never call it from Actions;
  use the local `price_paid_region.json.gz`. (The old live fallbacks were removed.)
- **Rate-limit discipline is load-bearing.** Circuit-breaker (`_DEAD`/`_kill`) parks a
  source on its first 429/403; Gazette obeys a 10s crawl delay + `Accept: text/html` on
  notice pages; constraints/planning results are cached per point. Extend the breaker to
  any new source. A throttle heals; a ban is fatal.

## Git & pull-request flow

- **The nightly bot commits binary `data/scout.db` (+ `docs/properties.json`) to `main`
  every run.** A binary DB can't auto-merge, so any long-lived branch eventually hits a
  **merge conflict on `data/scout.db`**. Pre-empt: keep branches short-lived and merge
  `main` in (or rebase) before opening a PR. To resolve: take `main`'s newest `scout.db`
  (`git checkout --theirs`), then **re-run the PII scrub + `VACUUM`**, and scrub
  `properties.json` too, before committing.
- **Commits pushed to a branch *after* its PR is merged are NOT in `main`** — they need a
  **new** PR. (This caused a "PR #5 has no merge button" confusion: #5 was already
  merged; the later commit needed #6.) Don't push follow-ups onto a just-merged branch;
  open a fresh PR.
- **After a PR merges, restart the branch from latest `main`** for follow-up work
  (`git fetch origin main && git checkout -B <branch> origin/main`). `--force-with-lease`
  is fine when the branch only carried already-merged history.

## Data files & the engine

- **Optional local bulk files must degrade gracefully.** `uprn_coords.json.gz` and
  `epc_region.json.gz` are both no-ops when absent (centroid geocoding / type-matched
  comps). This let features ship dormant and switch on by upload. Keep this pattern.
- **A bulk file should carry the UPRN.** A UPRN-less EPC file will *silently disable
  precise geocoding* for any subject it resolves, unless guarded. `subject_epc` now only
  short-circuits the live lookup when the bulk entry **also** has a UPRN — so floor-area
  and precise-location come together, never one at the cost of the other.
- **PAON matching is exact.** Comps/subjects are keyed `"<canonical-postcode>|<PAON>"`
  upper-cased, where PAON is the Price-Paid house number or name. Truncated names in a
  bulk file (e.g. a 14-char cutoff) mean *named* houses won't match; *numbered* houses —
  the majority — match cleanly. When building an EPC file, keep the **full** PAON.
- **No data beats bad data.** Drop/flag rather than display wrong numbers: implausible
  plots rejected (`MAX_PLAUSIBLE_*`), EPC never matched to a neighbour, unverified plots
  flagged `approx-location` (suppressed once a UPRN-precise coordinate is used).

## Privacy / GDPR

- **The repo is public (free GitHub Pages), so EVERYTHING committed is public** — both
  `docs/properties.json` *and* `data/scout.db` and the root data files. The passcode gate
  is **cosmetic**. Person-level data (deceased names, executor/solicitor contacts, notice
  text, precise identifiers) must be stripped from anything committed — that's what
  `_public_safe()` does, applied at both the JSON publish and the DB write. Open
  government data (EPC floor areas, Price Paid) is acceptable to commit (already public).
  The real fix for genuine privacy is **private hosting**.

## Deploy reality (phone-only, non-coder)

- The user deploys via the **GitHub web UI on a phone** and can't run scripts locally.
  So converters need a workflow **button** (manual `workflow_dispatch`) or a manual
  download→upload flow — not "run this locally".
- **GitHub web upload caps at ~25 MB per file.** Matters for manual data uploads (split
  if larger).
- Give steps as literal taps; expect the government/site UI to differ from any written
  steps, and ask for a screenshot rather than guessing.

---

*Add to this file whenever something bites. It's cheaper to read than to rediscover.*

## Which plot sizes to believe (Dec 2026)
- Checked against acreages the agents state: the plot under a map pin that sits within 2 m of a real address was right for 11 of 12 homes; under any other pin, 6 of 13. A pin "inside a building" was not good enough.
- A postcode's centre point also sits on an address, so a pin near it proves nothing.
- Andrew Lodge: 99% of pins are on an address. Purplebricks: mostly postcode centres.
- An energy certificate matched on the street alone is usually a neighbour's. It must never move a home or lend it a floor size.
- When Scout reads a page wrongly, add it to tests/facts_key.json first, then fix listing_facts.py.

## Weydon, doer-uppers and the off-market list (Dec 2026)

- **Weydon School has no fixed catchment.** Places go by priority, then straight-line distance. The
  furthest Year 7 offer was 4.52 km (2024), 4.37 km (2025), 4.35 km (2026). `WEYDON_REACH_KM` in
  `run.py` and `REACH_KM` in `make_sleepers.py` must be updated together each spring.
- **The score has five parts totalling 105:** plot 34, doer-upper 16, price 22, Weydon 18, edge 15.
  The app's sliders must start at the same numbers (`tests/test_priorities.py`).
- **Plot sift, measured against 74 homes agents really sold on plots of 600 m2 or more:** the first
  rules found 45%; allowing up to 30% built on, footprints up to 400 m2 and plots the map shows no
  building on found 86%. Re-run `audit/sleepcheck.py` style checks before tightening them.
- **Exact addresses need certificates that carry UPRNs.** `epc_region.json.gz` was built before
  `make_epc.py` kept them. Either re-upload the bulk download (instant), or let `sweep_epc.py` fill
  them in at 40 postcodes a night. The sweep was written against the search fields `run.py` already
  reads nightly, but had not been run live when merged: read its first log lines.
- **Don't widen the price comparison to the whole district.** Back-tested on 522 detached sales in
  GU9/GU10 from 2024: same street is typically 12% out, same sector 16%, but falling back to the
  district when the sector's prices are too spread is 28% out. "No fair comparison yet" is the
  honest answer there. Bungalows get no comparison either: sales records don't mark them.
- **Weydon's 4.35 km is the partner-primary reach, not a catchment.** In 2026 all 352 offers went
  to looked-after children, staff, siblings (113) and named partner primaries (215); "any other
  applicant" got none. The filter is right for a child at a partner primary and wrong for anyone else.
- **GitHub Models was retired on 30 July 2026**, so there is no free hosted image model in Actions.
  `read_photos.py` runs open CLIP on the runner instead. It is a trial: judge it by the
  "ranked_right" figure it prints (0.5 is a coin toss) before letting it near the score.
- **Photo reading works, free (Dec 2026).** Judge indoor photos only, averaging many descriptions
  rather than one per room. `read_photos.py` has the figures. Test any change against homes judged by
  eye from several agents: labels from agents' wording track who took the photos.
- **Bourne, Curchods and Mackenzie Smith photos sit on assets.reapit.net, whose robots file returned a
  server error all day.** That is treated as "leave alone"; the reader asks again each night.

## 27 Dec 2026: neighbours hidden, Sleepers tidied
- **Same street and postcode isn't the same home.** `_combine` merged on those alone and hid 9 real homes (4 in Weydon's reach). What looked like Oast House Crescent "relisted" at £575,000 was two neighbours: pins 14 m apart, different plots and wording. `same_house` now decides.
- A true relisting needs the same agent, street, postcode, beds and a pin within 3 m (`relisted`).
- Sleepers leaves out plots with an agent's pin on them (sold, under offer, for sale) and those estimated 20%+ over budget. On 65 plots agents really priced: 1 of 18 in-budget homes wrongly dropped, 20 of 30 over £1m caught. Small sample.
- Certificates by address live in `private/` (Actions cache), never in the repo. Losing the cache only means re-reading.

## 27 Dec 2026: third look at the app's design
- Photos were the biggest waste: 62 of 75 homes had 10 photos and the app showed one, at 92 px. Now they lead the card and open as a gallery.
- Map numbers may never overlap (`declutter` in shared.js): the best score keeps its number, the rest become dots until you zoom in. Tapping a crowd of dots zooms in.
- The phone's back button closes the top layer (`LAYERS`, `syncBack`). Any new sheet or panel must be added to `LAYERS` and call `syncBack()`.
- Red means "look here" and nothing else. No green or amber scores.

## 27 Dec 2026: fonts
- Steve chose blend A: wide, heavy Archivo (`--wide`) for prices, scores, headings and key facts; Inter Tight (`--text`) for everything you read. He liked Nike's site; its own fonts are paid.
- Both are free and served from `docs/fonts`. Archivo is cut to one width and weight, 15 KB instead of 103 KB.
- Test copies of the site must include `docs/fonts`, or the checks quietly measure the fallback font.

## 27 Dec 2026: outside links and swiping
- Never use `window.open` for outside pages: in a home-screen app it can leave a blank window behind. Use real `<a target="_blank">` links.
- Phones may shut Scout down while Google is open. `ps_left` notes what was open and `comeBack` reopens it once.
- Before chasing a phone bug, check which version is live (`sw.js` cache name). Merging doesn't publish; the morning run does.

## 27 Dec 2026: sharing between two people
- `docs/together.js` holds all of it; pages call `T.*` and provide `onSync` and `itemInfo`. Off until `docs/sync-config.js` is filled in. Setup is in SHARING.md.
- Changes go to an outbox first, so nothing is lost with no signal. The database copy wins on reading, then the outbox is laid over it.
- Each person's like and hide is its own entry, so two people tapping at once can't overwrite each other.
- The service worker must never cache the shared list.

## 28 Dec 2026: free public records
- `refresh_public.py` runs after the pipeline and asks each source only when its copy is old: prices 7 days, council 7, planning 14, flood 90. A failure keeps the last copy.
- **PlanIt's map pins are usually the middle of the postcode, not the house** (about 80% of 5,700 records). Never match them to a plot: go by address (`address_key`). A plot is only claimed once an energy certificate ties that address to a spot.
- PlanIt can't take `search` and `select` together, and wants about 25s between big requests. A full refresh takes about 10 minutes.
- Sales register late: a file fetched in May held only two thirds of 2025. Re-read the last three years every time.
- Scout's energy file stops house names at 14 letters, so sales and planning keys must too, or named houses stop matching.
- "Allowed but never built" can't be shown from records or aerial photos, so those leads earn no points and say to check.
- Not used: Waverley's own tree map (public-sector licence), Surrey's council site (turns automated readers away; Open Council Network publishes its decisions), Land Registry's company-owned data (licence bans using it to make offers).
- Planning records with addresses live in `private/` (Actions cache), like the certificates.

## 28 Dec 2026: checking the live list by hand
- Curchods leaves the street out ("Farnham, GU9 0RE"), so its homes looked new when Zoopla named the street. The street now comes from past sales in that postcode (`street_of`).
- Portal alerts give a street but no postcode. They're placed on their street (`street_spot`), not at the middle of GU9, which had hidden their distance to Weydon.
- An alert must not be matched to another agent's *sold* home at the same price: that hid a real new listing.
- A plot under 120 m2, or with 3 or more addresses on it, isn't the home's own (`not_its_plot`).
- Homes for over 55s are left out; a 2-bed in the same postcode is doubted and scored down. Test wording against "built over 60 years ago".
- Leasehold takes 15% off. Barn-conversion credit only counts in the countryside.
- GitHub's timer started 7 to 9 hours late. The daily alerts task now starts Scout; the timer is a backup and stands down if Scout has run (`due` job).
- Steve doesn't want north Farnham: Odiham Road, Folly Hill, the park, Hale, Heath End, Weybourne or Badshot Lea. Left out by map (`NORTH_SIDE`), in Homes and Sleepers, because agents just write "Farnham".

## 30 Dec 2026: reading agents' sites more gently
- Trueman & Grundy refused us (403, even robots.txt) on 28 Dec, the day after we read 61 pages in 12 minutes. Not proven to be the cause. On 30 Dec we read 78 from Bridges and 63 from Andrew Lodge.
- Now at most 10 home pages per agent per day, across all runs that day. New homes first; 3 kept for homes on Scout's list, 2 for homes outside the patch.
- Tried out over three pretend weeks (2 new homes a day at every agent): new homes read the same day, listed homes at least every 4 days, any other patch home within about 15.
- No VPNs or proxies to get round a refusal. Use the portal and agent alert emails, or ask the agent.
