"""Route candidates from the ADS-B route table (deploy/adsb-routes-nightly.sh)."""

from __future__ import annotations

import json
import math
import os
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

from route_sources.flightsfrom import RouteCandidate

DEFAULT_PATH = Path(__file__).resolve().parents[3] / "data" / "adsb" / "routes.json"


# standing-data's "Location" is often the airport's own town (Luqa, Ranón,
# Zandery) or a local spelling (Venezia, Firenze). Use the English city name a
# traveller searches for, matching Google's labels, so cities dedupe against
# Explore results. New York's EWR/LGA and Basel's EAP/MLH also merge this way.
CITY_NAMES = {
    "ACE": "Lanzarote", "BIQ": "Biarritz", "BSL": "Basel", "BVA": "Paris Beauvais",
    "CDT": "Castellón", "DSS": "Dakar", "DWC": "Dubai", "EAP": "Basel",
    "EAS": "San Sebastián", "EWR": "New York", "FAE": "Faroe Islands",
    "FLR": "Florence", "FRA": "Frankfurt", "FUE": "Fuerteventura", "GND": "Grenada",
    "GOA": "Genoa", "HHN": "Frankfurt Hahn", "HUY": "Humberside", "IOM": "Isle of Man",
    "KIR": "Kerry", "KRS": "Kristiansand", "LCA": "Larnaca", "LCG": "A Coruña",
    "LGA": "New York", "LPA": "Gran Canaria", "MAH": "Menorca", "MDE": "Medellín",
    "MLA": "Malta", "MLH": "Basel", "MLN": "Melilla", "MME": "Teesside",
    "NAP": "Naples", "NLU": "Mexico City", "NUE": "Nuremberg", "OVD": "Asturias", "PBM": "Paramaribo",
    "PMI": "Palma de Mallorca", "PTY": "Panama City", "PUF": "Pau", "RMU": "Murcia",
    "RUN": "Réunion", "SAL": "San Salvador", "SID": "Sal", "SNA": "Orange County",
    "SPC": "La Palma", "SVQ": "Seville", "TFN": "Tenerife", "TFS": "Tenerife",
    "TRF": "Oslo Torp", "TRN": "Turin", "UVF": "St Lucia", "VCE": "Venice",
    "XRY": "Jerez",
}


def table_path() -> Path:
    return Path(os.environ.get("ADSB_ROUTES_PATH") or DEFAULT_PATH)


@lru_cache(maxsize=2)
def _load(path: str, mtime: float) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def load_table() -> dict:
    path = table_path()
    if not path.exists():
        raise FileNotFoundError(f"ADS-B route table missing: {path}")
    return _load(str(path), path.stat().st_mtime)


# A route counts as recently started when its first sighting falls in the last
# RECENT_DAYS of the window. Seasonal routes (AMS-Naples in December) then get
# priced although they rank low on flight count. Requiring several days and a
# scheduled airline (IATA code) filters one-off diversions and business jets.
RECENT_DAYS = 14
RECENT_MIN_DAYS_SEEN = 2
RECENT_MAX = 8


def _is_recent(routes: list[dict], airlines: dict, cutoff: str) -> bool:
    if min(r["first_seen"] for r in routes) < cutoff:
        return False
    if max(r["days_seen"] for r in routes) < RECENT_MIN_DAYS_SEEN:
        return False
    if not any(r["confidence"] == "confirmed" for r in routes):
        return False
    return any(
        count >= 2 and airlines.get(code, {}).get("iata")
        for r in routes
        for code, count in r["airlines"].items()
    )


def estimated_block_minutes(a: dict, b: dict) -> int:
    """Great-circle distance at ~800 km/h plus ~40 min taxi/climb/approach."""
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dp, dl = p2 - p1, math.radians(b["lon"] - a["lon"])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    km = 2 * 6371 * math.asin(math.sqrt(h))
    return int(round((km / 800 * 60 + 40) / 5) * 5)


