# TODO

Strategy and roadmap: [experiments/google-flights-anywhere/docs/strategy-open-route-engine.md](experiments/google-flights-anywhere/docs/strategy-open-route-engine.md)

## Open

- [x] ADS-B feasibility test (2026-11-26): viable for US/EU/Asia, weak in Africa; needs rolling window
- [x] Nightly route table job `deploy/adsb-routes-nightly.sh` (rolling 28 days) + `route_sources/adsb.py` replacing FlightsFrom as default fallback (2026-11-28)
- [ ] Google round-trip search mostly returns a leg-less variant since late Nov 2026; we now rely on two one-way searches (slower). Watch, or patch the decoder
- [ ] Explore "Oops" got more frequent (2 retries needed in most runs on 2026-11-28)
- [ ] Show ADS-B route list instantly in the UI (before prices), not only as fallback
- [ ] City / nearby-airport grouping for destinations (Bath -> Bristol)
- [ ] Parallel + cached price lookups; show route list instantly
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
