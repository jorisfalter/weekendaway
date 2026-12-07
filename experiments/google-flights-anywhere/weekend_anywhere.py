#!/usr/bin/env python3
"""Google Flights Explore proof of concept for destination-indifferent trips."""

from __future__ import annotations

import argparse
import copy
import contextlib
import hashlib
import io
import itertools
import json
import os
import pickle
import queue
import re
import sys
import threading
import time
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable
from urllib.parse import quote

from google_flights import (
    FlightData,
    Passengers,
    create_filter,
    get_flights_from_filter,
    search_airport,
)
from google_flights.main import get_booking_url
from playwright.sync_api import Page, TimeoutError, sync_playwright

# Bridge the Playwright consent flow to the google_flights HTTP client.
# Why: from an EU datacenter IP, every plain HTTP call to google.com/travel/flights
# is redirected to consent.google.com, which the upstream library cannot parse —
# so every detail lookup fails. Playwright already handles the consent screen for
# the Explore page; we harvest the resulting Google cookies and inject them into
# the primp client used by google_flights for the detail fetches.
import google_flights.main as _gf_main  # noqa: E402

GF_HTTP_COOKIES: dict[str, str] = {"CONSENT": "PENDING+999"}


def update_google_http_cookies(playwright_cookies):
    for cookie in playwright_cookies:
        domain = cookie.get("domain", "")
        if "google.com" in domain:
            GF_HTTP_COOKIES[cookie["name"]] = cookie["value"]


def _build_patched_fetch(url: str):
    def _patched(params):
        from primp import Client as _Client
        client = _Client(impersonate="chrome_126", verify=False)
        res = client.get(url, params=params, cookies=dict(GF_HTTP_COOKIES))
        return res if res.status_code == 200 else None
    return _patched


_gf_main.fetch_search = _build_patched_fetch("https://www.google.com/travel/flights")
_gf_main.fetch_booking = _build_patched_fetch("https://www.google.com/travel/flights/booking")

# Since late Nov 2026 Google answers about half of all flight searches with a
# variant whose itineraries have no legs; asking again usually works. Retry
# here, at the single choke point the library also uses internally (its
# round-trip search calls this per outbound), and cache good answers on disk
# so repeated searches for the same route and dates are instant.
EMPTY_VARIANT_RETRIES = 3
FLIGHT_CACHE_DIR = Path(os.environ.get("FFF_FLIGHT_CACHE_DIR", "/tmp/fff-flight-cache"))
FLIGHT_CACHE_TTL_SECONDS = 3 * 3600
_uncached_get_flights_from_filter = _gf_main.get_flights_from_filter


def _itineraries(result) -> list:
    return [*(result.best or []), *(result.other or [])]


def resilient_get_flights_from_filter(flight_filter, currency="EUR", language="en-GB", **kwargs):
    key = hashlib.sha256(
        f"{flight_filter.as_b64().decode()}|{currency}|{language}".encode()
    ).hexdigest()
    cache_path = FLIGHT_CACHE_DIR / f"{key}.pickle"
    try:
        if time.time() - cache_path.stat().st_mtime < FLIGHT_CACHE_TTL_SECONDS:
            with cache_path.open("rb") as handle:
                return pickle.load(handle)
    except (OSError, EOFError, pickle.PickleError, AttributeError, ImportError):
        pass

    result = None
    for attempt in range(EMPTY_VARIANT_RETRIES + 1):
        try:
            result = _uncached_get_flights_from_filter(flight_filter, currency, language, **kwargs)
        except Exception:
            # transient network errors ("Network is unreachable"); the library's
            # own fallback then fails with UnboundLocalError
            if attempt == EMPTY_VARIANT_RETRIES:
                raise
            time.sleep(0.5)
            continue
        itineraries = _itineraries(result) if result is not None else []
        if not itineraries or any(i.flights for i in itineraries):
            break
    if result is None:
        return None

    with_legs = [i for i in _itineraries(result) if i.flights]
    if not with_legs:
        # still the leg-less variant (or genuinely nothing): "no flights"
        result.best = None
        result.other = None
        return result
    result.best = [i for i in (result.best or []) if i.flights] or None
    result.other = [i for i in (result.other or []) if i.flights] or None
    try:
        FLIGHT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        cached = copy.copy(result)
        cached.raw = None  # the undecoded page data is ~90 % of the size and unused
        with tmp.open("wb") as handle:
            pickle.dump(cached, handle)
        os.replace(tmp, cache_path)
    except OSError:
        pass
    return result


def prune_flight_cache() -> None:
    cutoff = time.time() - FLIGHT_CACHE_TTL_SECONDS
    try:
        for path in FLIGHT_CACHE_DIR.iterdir():
            with contextlib.suppress(OSError):
                if path.stat().st_mtime < cutoff:
                    path.unlink()
    except OSError:
        pass


_gf_main.get_flights_from_filter = resilient_get_flights_from_filter
get_flights_from_filter = resilient_get_flights_from_filter  # noqa: F811

from route_sources import adsb as adsb_routes
from route_sources.flightsfrom import get_routes as flightsfrom_routes