def get_routes(
    origin: str,
    limit: int = 80,
    origin_codes: list[str] | None = None,
    priced: int = 0,
) -> list[RouteCandidate]:
    """One candidate per destination city, busiest first.

    With priced > 0, up to RECENT_MAX recently started routes are moved into
    the first `priced` places, so the caller prices them too.

    A city served from several airports (London: LHR, LGW, LCY, ...) becomes
    one candidate whose destination_code lists those airports, busiest first.
    """
    table = load_table()
    airports, airlines = table["airports"], table.get("airlines", {})
    window_end = (table.get("window") or {}).get("end")
    recent_cutoff = (
        (date.fromisoformat(window_end) - timedelta(days=RECENT_DAYS - 1)).isoformat()
        if window_end
        else "9999-12-31"
    )
    wanted = {code.upper() for code in (origin_codes or [origin])}
    origin_icaos = {icao for icao, a in airports.items() if a.get("iata") in wanted or icao in wanted}

    per_airport: dict[str, dict] = {}
    for route in table["routes"]:
        if route["origin"] not in origin_icaos or not route.get("destination_iata"):
            continue
        if route["destination_iata"] in wanted:
            continue
        current = per_airport.get(route["destination_iata"])
        if current is None:
            per_airport[route["destination_iata"]] = dict(route, airlines=dict(route["airlines"]))
        else:
            current["flights"] += route["flights"]
            current["weekly_flights"] = round(current["weekly_flights"] + route["weekly_flights"], 1)
            current["first_seen"] = min(current["first_seen"], route["first_seen"])
            current["days_seen"] = max(current["days_seen"], route["days_seen"])
            if route["confidence"] == "confirmed":
                current["confidence"] = "confirmed"
            for code, count in route["airlines"].items():
                current["airlines"][code] = current["airlines"].get(code, 0) + count

    cities: dict[tuple[str, str], list[dict]] = {}
    for route in per_airport.values():
        dest = airports[route["destination"]]
        city = CITY_NAMES.get(route["destination_iata"]) or (dest.get("city") or dest["name"]).strip()
        key = (city, dest.get("country") or "")
        cities.setdefault(key, []).append(route)

    candidates = []
    for (city, country), routes in cities.items():
        routes.sort(key=lambda r: -r["flights"])
        top = routes[0]
        airline_counts: dict[str, int] = {}
        for route in routes:
            for code, count in route["airlines"].items():
                airline_counts[code] = airline_counts.get(code, 0) + count
        total = sum(airline_counts.values())
        # drop occasional business-jet and charter operators from the label
        names = [
            airlines.get(code, {}).get("name") or code
            for code, count in sorted(airline_counts.items(), key=lambda item: -item[1])
            if count >= 2 and count >= 0.05 * total
        ]
        origin_airport = airports[top["origin"]]
        candidates.append(
            (
                any(r["confidence"] == "confirmed" for r in routes),
                sum(r["flights"] for r in routes),
                RouteCandidate(
                    destination=city,
                    destination_code="/".join(r["destination_iata"] for r in routes[:4]),
                    country=country or None,
                    duration_minutes=estimated_block_minutes(origin_airport, airports[top["destination"]]),
                    airlines=names[:4],
                    weekly_flights=round(sum(r["weekly_flights"] for r in routes), 1),
                    recent=_is_recent(routes, airlines, recent_cutoff),
                ),
            )
        )
    candidates.sort(key=lambda item: (not item[0], -item[1]))
    ordered = [candidate for _confirmed, _flights, candidate in candidates]
    if priced > 0:
        recent = [c for c in ordered[priced:] if c.recent][: min(RECENT_MAX, priced // 2)]
        if recent:
            rest = [c for c in ordered if c not in recent]
            ordered = rest[: priced - len(recent)] + recent + rest[priced - len(recent):]
    return ordered[:limit]
