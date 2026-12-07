# TODO

Strategy and roadmap: [experiments/google-flights-anywhere/docs/strategy-open-route-engine.md](experiments/google-flights-anywhere/docs/strategy-open-route-engine.md)

## Open

- [x] ADS-B feasibility test (2026-11-26): viable for US/EU/Asia, weak in Africa; needs rolling window
- [x] Nightly route table job `deploy/adsb-routes-nightly.sh` (rolling 28 days) + `route_sources/adsb.py` replacing FlightsFrom as default fallback (2026-11-28)
- [x] Google leg-less response variant (~50 % of searches since late Nov 2026): retried at the fetch choke point + 3 h disk cache (2026-12-02)
- [x] Explore "Oops" sticks to the browser session: retry in a fresh context instead of reload (0/8 vs 6/10 recovered), 2026-12-07. Still frequent (Google-side), watch it
- [x] Route list shown instantly (~1 s), prices stream in; unpriced routes listed with Google Flights links (2026-12-02)
- [ ] City / nearby-airport grouping for destinations (Bath -> Bristol)
- [x] Parallel (4 workers) + cached price lookups: AMS weekend search 244 s -> 53-95 s (2026-12-02)
- [x] Explore no longer sleeps a fixed 18 s per attempt: polls until the list is stable (~6-14 s), reloads at once on "Oops" (2026-12-07)
- [x] Recently started routes (seasonal, e.g. AMS-Naples) get priced although they rank low on traffic; kept Explore for cheap low-frequency finds (2026-12-07)
- [x] English city names for route-table airports (`CITY_NAMES` in `route_sources/adsb.py`), 2026-12-02; extend when odd names show up
- [x] Filter-first round-trip search (fewer Google requests; 1 CPU parse-bound, more workers don't help), 2026-12-02
- [ ] Affiliate links instead of Google Flights booking links (pick program: Travelpayouts / Skyscanner / Kiwi)
- [ ] Hotel affiliate next to weekend results
- [ ] Price alerts
- [ ] Publish the route table openly (ODbL, attribution adsb.lol + standing-data)
- [ ] OpenPrices market-data layer: store every price observation (route, date, price, carrier, ts, source)
- [ ] Legal opinion (IT law, database right) before first paying data customer
- [ ] FlightsFrom fallback broken (r.jina.ai returns 403 / bot page). Superseded by the ADS-B route table.

## Waiting on Joris

- [ ] Cloudflare challenges headless POST /api/search-stream. If real browsers see "Unexpected token '<'": add WAF skip rule for `/api/*` or disable Bot Fight Mode (dashboard access needed)
- [ ] Choose and sign up for affiliate program(s) (account in Joris' name)