PRICE_RE = re.compile(r"^([€$£])\s?([\d.,]+)$")
STOPS_RE = re.compile(r"^(Non-stop|[0-9]+ stops?|[0-9]+ stop)$", re.IGNORECASE)
DURATION_RE = re.compile(r"^(?:(\d+)\s*hrs?)?(?:\s*(\d+)\s*min)?$")
DISTANCE_RE = re.compile(r"^\d+(?:\.\d+)?h$")
FOOTER_MARKERS = {
    "About",
    "Privacy",
    "Terms",
    "Explore nearby",
    "Keyboard shortcuts",
}
CURRENCY_BY_SYMBOL = {"€": "EUR", "$": "USD", "£": "GBP"}
CITY_AIRPORT_GROUPS = {
    "LONDON": ["LHR", "LGW", "STN", "LTN", "LCY", "SEN"],
    "LON": ["LHR", "LGW", "STN", "LTN", "LCY", "SEN"],
    "MILAN": ["MXP", "LIN", "BGY"],
    "MIL": ["MXP", "LIN", "BGY"],
    "PARIS": ["CDG", "ORY", "BVA"],
    "PAR": ["CDG", "ORY", "BVA"],
    "ROME": ["FCO", "CIA"],
    "ROM": ["FCO", "CIA"],
    "BRUSSELS": ["BRU", "CRL"],
    "BRU": ["BRU", "CRL"],
    "STOCKHOLM": ["ARN", "BMA", "NYO", "VST"],
    "STO": ["ARN", "BMA", "NYO", "VST"],
    "OSLO": ["OSL", "TRF"],
    "OSL": ["OSL", "TRF"],
    "WARSAW": ["WAW", "WMI"],
    "WAW": ["WAW", "WMI"],
    "VENICE": ["VCE", "TSF"],
    "VEN": ["VCE", "TSF"],
    "BARCELONA": ["BCN", "GRO", "REU"],
    "BCN": ["BCN", "GRO", "REU"],
    "BANGKOK": ["BKK", "DMK"],
    "BKK": ["BKK", "DMK"],
    "TOKYO": ["HND", "NRT"],
    "TYO": ["HND", "NRT"],
    "SEOUL": ["ICN", "GMP"],
    "SEL": ["ICN", "GMP"],
    "SHANGHAI": ["PVG", "SHA"],
    "SHA": ["PVG", "SHA"],
    "BEIJING": ["PEK", "PKX"],
    "BJS": ["PEK", "PKX"],
    "TAIPEI": ["TPE", "TSA"],
    "TPE": ["TPE", "TSA"],
    "JAKARTA": ["CGK", "HLP"],
    "JKT": ["CGK", "HLP"],
    "KUALA LUMPUR": ["KUL", "SZB"],
    "KUL": ["KUL", "SZB"],
    "DUBAI": ["DXB", "DWC"],
    "DXB": ["DXB", "DWC"],
    "NEW YORK": ["JFK", "EWR", "LGA"],
    "NYC": ["JFK", "EWR", "LGA"],
    "LOS ANGELES": ["LAX", "BUR", "LGB", "ONT", "SNA"],
    "LAX": ["LAX", "BUR", "LGB", "ONT", "SNA"],
    "CHICAGO": ["ORD", "MDW"],
    "CHI": ["ORD", "MDW"],
    "WASHINGTON": ["IAD", "DCA", "BWI"],
    "WAS": ["IAD", "DCA", "BWI"],
    "SAN FRANCISCO": ["SFO", "OAK", "SJC"],
    "SFO": ["SFO", "OAK", "SJC"],
    "MIAMI": ["MIA", "FLL", "PBI"],
    "MIA": ["MIA", "FLL", "PBI"],
    "TORONTO": ["YYZ", "YTZ", "YHM"],
    "YTO": ["YYZ", "YTZ", "YHM"],
    "MONTREAL": ["YUL", "YHU"],
    "YMQ": ["YUL", "YHU"],
    "SAO PAULO": ["GRU", "CGH", "VCP"],
    "SAO": ["GRU", "CGH", "VCP"],
    "RIO DE JANEIRO": ["GIG", "SDU"],
    "RIO": ["GIG", "SDU"],
    "BUENOS AIRES": ["EZE", "AEP"],
    "BUE": ["EZE", "AEP"],
    "MELBOURNE": ["MEL", "AVV"],
    "MEL": ["MEL", "AVV"],
}
ONE_WAY_PAIR_OPTION_LIMIT = 24
EXPLORE_RETRIES = 3
# Price lookups run in parallel; each is a handful of ~1 s HTTP requests.
PRICE_WORKERS = int(os.environ.get("FFF_PRICE_WORKERS", "4"))
# server.js kills a search after 420 s; stop starting lookups after this.
PRICING_BUDGET_SECONDS = 300
_output_lock = threading.Lock()
SEARCH_STARTED = time.monotonic()


def _emit(line: str) -> None:
    with _output_lock:
        sys.stderr.write(line + "\n")
        sys.stderr.flush()


def emit_progress(enabled: bool, message: str) -> None:
    if enabled:
        _emit(f"PROGRESS:{message}")


def emit_result(enabled: bool, result: "ExploreResult") -> None:
    if enabled:
        _emit(f"RESULT:{json.dumps(asdict(result), ensure_ascii=False)}")


def emit_candidates(enabled: bool, candidates: list) -> None:
    if enabled:
        _emit(f"CANDIDATES:{json.dumps([asdict(c) for c in candidates], ensure_ascii=False)}")


@dataclass
class ExploreResult:
    source_order: int
    destination: str
    price: float
    currency: str
    stops: str | None
    duration_minutes: int | None
    option_number: int | None = None
    destination_code: str | None = None
    destination_airport_code: str | None = None
    destination_airport_name: str | None = None
    return_airport_code: str | None = None
    return_airport_name: str | None = None
    detail_price: float | None = None
    detail_stops: str | None = None
    outbound_duration_minutes: int | None = None
    return_duration_minutes: int | None = None
    outbound_airlines: list[str] | None = None
    return_airlines: list[str] | None = None
    airline_codes: list[str] | None = None
    outbound_departure_time: str | None = None
    outbound_arrival_time: str | None = None
    return_departure_time: str | None = None
    return_arrival_time: str | None = None
    booking_url: str | None = None
    return_booking_url: str | None = None
    detail_error: str | None = None


def next_weekend(today: date | None = None) -> tuple[str, str]:
    today = today or date.today()
    days_until_friday = (4 - today.weekday()) % 7
    if days_until_friday == 0:
        days_until_friday = 7
    friday = today + timedelta(days=days_until_friday)
    sunday = friday + timedelta(days=2)
    return friday.isoformat(), sunday.isoformat()


def build_explore_url(
    *,
    origin: str,
    departure_date: str,
    return_date: str | None,
    currency: str,
    language: str,
    max_stops: int | None,
) -> str:
    if return_date:
        flight_data = [
            FlightData(date=departure_date, from_airport=[origin], to_airport=[]),
            FlightData(date=return_date, from_airport=[], to_airport=[origin]),
        ]
        trip = "round-trip"
    else:
        flight_data = [
            FlightData(date=departure_date, from_airport=[origin], to_airport=[]),
        ]
        trip = "one-way"

    tfs_filter = create_filter(
        flight_data=flight_data,
        trip=trip,
        passengers=Passengers(adults=1),
        seat="economy",
        max_stops=max_stops,
    )
    tfs = quote(tfs_filter.as_b64().decode("utf-8"))
    return (
        f"https://www.google.com/travel/explore?tfs={tfs}"
        f"&hl={language}&curr={currency}"
    )


