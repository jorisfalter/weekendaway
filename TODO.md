# TODO

Strategy and roadmap: [experiments/google-flights-anywhere/docs/strategy-open-route-engine.md](experiments/google-flights-anywhere/docs/strategy-open-route-engine.md)

## Open

- [x] ADS-B feasibility test (2026-11-26): viable for US/EU/Asia, weak in Africa; needs rolling window
- [ ] Nightly route table job (rolling 28 days, delete raw dumps) replacing FlightsFrom in `load_route_source_candidates`
- [ ] City / nearby-airport grouping for destinations (Bath -> Bristol)
- [ ] Parallel + cached price lookups; show route list instantly
- [ ] Affiliate links instead of Google Flights booking links (pick program: Travelpayouts / Skyscanner / Kiwi)
- [ ] Hotel affiliate next to weekend results
- [ ] Price alerts
- [ ] Publish the route table openly
- [ ] FlightsFrom fallback broken (r.jina.ai returns 403 / bot page). Superseded by the ADS-B route table.

## Waiting on Joris

- [ ] Cloudflare challenges headless POST /api/search-stream. If real browsers see "Unexpected token '<'": add WAF skip rule for `/api/*` or disable Bot Fight Mode (dashboard access needed)
- [ ] Choose and sign up for affiliate program(s) (account in Joris' name)
