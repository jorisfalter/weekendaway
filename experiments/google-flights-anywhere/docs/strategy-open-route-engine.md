# Strategy: open route engine + background price lookup

Status: direction agreed with Joris on 2026-11-26. Feasibility test done (see below).

## Problem

Today a search runs in two steps (`weekend_anywhere.py`):

1. **Discovery.** Playwright scrapes Google Travel Explore for destinations and
   indicative prices. This takes 20–40 s, sometimes fails ("Oops, something
   went wrong"), and misses carriers Google cannot price (Ethiopian, Airlink).
2. **Details.** `enrich_results_with_details` fetches real flights per
   destination from Google Flights, **sequentially**. Most of the 3–5 minutes
   per search are spent here.

A 3–5 minute search is not viable for a consumer product. All discovery and all
pricing depend on Google, which makes the app fragile (see the incident history
in the vps-mgmt change log, Oct–Nov 2026).

## Why the data is closed

A fare is computed at search time from fares and rules (filed with ATPCO),
seat availability (in the GDSs or airline NDC APIs, with look-to-book
penalties), and a pricing engine (ITA/Google, GDSs). Small developers are being
pushed out: Amadeus closed its self-service APIs on 17 July 2026. No open
"dataset of all prices" can exist, only snapshots that expire quickly.

**Routes are different.** Which flights operate can be observed from the sky
(ADS-B) and is public fact. This is the layer we can own and publish.

## Analogy: DataForSEO / OpenSEO

OpenSEO (MIT, self-hostable) is a thin UI on top of DataForSEO's paid data.
OpenSEO needs *a* data provider. DataForSEO does not need OpenSEO. Value, cost,
and legal risk all sit in the data layer. FFF is currently the "OpenSEO" of
flights, with scraped Google as its data layer. The goal is to own part of the
data layer ourselves: routes from ADS-B, plus a cache of observed prices.

## Target architecture

```
search "AMS, Fri 17:00 – Sun 22:00, direct, <=2.5h"
  ├─ instant (<100 ms): own route table (ADS-B derived)
  │    → every destination flown from AMS in the last N weeks,
  │      airline, weekly frequency, typical block time
  │    → shown immediately with "looking up price…"
  └─ background: price lookup (Google Flights now, airline sites later)
       → parallel, cached per route+date, streamed into the UI
       → each observed price stored (future open observations dataset)
```

Existing hook: `load_route_source_candidates` already injects non-Google route
candidates (FlightsFrom, currently broken) that step 2 then prices. The ADS-B
route table replaces FlightsFrom there first.

## Data sources

| Source | What | License | Notes |
| --- | --- | --- | --- |
| [vradarserver/standing-data](https://github.com/vradarserver/standing-data) | callsign → airport sequence (~630k callsigns), airlines, airports | CC0 | Community maintained. Contains stale entries, so it needs an activity check. |
| [adsb.lol globe_history](https://github.com/adsblol/globe_history_2026) | Daily dump of all aircraft traces (~3.6 GB/day) | ODbL (confirmed in release README). A published derived route table must also be ODbL with attribution. | Tells which callsigns actually flew, and lets us verify origin/destination from takeoff and landing. |
| OurAirports | Airports, coordinates | Public domain | |

Route derivation plan: callsigns seen in ADS-B over a rolling window ∩
standing-data routes = active routes. Validate a sample against takeoff and
landing positions in the traces. Store only the derived route table (small).
Do not keep raw dumps, and never on `/mnt/primary-data` if they need to persist.

Known limits:

- ADS-B coverage is weak in Africa and in China.
- Past flights are not a schedule. Seasonal, new, and cancelled routes lag, so
  keep a "last seen" date.
- Direct flights only. Connections require our own graph search with minimum
  connection times.

## Market and positioning

Focus on large markets (US, EU, Asia excluding China), where ADS-B coverage is
near complete. The catch is that Google is strongest there, so we do not
compete on coverage or the "cheapest A→B" search. We compete on
**constraint-first search**: "weekends away from your city, on your schedule".

| | Google Explore | Skyscanner "Everywhere" | FFF (target) |
| --- | --- | --- | --- |
| Departure and return time windows | no | no | yes |
| Direct only + max flight time | partial | partial | yes |
| Real flights with times, not just "from €X" | no | partial | yes |
| Routes Google doesn't show | no | partial | yes (ADS-B) |
| Speed | fast | fast | must reach seconds |

Retention product: alerts ("tell me when a weekend under €100 from AMS fits
my windows"). These run naturally on the background price lookups.

Start with one or two cities where we know the audience (Amsterdam first),
with London and New York as comparison.

## Revenue

| Model | Yield | Notes |
| --- | --- | --- |
| Flight affiliate (Skyscanner, Kiwi, Travelpayouts) | low (a few € or ~1–2 % per booking) | Booking links currently go to Google Flights and earn nothing. Quick win. |
| Hotel and activity affiliate (Booking, Expedia, GetYourGuide) | clearly higher per booking | Fits "weekend away" = flight + nights |
| Alerts subscription (the Going / Jack's Flight Club model) | predictable | Only once the alerts are genuinely good |
| B2B: route table / observations API | potentially largest | ADS-B routes are clean. Resold scraped prices are the riskiest part. |
| Display ads | negligible | no |

Risk: once we earn money on scraped Google data, Google's terms matter more.
The more prices come from own sources and affiliate APIs, the sturdier the
business.

## Data product: "OpenPrices" (decided 2026-11-28)

Long-term goal: a data layer we can sell, not only a consumer site. There are
three routes. We pick the combination of 1 and 2 and avoid 3. This is not legal
advice: get an IT-law opinion before selling anything.

1. **Licensed distributor** (the Duffel model): IATA accreditation, NDC or GDS
   contracts, ATPCO. It is solid, but contracts forbid reselling raw fares.
   You earn per booking. Use it only through partners.
2. **Market data** (the fare-intelligence model, e.g. Infare): historical,
   aggregated fare observations, such as price distribution per route ×
   departure date × days before departure. Buyers are airport route
   development teams, tourism boards, researchers, alt-data investors, and
   travel startups.
3. **Live scraped-price API** (the SerpApi model): the market exists, but it
   carries the highest risk.
   - EU sui generis database right: *CV-Online v Melons*, CJEU 2021.
   - Contractual scraping bans: *Ryanair v PR Aviation*, CJEU 2015.
   - Ryanair v Booking: CFAA jury verdict in 2024, overturned in January 2025
     on the damages threshold only.
   - Google v SerpApi: filed December 2025 over circumventing SearchGuard.
     The DMCA claims were dismissed in July 2026, and the case continues.

Product layers:

| Layer | Content | Access | Source |
| --- | --- | --- | --- |
| Open routes | Active route table from ADS-B (rolling 28 days) | free, ODbL | adsb.lol + standing-data |
| Market data API | Historical and aggregated fare observations | paid | airline websites (polite crawling), our own search traffic |
| Live bookable prices | Real-time offers | via partners | Duffel / affiliate APIs |

Guardrails for anything we sell:

- Never circumvent technical measures (CAPTCHA, Cloudflare challenges, logins).
  No residential proxy networks of unclear origin.
- Keep request volume per source low. Respect robots.txt. Do not accept or
  violate terms of service by creating accounts.
- Output is delayed and aggregated, never a 1:1 copy of a source database.
- Do not use Google as a source for the paid product. Small-scale Google use
  for the hobby site FFF stays as it is for now.
- Operate as an EU entity. Get a legal opinion on database rights before the
  first paying customer.

## Feasibility test (2026-11-26)

Input: one day of adsb.lol data (2026-11-24, 3.6 GB download, 71,616 aircraft)
plus standing-data. Builder: `route_sources/adsb_routes.py`. It took 4.5 min
on 4 cores with 340 MB RAM. The output route table is 6 MB of JSON
(28k origin→destination pairs worldwide).

Leg resolution: 128k legs. Of these, 40k were fully observed (takeoff and
landing near an airport), 31k half observed plus the route database, and 14k
known only from the route database. 27k were unresolved, and 16k were
duplicates (one flight split by an ocean coverage gap).

**Route database accuracy:** on fully observed legs, standing-data's claimed
route was right 85.4 % of the time (30,385 vs 5,192). Claimed-only routes
therefore need an observed confirmation or repeated sightings before we trust
them.

| Airport | Destinations | Fully observed | Half | Claimed only | Departures (1 day) |
| --- | --- | --- | --- | --- | --- |
| AMS | 187 | 105 | 79 | 3 | 602 (real ≈ 650) |
| LHR | 158 | 67 | 88 | 3 | 681 (real ≈ 650) |
| JFK | 158 | 70 | 84 | 4 | 643 |
| LAX | 152 | 84 | 63 | 5 | 874 |
| CDG | 174 | 75 | 94 | 5 | 576 |
| FRA | 170 | 82 | 86 | 2 | 517 |
| HND | 102 | 24 | 78 | 0 | 717 |
| HKG | 115 | 3 | 112 | 0 | 535 |
| SIN | 124 | 2 | 114 | 8 | 551 |
| BKK | 122 | 5 | 116 | 1 | 513 |
| AGP | 71 | 65 | 5 | 1 | 140 |
| JNB | 49 | 0 | 18 | 31 | 197 |
| CPT | 32 | 1 | 30 | 1 | 115 |
| ADD | 36 | 0 | 24 | 12 | 61 |
| NBO | 37 | 0 | 35 | 2 | 97 |
| LLW | 1 | 0 | 0 | 1 | 1 |

**Compared with Google Explore** (AMS, 4–7 Dec, direct):

- Explore returned 40 destinations. ADS-B found 180 destination cities on a
  single day, including Copenhagen, Stockholm, Oslo, Edinburgh, Doha and
  New York, none of which Explore showed.
- 30 of the 40 Explore cities were in the one-day ADS-B table (city-name
  matching is crude: Venezia vs Venice, and so on).
- The other 10 split two ways:
  - Lower-frequency routes that didn't fly on 24 Nov: Seville, Naples,
    Salzburg, Split, Dubrovnik, Santorini, Mykonos. All are present in the
    route database.
  - Cities without their own airport: Bath, Granada, Strasbourg.

Conclusions:

- US, EU and Japan: coverage is excellent and departure counts match reality.
  Viable.
- HKG, SIN and BKK hubs: mostly half observed (one end seen). Usable, with
  less certainty.
- Africa: JNB is mostly database claims, and LLW is essentially invisible.
  This confirms the strategy to focus on large markets.
- One day is too short. A **rolling 14–28 day window** is needed for weekly
  and seasonal routes.
- Destinations need a city/nearby-airport layer (Bath → Bristol), the way
  Explore groups them.

## Roadmap

1. ~~Feasibility test~~ (done 2026-11-26, see above).
2. ~~Route table builder~~ (live 2026-11-28: cron 06:40 UTC, `deploy/adsb-routes-nightly.sh`,
   data in `/opt/apps/flightsforflaneurs/data/adsb`). Original plan: nightly job: download yesterday, process it,
   delete the raw data, and merge into a rolling 28-day table with last-seen
   dates. Then replace FlightsFrom in `load_route_source_candidates`.
3. ~~Parallel + cached price lookups, route list streamed instantly~~ (live 2026-12-02:
   route list after ~1 s, first price after 10-20 s, full board 53-95 s instead of ~4 min).
4. Affiliate links (flights first, then hotels).
5. Alerts.
6. Publish the route table openly. Consider an observations dataset and API later.