def accept_google_consent(page: Page) -> None:
    if "consent.google.com" not in page.url:
        return

    for label in ("Reject all", "Accept all"):
        try:
            page.get_by_role("button", name=label).click(timeout=10_000)
            page.wait_for_load_state("domcontentloaded", timeout=45_000)
            return
        except TimeoutError:
            continue


def _read_body(page: Page) -> list[str]:
    text = page.locator("body").inner_text(timeout=15_000)
    return [line.strip() for line in text.splitlines() if line.strip()]


EXPLORE_POLL_MS = 1_000
EXPLORE_MIN_WAIT_MS = 4_000


def body_lines(page: Page, wait_ms: int) -> list[str]:
    """Read Explore once its destination list stops growing.

    Used to sleep the full wait_ms (18 s) every time. Now it polls each second
    and returns when the parsed destination count is unchanged for two polls,
    or straight away on Google's "Oops" error page so the caller can reload.
    wait_ms stays the upper bound.
    """
    started = time.monotonic()
    previous, stable = -1, 0
    lines: list[str] = []
    while True:
        page.wait_for_timeout(EXPLORE_POLL_MS)
        elapsed_ms = (time.monotonic() - started) * 1000
        try:
            lines = _read_body(page)
        except Exception:
            lines = []
        if any(line.startswith("Oops") for line in lines):
            return lines
        count = len(extract_results(lines, 200, "page"))
        stable = stable + 1 if count == previous and count > 0 else 0
        previous = count
        if (stable >= 2 and elapsed_ms >= EXPLORE_MIN_WAIT_MS) or elapsed_ms >= wait_ms:
            return lines


def parse_price(raw: str) -> tuple[float, str] | None:
    match = PRICE_RE.match(raw)
    if not match:
        return None
    symbol, amount = match.groups()
    normalized = amount.replace(".", "").replace(",", ".")
    return float(normalized), CURRENCY_BY_SYMBOL.get(symbol, symbol)


def parse_duration(raw: str) -> int | None:
    match = DURATION_RE.match(raw)
    if not match or not any(match.groups()):
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    return hours * 60 + minutes


def parse_time_filter(raw: str | None) -> int | None:
    if not raw:
        return None
    match = re.match(r"^(\d{1,2}):(\d{2})$", raw)
    if not match:
        return None
    hours, minutes = int(match.group(1)), int(match.group(2))
    if hours > 23 or minutes > 59:
        return None
    return hours * 60 + minutes


def effective_price(result: ExploreResult) -> float:
    return result.detail_price if result.detail_price is not None else result.price


def within_max_price(result: ExploreResult, max_price: float | None) -> bool:
    return not max_price or effective_price(result) <= max_price


def date_tuple_to_iso(raw: list[int] | tuple[int, ...] | None) -> str | None:
    if not raw or len(raw) < 3:
        return None
    year, month, day = raw[:3]
    if year is None or month is None or day is None:
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def format_time(raw: list[int] | tuple[int, ...] | None) -> str | None:
    if not raw:
        return None
    hours = raw[0]
    minutes = raw[1] if len(raw) > 1 else 0
    if hours is None:
        return None
    if minutes is None:
        minutes = 0
    return f"{hours:02d}:{minutes:02d}"


def minutes_from_time(raw: list[int] | tuple[int, ...] | None) -> int | None:
    if not raw:
        return None
    hours = raw[0]
    minutes = raw[1] if len(raw) > 1 else 0
    if hours is None:
        return None
    if minutes is None:
        minutes = 0
    return hours * 60 + minutes


def airline_names(itinerary) -> list[str]:
    names: list[str] = []
    for flight in itinerary.flights or []:
        name = flight.airline_name or flight.airline
        if name and name not in names:
            names.append(name)
    return names


def airline_codes(itinerary) -> list[str]:
    codes: list[str] = []
    for flight in itinerary.flights or []:
        code = flight.airline
        if code and code not in codes:
            codes.append(code)
    return codes


def is_noise_line(raw: str) -> bool:
    return bool(
        parse_price(raw)
        or STOPS_RE.match(raw)
        or parse_duration(raw)
        or DISTANCE_RE.match(raw)
    )


def extract_results(lines: Iterable[str], limit: int, sort: str) -> list[ExploreResult]:
    results: list[ExploreResult] = []
    lines = list(lines)

    try:
        start = lines.index("About these results") + 1
    except ValueError:
        start = 0

    index = start
    while index < len(lines) - 1:
        current = lines[index]
        if current in FOOTER_MARKERS:
            break

        if is_noise_line(current):
            index += 1
            continue

        price_info = parse_price(lines[index + 1])
        if not price_info:
            index += 1
            continue

        destination = current
        price, currency = price_info
        stops = None
        duration_minutes = None
        duration_index = None

        lookahead = list(enumerate(lines[index + 2 : index + 7], start=index + 2))
        for item_index, item in lookahead:
            if stops is None and STOPS_RE.match(item):
                stops = item
                continue
            if duration_minutes is None:
                duration_minutes = parse_duration(item)
                if duration_minutes is not None:
                    duration_index = item_index

        results.append(
            ExploreResult(
                source_order=len(results) + 1,
                destination=destination,
                price=price,
                currency=currency,
                stops=stops,
                duration_minutes=duration_minutes,
            )
        )

        if duration_index is None:
            index += 2
        else:
            index = duration_index + 1
            if index < len(lines) and DISTANCE_RE.match(lines[index]):
                index += 1
            if index < len(lines) and parse_price(lines[index]):
                index += 1

    if sort == "price":
        results.sort(key=lambda result: (result.price, result.source_order))
    elif sort == "duration":
        results.sort(
            key=lambda result: (
                result.duration_minutes
                if result.duration_minutes is not None
                else 10_000_000,
                result.price,
            )
        )

    return results[:limit]


