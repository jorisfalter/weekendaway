"""Derive an active-route table from adsb.lol globe_history traces.

Prototype for docs/strategy-open-route-engine.md. Two signals per flight leg:

* observed: takeoff and/or landing seen in the trace near a known airport
* claimed:  callsign -> airport sequence from vradarserver/standing-data (CC0)

Usage:
  python adsb_routes.py --traces DAY/traces --standing-data standing-data \
      --output routes.json [--workers 4]

Input data is ODbL (adsb.lol). A published derived table must stay ODbL.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import os
import re
from collections import Counter, defaultdict
from multiprocessing import Pool
from pathlib import Path

AIRLINE_CALLSIGN = re.compile(r"^([A-Z]{3})(\d[0-9A-Z]{0,3})$")
LEG_GAP_SECONDS = 30 * 60
ENDPOINT_MAX_ALT_FT = 4000
ENDPOINT_MAX_KM = 12.0

_airports: dict[tuple[int, int], list[tuple[str, str, float, float]]] = {}


def load_airports(standing_data: Path) -> dict[str, dict]:
    airports = {}
    for path in (standing_data / "airports" / "schema-01").rglob("*.csv"):
        with path.open(encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                if not row["ICAO"] or not row["Latitude"]:
                    continue
                airports[row["ICAO"]] = {
                    "icao": row["ICAO"],
                    "iata": row["IATA"] or None,
                    "name": row["Name"],
                    "city": row["Location"],
                    "country": row["CountryISO2"],
                    "lat": float(row["Latitude"]),
                    "lon": float(row["Longitude"]),
                }
    return airports


def load_claimed_routes(standing_data: Path) -> dict[str, list[str]]:
    routes = {}
    for path in (standing_data / "routes" / "schema-01").rglob("*.csv"):
        with path.open(encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                codes = [code for code in row["AirportCodes"].split("-") if code]
                if len(codes) >= 2:
                    routes[row["Callsign"]] = codes
    return routes


def build_grid(airports: dict[str, dict]) -> dict:
    grid = defaultdict(list)
    for airport in airports.values():
        if not airport["iata"]:
            continue  # only airports with scheduled service matter here
        key = (math.floor(airport["lat"]), math.floor(airport["lon"]))
        grid[key].append((airport["icao"], airport["iata"], airport["lat"], airport["lon"]))
    return dict(grid)


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def nearest_airport(lat: float, lon: float) -> str | None:
    best, best_km = None, ENDPOINT_MAX_KM
    base_lat, base_lon = math.floor(lat), math.floor(lon)
    for dlat in (-1, 0, 1):
        for dlon in (-1, 0, 1):
            for icao, _iata, alat, alon in _airports.get((base_lat + dlat, base_lon + dlon), ()):
                km = haversine_km(lat, lon, alat, alon)
                if km < best_km:
                    best, best_km = icao, km
    return best


def is_low(alt) -> bool:
    return alt == "ground" or (isinstance(alt, (int, float)) and alt <= ENDPOINT_MAX_ALT_FT)


def split_legs(trace: list) -> list[list]:
    legs, current, last_t = [], [], None
    for point in trace:
        t, flags = point[0], point[6] or 0
        new_leg = bool(flags & 2) or (last_t is not None and t - last_t > LEG_GAP_SECONDS)
        if new_leg and current:
            legs.append(current)
            current = []
        current.append(point)
        last_t = t
    if current:
        legs.append(current)
    return legs


def leg_summary(leg: list, base_ts: float) -> dict | None:
    callsigns = Counter()
    for point in leg:
        details = point[8]
        if details and details.get("flight"):
            callsigns[details["flight"].strip()] += 1
    if not callsigns:
        return None
    callsign = callsigns.most_common(1)[0][0]
    match = AIRLINE_CALLSIGN.match(callsign)
    if not match:
        return None
    airborne = [p for p in leg if p[3] != "ground"]
    if not airborne:
        return None
    first, last = leg[0], leg[-1]
    origin = nearest_airport(first[1], first[2]) if is_low(first[3]) else None
    destination = nearest_airport(last[1], last[2]) if is_low(last[3]) else None
    if origin and origin == destination:
        destination = None
    return {
        "callsign": callsign,
        "airline": match.group(1),
        "origin": origin,
        "destination": destination,
        "start": base_ts + first[0],
        "end": base_ts + last[0],
    }


def process_file(path: str) -> list[dict]:
    try:
        with gzip.open(path, "rt") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    legs = []
    for leg in split_legs(data.get("trace") or []):
        summary = leg_summary(leg, data.get("timestamp", 0))
        if summary:
            summary["type"] = data.get("t")
            summary["icao"] = data.get("icao")
            legs.append(summary)
    return legs


def init_worker(grid):
    global _airports
    _airports = grid


def resolve_leg(leg: dict, claimed: dict[str, list[str]]) -> tuple[str, str, str] | None:
    """Return (origin, destination, confidence) for a leg."""
    origin, destination = leg["origin"], leg["destination"]
    if origin and destination:
        return origin, destination, "observed"
    sequence = claimed.get(leg["callsign"])
    if not sequence:
        return None
    pairs = list(zip(sequence, sequence[1:]))
    for claimed_origin, claimed_destination in pairs:
        if origin and claimed_origin == origin:
            return origin, claimed_destination, "half-observed"
        if destination and claimed_destination == destination:
            return claimed_origin, destination, "half-observed"
    if not origin and not destination and len(pairs) == 1:
        return pairs[0][0], pairs[0][1], "claimed"
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--traces", required=True, type=Path)
    parser.add_argument("--standing-data", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--legs-output", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()

    airports = load_airports(args.standing_data)
    claimed = load_claimed_routes(args.standing_data)
    grid = build_grid(airports)
    files = [str(p) for p in args.traces.rglob("trace_full_*.json")]

    legs: list[dict] = []
    with Pool(args.workers, initializer=init_worker, initargs=(grid,)) as pool:
        for result in pool.imap_unordered(process_file, files, chunksize=64):
            legs.extend(result)

    routes: dict[tuple[str, str], dict] = {}
    stats = Counter()
    seen_flights: set[tuple] = set()
    for leg in legs:
        resolved = resolve_leg(leg, claimed)
        stats["legs"] += 1
        if not resolved:
            stats["unresolved"] += 1
            continue
        origin, destination, confidence = resolved
        # one flight split by a coverage gap (e.g. over an ocean) is one flight
        flight_key = (leg.get("icao"), leg["callsign"], origin, destination)
        if flight_key in seen_flights:
            stats["duplicate"] += 1
            continue
        seen_flights.add(flight_key)
        stats[confidence] += 1
        if origin not in airports or destination not in airports:
            stats["unknown_airport"] += 1
            continue
        route = routes.setdefault(
            (origin, destination),
            {
                "origin": origin,
                "origin_iata": airports[origin]["iata"],
                "destination": destination,
                "destination_iata": airports[destination]["iata"],
                "flights": 0,
                "observed": 0,
                "half_observed": 0,
                "airlines": Counter(),
                "last_seen": 0,
            },
        )
        route["flights"] += 1
        route["observed"] += confidence == "observed"
        route["half_observed"] += confidence == "half-observed"
        route["airlines"][leg["airline"]] += 1
        route["last_seen"] = max(route["last_seen"], leg["end"])

    output = []
    for route in routes.values():
        route["airlines"] = dict(route["airlines"].most_common())
        output.append(route)
    output.sort(key=lambda r: (-r["flights"], r["origin"], r["destination"]))
    args.output.write_text(json.dumps({"stats": stats, "routes": output}, indent=1))
    if args.legs_output:
        args.legs_output.write_text(json.dumps(legs))
    print(json.dumps({"files": len(files), "routes": len(output), **stats}, indent=1))


if __name__ == "__main__":
    main()
