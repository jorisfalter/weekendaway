"""Route candidates from the ADS-B route table (deploy/adsb-routes-nightly.sh)."""

from __future__ import annotations

import json
import math
import os
from functools import lru_cache
from pathlib import Path

from route_sources.flightsfrom import RouteCandidate

DEFAULT_PATH = Path(__file__).resolve().parents[3] / "data" / "adsb" / "routes.json"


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


def estimated_block_minutes(a: dict, b: dict) -> int:
    """Great-circle distance at ~800 km/h plus ~40 min taxi/climb/approach."""
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dp, dl = p2 - p1, math.radians(b["lon"] - a["lon"])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    km = 2 * 6371 * math.asin(math.sqrt(h))
    return int(round((km / 800 * 60 + 40) / 5) * 5)


def get_routes(origin: str, limit: int = 80) -> list[RouteCandidate]:
    table = load_table()
    airports, airlines = table["airports"], table.get("airlines", {})
    origin = origin.upper()
    origin_icaos = {icao for icao, a in airports.items() if a.get("iata") == origin or icao == origin}
    best: dict[str, dict] = {}
    for route in table["routes"]:
        if route["origin"] not in origin_icaos or not route.get("destination_iata"):
            continue
        current = best.get(route["destination_iata"])
        if not current or route["flights"] > current["flights"]:
            best[route["destination_iata"]] = route
    ranked = sorted(best.values(), key=lambda r: (r["confidence"] != "confirmed", -r["flights"]))
    candidates = []
    for route in ranked[:limit]:
        dest = airports[route["destination"]]
        names = [airlines.get(code, {}).get("name") or code for code in route["airlines"]]
        candidates.append(
            RouteCandidate(
                destination=dest.get("city") or dest["name"],
                destination_code=route["destination_iata"],
                country=dest.get("country"),
                duration_minutes=estimated_block_minutes(airports[route["origin"]], dest),
                airlines=names[:4],
            )
        )
    return candidates