def resolve_destination_codes(destination: str) -> list[str]:
    destination_key = destination.upper()
    if destination_key in CITY_AIRPORT_GROUPS:
        return CITY_AIRPORT_GROUPS[destination_key]

    try:
        codes = search_airport(destination) or []
    except Exception:
        return []

    seen: set[str] = set()
    clean_codes: list[str] = []
    for code in codes:
        if not re.match(r"^[A-Z]{3}$", code):
            continue
        if code in seen:
            continue
        seen.add(code)
        if code in CITY_AIRPORT_GROUPS:
            for group_code in CITY_AIRPORT_GROUPS[code]:
                if group_code not in seen:
                    seen.add(group_code)
                    clean_codes.append(group_code)
            continue
        clean_codes.append(code)
    return clean_codes[:8]


def result_destination_codes(result: ExploreResult) -> list[str]:
    if result.destination_code and re.match(
        r"^[A-Z]{3}(?:/[A-Z]{3})*$", result.destination_code
    ):
        return result.destination_code.split("/")
    return resolve_destination_codes(result.destination)


def uses_city_airport_group(destination: str, codes: list[str]) -> bool:
    destination_key = destination.upper()
    if destination_key in CITY_AIRPORT_GROUPS:
        return True
    return any(code in CITY_AIRPORT_GROUPS for code in codes)


def option_passes_time_filters(
    option: dict,
    *,
    departure_date: str,
    return_date: str,
    max_stops: int | None,
    outbound_after: int | None,
    outbound_before: int | None,
    return_after: int | None,
    return_before: int | None,
) -> bool:
    outbound = option["outbound"]
    return_flight = option["return"]
    outbound_departure = minutes_from_time(outbound.departure_time)
    outbound_arrival = minutes_from_time(outbound.arrival_time)
    return_departure = minutes_from_time(return_flight.departure_time)
    return_arrival = minutes_from_time(return_flight.arrival_time)
    outbound_stops = len(outbound.layovers or [])
    return_stops = len(return_flight.layovers or [])
    outbound_departure_date = date_tuple_to_iso(outbound.departure_date)
    outbound_arrival_date = date_tuple_to_iso(outbound.arrival_date)
    return_departure_date = date_tuple_to_iso(return_flight.departure_date)
    return_arrival_date = date_tuple_to_iso(return_flight.arrival_date)

    if outbound_departure_date != departure_date:
        return False
    if outbound_arrival_date != departure_date:
        return False
    if return_departure_date != return_date:
        return False
    if return_arrival_date != return_date:
        return False
    if departure_date == return_date and (
        outbound_arrival is None
        or return_departure is None
        or outbound_arrival > return_departure
    ):
        return False
    if max_stops is not None and (
        outbound_stops > max_stops or return_stops > max_stops
    ):
        return False

    if outbound_after is not None and (
        outbound_departure is None or outbound_departure < outbound_after
    ):
        return False
    if outbound_before is not None and (
        outbound_departure is None or outbound_departure > outbound_before
    ):
        return False
    if return_after is not None and (
        return_arrival is None or return_arrival < return_after
    ):
        return False
    if return_before is not None and (
        return_arrival is None or return_arrival > return_before
    ):
        return False
    return True


def option_total_price(option: dict) -> float:
    # Google reports 0.0 when it has no fare for a flight (seen for Airlink),
    # so a falsy price means "unknown", never "free".
    if option.get("price"):
        return option["price"]
    return option["outbound"].itinerary_summary.price or 10_000_000


def itinerary_key(itinerary) -> tuple:
    return tuple(
        (
            flight.departure_airport,
            flight.arrival_airport,
            tuple(flight.departure_date or []),
            tuple(flight.departure_time or []),
            flight.airline,
            flight.flight_number,
        )
        for flight in itinerary.flights or []
    )


def selected_one_way_filter(option: dict):
    flight_filter = copy.deepcopy(option["filter"])
    flight_filter.flight_data[0].itin_data = []
    for leg in option["flight"].flights:
        flight_filter.flight_data[0].itin_data.append(
            {
                "departure_airport": leg.departure_airport,
                "arrival_airport": leg.arrival_airport,
                "departure_date": (
                    f"{leg.departure_date[0]}-"
                    f"{leg.departure_date[1]:02d}-"
                    f"{leg.departure_date[2]:02d}"
                ),
                "flight_code": leg.airline,
                "flight_number": leg.flight_number,
            }
        )
    return flight_filter


def itinerary_data(itinerary) -> list[dict]:
    return [
        {
            "departure_airport": leg.departure_airport,
            "arrival_airport": leg.arrival_airport,
            "departure_date": (
                f"{leg.departure_date[0]}-"
                f"{leg.departure_date[1]:02d}-"
                f"{leg.departure_date[2]:02d}"
            ),
            "flight_code": leg.airline,
            "flight_number": leg.flight_number,
        }
        for leg in itinerary.flights
    ]


def selected_round_trip_filter_from_one_way_pair(outbound_option: dict, return_option: dict):
    outbound_data = outbound_option["filter"].flight_data[0]
    return_data = return_option["filter"].flight_data[0]
    max_stops = outbound_option["filter"].max_stops

    flight_filter = create_filter(
        flight_data=[
            FlightData(
                date=outbound_data.date,
                from_airport=outbound_data.from_airport,
                to_airport=outbound_data.to_airport,
            ),
            FlightData(
                date=return_data.date,
                from_airport=return_data.from_airport,
                to_airport=return_data.to_airport,
            ),
        ],
        trip="round-trip",
        passengers=Passengers(adults=1),
        seat="economy",
        max_stops=max_stops,
    )
    flight_filter.flight_data[0].itin_data = itinerary_data(outbound_option["flight"])
    flight_filter.flight_data[1].itin_data = itinerary_data(return_option["flight"])
    return flight_filter


def one_way_booking_url(option: dict, *, currency: str, language: str) -> str | None:
    try:
        return get_booking_url(
            selected_one_way_filter(option),
            currency=currency,
            language=language,
        )
    except Exception:
        return None


def round_trip_booking_url_from_one_way_pair(
    outbound_option: dict,
    return_option: dict,
    *,
    currency: str,
    language: str,
) -> str | None:
    try:
        return get_booking_url(
            selected_round_trip_filter_from_one_way_pair(outbound_option, return_option),
            currency=currency,
            language=language,
        )
    except Exception:
        return None


def get_one_way_pair_options(
    one_way_filter,
    *,
    currency: str,
    language: str,
) -> list[dict]:
    response = get_flights_from_filter(
        one_way_filter,
        currency=currency,
        language=language,
    )
    if response is None:
        return []
    if response.other is None and response.best is None:
        return []

    itineraries = [*(response.best or []), *(response.other or [])]
    options: list[dict] = []
    seen: set[tuple] = set()
    for flight in itineraries:
        # Since late Nov 2026 Google mixes in itineraries without legs; one of
        # them used to crash the whole lookup for a destination.
        if not flight.flights:
            continue
        key = itinerary_key(flight)
        if key in seen:
            continue
        seen.add(key)
        options.append({"flight": flight, "filter": one_way_filter})
        if len(options) >= ONE_WAY_PAIR_OPTION_LIMIT:
            break
    return options


# Outbound flights per round-trip search that get a return search. Each costs
# one ~2 MB Google response (~0.3 s CPU on our single core).
ROUND_TRIP_OUTBOUNDS = 3


def outbound_passes_filters(
    outbound,
    *,
    departure_date: str,
    max_stops: int | None,
    outbound_after: int | None,
    outbound_before: int | None,
) -> bool:
    if date_tuple_to_iso(outbound.departure_date) != departure_date:
        return False
    if date_tuple_to_iso(outbound.arrival_date) != departure_date:
        return False
    if max_stops is not None and len(outbound.layovers or []) > max_stops:
        return False
    departure = minutes_from_time(outbound.departure_time)
    if outbound_after is not None and (departure is None or departure < outbound_after):
        return False
    if outbound_before is not None and (departure is None or departure > outbound_before):
        return False
    return True


def filtered_round_trip_options(base_filter, *, currency: str, language: str, outbound_ok, option_ok) -> list[dict]:
    """Round-trip search that filters before it spends requests.

    The library version fetches a return search and a booking URL for every
    outbound, including outbounds outside the time window, and blindly takes
    the first return. Here only the cheapest outbounds that fit get a return
    search, the first *fitting* return is kept, and the booking URL is only
    fetched later for options that are actually shown.
    """
    outbound_res = get_flights_from_filter(base_filter, currency=currency, language=language)
    if outbound_res is None or (outbound_res.best is None and outbound_res.other is None):
        raise ValueError("No outbound flights found")
    outbounds = [o for o in _itineraries(outbound_res) if o.flights and outbound_ok(o)]
    outbounds.sort(key=lambda o: o.itinerary_summary.price or 10_000_000)

    options: list[dict] = []
    for outbound in outbounds[:ROUND_TRIP_OUTBOUNDS]:
        return_filter = copy.deepcopy(base_filter)
        return_filter.flight_data[0].itin_data = itinerary_data(outbound)
        return_res = get_flights_from_filter(return_filter, currency=currency, language=language)
        if return_res is None:
            continue
        for return_flight in _itineraries(return_res):
            if not return_flight.flights:
                continue
            option = {"outbound": outbound, "return": return_flight}
            if not option_ok(option):
                continue
            booking_filter = copy.deepcopy(return_filter)
            booking_filter.flight_data[1].itin_data = itinerary_data(return_flight)
            option["booking_filter"] = booking_filter
            # the return search prices the whole round trip
            option["price"] = (
                return_flight.itinerary_summary.price
                or outbound.itinerary_summary.price
            )
            options.append(option)
            break
    return options


def enrich_result_with_details(
    result: ExploreResult,
    *,
    origin: str,
    departure_date: str,
    return_date: str,
    currency: str,
    language: str,
    max_stops: int | None,
    outbound_after: int | None,
    outbound_before: int | None,
    return_after: int | None,
    return_before: int | None,
    options_per_destination: int,
) -> list[ExploreResult]:
    codes = result_destination_codes(result)
    if not codes:
        result.detail_error = "No airport code found"
        return []

    last_error = "No matching detail itinerary"
    grouped_search = uses_city_airport_group(result.destination, codes)
    result.destination_code = "/".join(codes) if grouped_search else codes[0]

    matching_options: list[dict] = []
    searched_pairs: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()

    def collect_matching_options(
        outbound_codes: list[str], return_codes: list[str]
    ) -> None:
        nonlocal last_error
        pair_key = (tuple(outbound_codes), tuple(return_codes))
        if pair_key in searched_pairs:
            return
        searched_pairs.add(pair_key)

        detail_filter = create_filter(
            flight_data=[
                FlightData(
                    date=departure_date,
                    from_airport=[origin],
                    to_airport=outbound_codes,
                ),
                FlightData(
                    date=return_date,
                    from_airport=return_codes,
                    to_airport=[origin],
                ),
            ],
            trip="round-trip",
            passengers=Passengers(adults=1),
            seat="economy",
            max_stops=max_stops,
        )

        def option_ok(option: dict) -> bool:
            return option_passes_time_filters(
                option,
                departure_date=departure_date,
                return_date=return_date,
                max_stops=max_stops,
                outbound_after=outbound_after,
                outbound_before=outbound_before,
                return_after=return_after,
                return_before=return_before,
            )

        try:
            options = filtered_round_trip_options(
                detail_filter,
                currency=currency,
                language=language,
                outbound_ok=lambda outbound: outbound_passes_filters(
                    outbound,
                    departure_date=departure_date,
                    max_stops=max_stops,
                    outbound_after=outbound_after,
                    outbound_before=outbound_before,
                ),
                option_ok=option_ok,
            )
        except Exception as error:
            last_error = str(error)
            return

        matching_options.extend(
            option
            for option in options
            if option_passes_time_filters(
                option,
                departure_date=departure_date,
                return_date=return_date,
                max_stops=max_stops,
                outbound_after=outbound_after,
                outbound_before=outbound_before,
                return_after=return_after,
                return_before=return_before,
            )
        )

    def collect_one_way_pair_options(pair_codes: list[str]) -> None:
        one_way_options: dict[tuple[str, str, str], list[dict]] = {}

        def get_one_way(origin_code: str, destination_code: str, flight_date: str) -> list[dict]:
            key = (origin_code, destination_code, flight_date)
            if key in one_way_options:
                return one_way_options[key]

            one_way_filter = create_filter(
                flight_data=[
                    FlightData(
                        date=flight_date,
                        from_airport=[origin_code],
                        to_airport=[destination_code],
                    )
                ],
                trip="one-way",
                passengers=Passengers(adults=1),
                seat="economy",
                max_stops=max_stops,
            )
            try:
                with contextlib.nullcontext():
                    raw_options = get_one_way_pair_options(
                        one_way_filter,
                        currency=currency,
                        language=language,
                    )
            except Exception:
                raw_options = []

            one_way_options[key] = raw_options
            return one_way_options[key]

        for outbound_code in pair_codes:
            outbound_options = get_one_way(origin, outbound_code, departure_date)
            if not outbound_options:
                continue
            for return_code in pair_codes:
                return_options = get_one_way(return_code, origin, return_date)
                for outbound_option in outbound_options:
                    for return_option in return_options:
                        outbound = outbound_option["flight"]
                        return_flight = return_option["flight"]
                        outbound_price = outbound.itinerary_summary.price
                        return_price = return_flight.itinerary_summary.price
                        # None or 0.0 means Google has no fare for this flight.
                        if not outbound_price or not return_price:
                            continue
                        combined = {
                            "outbound": outbound,
                            "return": return_flight,
                            "price": round(outbound_price + return_price, 2),
                            "outbound_one_way": outbound_option,
                            "return_one_way": return_option,
                            "mixed_airports": outbound_code != return_code,
                        }
                        if option_passes_time_filters(
                            combined,
                            departure_date=departure_date,
                            return_date=return_date,
                            max_stops=max_stops,
                            outbound_after=outbound_after,
                            outbound_before=outbound_before,
                            return_after=return_after,
                            return_before=return_before,
                        ):
                            matching_options.append(combined)

    if grouped_search:
        collect_matching_options(codes, codes)
        seen_group_airports = sorted(
            {
                option["outbound"].arrival_airport
                for option in matching_options
                if option["outbound"].arrival_airport in codes
            }
            | {
                option["return"].departure_airport
                for option in matching_options
                if option["return"].departure_airport in codes
            }
        )
        pair_codes = [
            code
            for code in [*seen_group_airports, *codes]
            if code in codes
        ]
        pair_codes = list(dict.fromkeys(pair_codes))[:6]
        collect_one_way_pair_options(pair_codes)
    else:
        for code in codes[:4]:
            collect_matching_options([code], [code])
            # Google often cannot pair a return for carriers sold as one-way
            # fares (e.g. JNB-CPT on Airlink, LIFT, FlySafair), so fall back
            # to combining two one-way searches.
            # Skip it when Google has no outbound flight at all; two one-way
            # searches cannot find one either and only cost time.
            if departure_date == return_date or (
                not matching_options and last_error != "No outbound flights found"
            ):
                collect_one_way_pair_options([code])

    if not matching_options:
        result.detail_error = last_error
        return []

    matching_options.sort(
        key=lambda option: (
            option_total_price(option),
            minutes_from_time(option["outbound"].departure_time) or 10_000_000,
        )
    )

    detailed_results: list[ExploreResult] = []
    seen_options: set[tuple] = set()
    for selected in matching_options:
        outbound = selected["outbound"]
        return_flight = selected["return"]
        unique_key = (
            outbound.arrival_airport,
            return_flight.departure_airport,
            format_time(outbound.departure_time),
            format_time(return_flight.departure_time),
            option_total_price(selected),
        )
        if unique_key in seen_options:
            continue
        seen_options.add(unique_key)

        option_result = replace(result, option_number=len(detailed_results) + 1)
        max_leg_stops = max(len(outbound.layovers or []), len(return_flight.layovers or []))
        option_result.detail_price = option_total_price(selected)
        option_result.currency = outbound.itinerary_summary.currency or option_result.currency
        option_result.detail_stops = (
            "Non-stop"
            if max_leg_stops == 0
            else f"{max_leg_stops} stop" if max_leg_stops == 1 else f"{max_leg_stops} stops"
        )
        option_result.outbound_duration_minutes = outbound.travel_time
        option_result.return_duration_minutes = return_flight.travel_time
        option_result.outbound_airlines = airline_names(outbound)
        option_result.return_airlines = airline_names(return_flight)
        option_result.airline_codes = sorted(
            set(airline_codes(outbound) + airline_codes(return_flight))
        )
        option_result.destination_airport_code = outbound.arrival_airport
        option_result.destination_airport_name = (
            outbound.flights[-1].arrival_airport_name if outbound.flights else None
        )
        option_result.return_airport_code = return_flight.departure_airport
        option_result.return_airport_name = (
            return_flight.flights[0].departure_airport_name
            if return_flight.flights
            else None
        )
        option_result.outbound_departure_time = format_time(outbound.departure_time)
        option_result.outbound_arrival_time = format_time(outbound.arrival_time)
        option_result.return_departure_time = format_time(return_flight.departure_time)
        option_result.return_arrival_time = format_time(return_flight.arrival_time)
        if selected.get("outbound_one_way") and selected.get("return_one_way"):
            if outbound.arrival_airport == return_flight.departure_airport:
                option_result.booking_url = round_trip_booking_url_from_one_way_pair(
                    selected["outbound_one_way"],
                    selected["return_one_way"],
                    currency=currency,
                    language=language,
                )
                option_result.return_booking_url = None

            if not option_result.booking_url:
                option_result.booking_url = one_way_booking_url(
                    selected["outbound_one_way"],
                    currency=currency,
                    language=language,
                )
                option_result.return_booking_url = one_way_booking_url(
                    selected["return_one_way"],
                    currency=currency,
                    language=language,
                )
        else:
            option_result.booking_url = selected.get("url")
            if not option_result.booking_url and selected.get("booking_filter") is not None:
                try:
                    option_result.booking_url = get_booking_url(
                        selected["booking_filter"],
                        currency=currency,
                        language=language,
                    )
                except Exception:
                    option_result.booking_url = None
            option_result.return_booking_url = selected.get("return_url")
        option_result.detail_error = None
        detailed_results.append(option_result)
        if len(detailed_results) >= options_per_destination:
            break

    return detailed_results


def destination_key(name: str) -> str:
    """'Frankfurt am Main' and 'Frankfurt-am-Main' are the same city."""
    return re.sub(r"[^a-z]", "", name.lower())


class ParallelPricer:
    """Looks up exact flights for destinations on a small thread pool.

    Lower priority numbers run first, so Explore results (cheap, ranked by
    Google) overtake route-table candidates that were queued earlier.
    """

    def __init__(self, args: argparse.Namespace, *, departure_date: str, return_date: str, deadline: float):
        self.args = args
        self.departure_date = departure_date
        self.return_date = return_date
        self.deadline = deadline
        self.filters = {
            "outbound_after": parse_time_filter(args.outbound_after),
            "outbound_before": parse_time_filter(args.outbound_before),
            "return_after": parse_time_filter(args.return_after),
            "return_before": parse_time_filter(args.return_before),
        }
        self.tasks: queue.PriorityQueue = queue.PriorityQueue()
        self.order = itertools.count()

        self.lock = threading.Lock()
        self.seen: set[str] = set()
        self.results: list[ExploreResult] = []
        self.submitted = 0
        self.finished = 0
        self.workers = [
            threading.Thread(target=self._work, daemon=True) for _ in range(PRICE_WORKERS)
        ]
        for worker in self.workers:
            worker.start()

    def submit(self, result: ExploreResult, *, priority: int, options_per_destination: int) -> bool:
        key = destination_key(result.destination)
        with self.lock:
            if key in self.seen:
                return False
            self.seen.add(key)
            self.submitted += 1
        self.tasks.put((priority, next(self.order), result, options_per_destination))
        return True

    def _work(self) -> None:
        while True:
            _priority, _order, result, options = self.tasks.get()
            if result is None:
                return
            try:
                if time.monotonic() > self.deadline:
                    continue
                emit_progress(self.args.progress, f"Checking {result.destination}")
                detailed = enrich_result_with_details(
                    result,
                    origin=self.args.origin,
                    departure_date=self.departure_date,
                    return_date=self.return_date,
                    currency=self.args.currency,
                    language=self.args.language,
                    max_stops=self.args.max_stops,
                    options_per_destination=options,
                    **self.filters,
                )
                kept = [d for d in detailed if within_max_price(d, self.args.max_price)]
                with self.lock:
                    self.results.extend(kept)
                for item in kept:
                    emit_result(self.args.stream_results, item)
                emit_progress(
                    self.args.progress,
                    f"Found {len(kept)} option(s) for {result.destination}" if kept else f"Skipped {result.destination}",
                )
            except Exception as error:  # one destination must never sink the search
                emit_progress(self.args.progress, f"Skipped {result.destination} ({error})")
            finally:
                with self.lock:
                    self.finished += 1

    def finish(self) -> list[ExploreResult]:
        hard_stop = self.deadline + 60
        while time.monotonic() < hard_stop:
            with self.lock:
                if self.finished >= self.submitted:
                    break
            time.sleep(0.2)
        for _ in self.workers:
            self.tasks.put((10**9, next(self.order), None, 0))
        with self.lock:
            return list(self.results)


def known_detail_keys(results: list[ExploreResult]) -> set[str]:
    keys: set[str] = set()
    for result in results:
        for code in (
            result.destination_airport_code,
            result.return_airport_code,
            result.destination_code,
        ):
            if code:
                keys.update(code.split("/"))
        keys.add(result.destination.upper())
    return keys


def load_route_source_candidates(
    args: argparse.Namespace,
    *,
    existing_results: list[ExploreResult],
) -> list[ExploreResult]:
    if args.route_source == "adsb":
        label = "ADS-B"
        origin_codes = CITY_AIRPORT_GROUPS.get(args.origin.upper())

        def get_routes(origin, limit):
            return adsb_routes.get_routes(
                origin,
                limit=limit,
                origin_codes=origin_codes,
                priced=args.route_source_detail_limit,
            )
    elif args.route_source == "flightsfrom":
        label, get_routes = "FlightsFrom", flightsfrom_routes
    else:
        return []

    try:
        routes = get_routes(args.origin, limit=args.route_source_limit)
    except Exception as error:
        emit_progress(args.progress, f"{label} fallback unavailable: {error}")
        return []

    if args.max_duration_minutes:
        # route-table durations are estimates; keep some slack
        routes = [
            route
            for route in routes
            if not route.duration_minutes or route.duration_minutes <= args.max_duration_minutes * 1.15
        ]
    emit_candidates(args.stream_results, routes)

    seen = known_detail_keys(existing_results)
    candidates: list[ExploreResult] = []
    for route in routes:
        if route.destination_code in seen or route.destination.upper() in seen:
            continue
        candidates.append(
            ExploreResult(
                source_order=10_000 + len(candidates) + 1,
                destination=route.destination,
                price=10_000_000,
                currency=args.currency,
                stops="Non-stop",
                duration_minutes=route.duration_minutes,
                destination_code=route.destination_code,
                outbound_airlines=route.airlines,
                return_airlines=route.airlines,
            )
        )
        seen.add(route.destination_code)
        seen.add(route.destination.upper())

    emit_progress(
        args.progress,
        f"{label} added {len(candidates)} route candidate(s)",
    )
    return candidates


def run(args: argparse.Namespace) -> dict:
    departure_date = args.departure_date
    return_date = args.return_date
    if not departure_date:
        departure_date, default_return = next_weekend()
        return_date = return_date or default_return

    url = build_explore_url(
        origin=args.origin,
        departure_date=departure_date,
        return_date=return_date,
        currency=args.currency,
        language=args.language,
        max_stops=args.max_stops,
    )

    pricer: ParallelPricer | None = None
    route_candidates: list[ExploreResult] = []
    if args.include_details and return_date and args.route_source != "none":
        # The route table needs no browser: show it before Google has loaded.
        route_candidates = load_route_source_candidates(args, existing_results=[])

    emit_progress(args.progress, "Opening Google Travel Explore")
    with sync_playwright() as playwright:
        launch_options = {"headless": not args.headful}
        if args.browser_channel != "chromium":
            launch_options["channel"] = args.browser_channel
        browser = playwright.chromium.launch(**launch_options)
        page = browser.new_page(
            viewport={"width": args.width, "height": args.height},
            locale=args.language,
        )
        page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        accept_google_consent(page)
        update_google_http_cookies(page.context.cookies())

        if args.include_details and return_date:
            # Start pricing known routes right away; Explore loads meanwhile.
            pricer = ParallelPricer(
                args,
                departure_date=departure_date,
                return_date=return_date,
                deadline=SEARCH_STARTED + PRICING_BUDGET_SECONDS,
            )
            for index, candidate in enumerate(route_candidates[: args.route_source_detail_limit]):
                pricer.submit(candidate, priority=1_000 + index, options_per_destination=1)

        emit_progress(args.progress, "Waiting for Explore results")
        lines = body_lines(page, args.wait_ms)
        # Explore often renders "Oops, something went wrong." with no
        # destinations. The error sticks to the browser session: reloading
        # failed 8 of 8 times in a test on 2026-12-07, a fresh context
        # recovered 6 of 10. So retry in a new context.
        for attempt in range(1, EXPLORE_RETRIES + 1):
            if extract_results(lines, 1, "page"):
                break
            emit_progress(
                args.progress,
                f"Google Explore returned nothing, retrying ({attempt}/{EXPLORE_RETRIES})",
            )
            page.context.close()
            page = browser.new_page(
                viewport={"width": args.width, "height": args.height},
                locale=args.language,
            )
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            accept_google_consent(page)
            lines = body_lines(page, args.wait_ms)

        screenshot_path = None
        if args.screenshot:
            screenshot_path = str(Path(args.screenshot).resolve())
            page.screenshot(path=screenshot_path, full_page=True)

        final_url = page.url
        title = page.title()
        browser.close()

    explore_limit = args.limit
    if args.include_details:
        explore_limit = max(args.limit, args.detail_limit * 3)
    results = extract_results(lines, explore_limit, args.sort)
    results = [result for result in results if within_max_price(result, args.max_price)]
    emit_progress(args.progress, f"Explore returned {len(results)} destinations")

    if pricer is not None:
        emit_progress(args.progress, "Looking up exact flight times")
        for index, result in enumerate(results[: args.detail_limit]):
            pricer.submit(
                result,
                priority=index,
                options_per_destination=args.options_per_destination,
            )
        enriched_results = pricer.finish()

        unique: dict[tuple, ExploreResult] = {}
        for result in enriched_results:
            key = (
                result.destination_airport_code,
                result.return_airport_code,
                result.outbound_departure_time,
                result.return_departure_time,
                tuple(result.airline_codes or []),
            )
            if key not in unique or effective_price(result) < effective_price(unique[key]):
                unique[key] = result
        results = sorted(
            [
                result
                for result in unique.values()
                if within_max_price(result, args.max_price)
            ],
            key=lambda result: (
                effective_price(result),
                result.source_order,
            ),
        )[: args.limit]
        emit_progress(args.progress, f"Finished details for {len(results)} destinations")

    return {
        "provider": "google-travel-explore-unofficial",
        "origin": args.origin,
        "departure_date": departure_date,
        "return_date": return_date,
        "currency": args.currency,
        "language": args.language,
        "max_stops": args.max_stops,
        "max_price": args.max_price,
        "sort": args.sort,
        "include_details": args.include_details,
        "detail_limit": args.detail_limit,
        "options_per_destination": args.options_per_destination,
        "route_source": args.route_source,
        "outbound_after": args.outbound_after,
        "outbound_before": args.outbound_before,
        "return_after": args.return_after,
        "return_before": args.return_before,
        "url": final_url,
        "title": title,
        "screenshot": screenshot_path,
        "result_count": len(results),
        "results": [asdict(result) for result in results],
    }


def parser() -> argparse.ArgumentParser:
    default_departure, default_return = next_weekend()
    p = argparse.ArgumentParser(
        description="Find destination-indifferent Google Flights Explore results."
    )
    p.add_argument("--origin", default="AMS", help="Origin airport IATA code.")
    p.add_argument("--departure-date", default=default_departure)
    p.add_argument("--return-date", default=default_return)
    p.add_argument("--currency", default="EUR")
    p.add_argument("--language", default="en-GB")
    p.add_argument("--max-stops", type=int, default=0)
    p.add_argument("--max-price", type=float, default=0)
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--sort", choices=["price", "duration", "page"], default="price")
    p.add_argument("--include-details", action="store_true")
    p.add_argument("--detail-limit", type=int, default=50)
    p.add_argument("--options-per-destination", type=int, default=5)
    p.add_argument("--route-source", choices=["none", "adsb", "flightsfrom"], default="none")
    p.add_argument("--route-source-limit", type=int, default=80)
    p.add_argument("--route-source-detail-limit", type=int, default=16)
    p.add_argument("--max-duration-minutes", type=int, default=0)
    p.add_argument("--outbound-after")
    p.add_argument("--outbound-before")
    p.add_argument("--return-after")
    p.add_argument("--return-before")
    p.add_argument("--wait-ms", type=int, default=18_000)
    p.add_argument("--width", type=int, default=1440)
    p.add_argument("--height", type=int, default=1000)
    p.add_argument("--browser-channel", default="chrome")
    p.add_argument("--headful", action="store_true")
    p.add_argument("--screenshot")
    p.add_argument("--output")
    p.add_argument("--progress", action="store_true")
    p.add_argument("--stream-results", action="store_true")
    return p


def main() -> None:
    args = parser().parse_args()
    prune_flight_cache()
    real_stdout = sys.stdout
    # google_flights prints debug noise to stdout from worker threads; the
    # JSON payload must be the only thing on the real stdout.
    sys.stdout = open(os.devnull, "w")
    try:
        payload = run(args)
    finally:
        sys.stdout.close()
        sys.stdout = real_stdout
    output = json.dumps(payload, indent=2, ensure_ascii=False)

    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(output + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
