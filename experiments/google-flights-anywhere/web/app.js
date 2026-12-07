const form = document.querySelector("#search-form");
const statusEl = document.querySelector("#status");
const submit = document.querySelector("#submit");
const grid = document.querySelector("#grid");
const moreRoutes = document.querySelector("#more-routes");
// The scraper prices this many route-table destinations (routeSourceDetailLimit).
const PRICED_ROUTE_CANDIDATES = 40;
const title = document.querySelector("#result-title");
const eyebrow = document.querySelector("#eyebrow");
const sourceLink = document.querySelector("#source-link");
const mapEl = document.querySelector("#map");
const storageKey = "flaneurs:anywhere-settings:v6";
const originInput = document.querySelector("#origin");
const originCodeInput = document.querySelector("#originCode");
const originSuggestionsEl = document.querySelector("#origin-suggestions");
const defaultSubmitLabel = submit.textContent;
let activeSearch = null;
let nextSearchId = 0;
const originDisplayNames = {
  AMS: "Amsterdam",
  EIN: "Eindhoven",
  RTM: "Rotterdam",
  DUS: "Düsseldorf",
  CGN: "Cologne",
  BRU: "Brussels",
  CRL: "Charleroi",
  BER: "Berlin",
  LON: "London",
  PAR: "Paris",
  MIL: "Milan",
  BKK: "Bangkok",
  DMK: "Bangkok Don Mueang",
  TYO: "Tokyo",
  SEL: "Seoul",
  SHA: "Shanghai",
  BJS: "Beijing",
  TPE: "Taipei",
  JKT: "Jakarta",
  KUL: "Kuala Lumpur",
  DXB: "Dubai",
  NYC: "New York",
  LAX: "Los Angeles",
  CHI: "Chicago",
  WAS: "Washington",
  SFO: "San Francisco",
  MIA: "Miami",
  YTO: "Toronto",
  YMQ: "Montreal",
  SAO: "São Paulo",
  RIO: "Rio de Janeiro",
  BUE: "Buenos Aires",
  MEL: "Melbourne",
};

function formatLocalDate(date) {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function nextWeekend() {
  const today = new Date();
  const day = today.getDay();
  let daysUntilFriday = (5 - day + 7) % 7;
  if (daysUntilFriday === 0) daysUntilFriday = 7;

  const friday = new Date(today);
  friday.setDate(today.getDate() + daysUntilFriday);
  const sunday = new Date(friday);
  sunday.setDate(friday.getDate() + 2);

  return {
    departure: formatLocalDate(friday),
    returnDate: formatLocalDate(sunday),
  };
}

function formatDuration(minutes) {
  if (!Number.isFinite(minutes)) return "Duration unknown";
  const hours = Math.floor(minutes / 60);
  const mins = minutes % 60;
  if (hours && mins) return `${hours}h ${mins}m`;
  if (hours) return `${hours}h`;
  return `${mins}m`;
}

function setStatus(message, tone = "") {
  statusEl.textContent = message;
  statusEl.dataset.tone = tone;
}

function resetSubmitButton() {
  submit.disabled = false;
  submit.textContent = defaultSubmitLabel;
}

function setSearchingButton() {
  submit.disabled = true;
  submit.textContent = "Searching...";
}

function markSearchInputsChanged() {
  if (!activeSearch || activeSearch.controller.signal.aborted) return;
  activeSearch.dirty = true;
  submit.disabled = false;
  submit.textContent = "New search";
  setStatus("Search settings changed. Start a new search when ready.");
}

function formPayload() {
  const data = new FormData(form);
  const originLabel = originInput.value.trim();
  return {
    origin: originCodeInput.value || originLabel,
    originLabel,
    departureDate: data.get("departureDate"),
    returnDate: data.get("returnDate"),
    maxStops: Number(data.get("maxStops")),
    maxDurationMinutes: Number(data.get("maxDurationMinutes")),
    maxPrice: Number(data.get("maxPrice")) || 0,
    outboundAfter: data.get("outboundAfter"),
    outboundBefore: data.get("outboundBefore"),
    returnAfter: data.get("returnAfter"),
    returnBefore: data.get("returnBefore"),
    includeDetails: true,
    detailLimit: Number(data.get("limit")),
    optionsPerDestination: Number(data.get("optionsPerDestination")),
    routeSource: "adsb",
    routeSourceLimit: 80,
    routeSourceDetailLimit: PRICED_ROUTE_CANDIDATES,
    sort: data.get("sort"),
    limit: Number(data.get("limit")),
  };
}

function saveSettings(payload) {
  localStorage.setItem(storageKey, JSON.stringify(payload));
}

function loadingMessages(payload) {
  const count = Math.max(1, Number(payload.detailLimit || payload.limit || 1));
  return [
    "Warming up the escape radar...",
    "Scanning the cheap edge of the map...",
    `Checking exact flight times for up to ${count} cities...`,
    "Still hunting; Google Flights can be slow here...",
  ];
}

function startFallbackProgress(payload, shouldUpdate = () => true) {
  const messages = loadingMessages(payload);
  let index = 0;
  if (shouldUpdate()) setStatus(messages[index]);
  return setInterval(() => {
    index = Math.min(index + 1, messages.length - 1);
    if (shouldUpdate()) setStatus(messages[index]);
  }, 9000);
}

async function readNdjson(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";

    for (const line of lines) {
      if (!line.trim()) continue;
      onEvent(JSON.parse(line));
    }
  }

  if (buffer.trim()) onEvent(JSON.parse(buffer));
}

function loadSettings() {
  const defaults = nextWeekend();
  const fallback = {
    origin: "Amsterdam",
    departureDate: defaults.departure,
    returnDate: defaults.returnDate,
    maxStops: 0,
    maxDurationMinutes: 0,
    maxPrice: 0,
    outboundAfter: "12:00",
    outboundBefore: "",
    returnAfter: "",
    returnBefore: "22:00",
    sort: "price",
    limit: 50,
    optionsPerDestination: 5,
  };

  let settings;
  try {
    settings = {
      ...fallback,
      ...JSON.parse(localStorage.getItem(storageKey) || "{}"),
    };
  } catch {
    return fallback;
  }

  // Keep remembered fields, but never restore dates that already lie in the past.
  const today = formatLocalDate(new Date());
  if (!settings.departureDate || settings.departureDate < today) {
    settings.departureDate = defaults.departure;
    settings.returnDate = defaults.returnDate;
  } else if (!settings.returnDate || settings.returnDate < today) {
    settings.returnDate = defaults.returnDate;
  }

  return settings;
}

function applySettings(settings) {
  const origin = settings.origin || "AMS";
  originInput.value = settings.originLabel || originDisplayNames[origin] || origin || "Amsterdam";
  originCodeInput.value = /^[A-Z0-9]{3}$/.test(origin) ? origin : "";
  document.querySelector("#departureDate").value = settings.departureDate || "";
  document.querySelector("#returnDate").value = settings.returnDate || "";
  document.querySelector("#maxStops").value = String(settings.maxStops ?? 0);
  document.querySelector("#maxDurationMinutes").value = String(
    settings.maxDurationMinutes ?? 0
  );
  document.querySelector("#maxPrice").value = settings.maxPrice || "";
  document.querySelector("#outboundAfter").value = settings.outboundAfter || "";
  document.querySelector("#outboundBefore").value = settings.outboundBefore || "";
  document.querySelector("#returnAfter").value = settings.returnAfter || "";
  document.querySelector("#returnBefore").value = settings.returnBefore || "";
  document.querySelector("#sort").value = settings.sort || "price";
  document.querySelector("#limit").value = String(settings.limit ?? 50);
  document.querySelector("#optionsPerDestination").value = String(
    settings.optionsPerDestination ?? 5
  );
}

function closeCustomSelects(except = null) {
  document.querySelectorAll(".custom-select").forEach((customSelect) => {
    if (customSelect === except) return;
    customSelect.classList.remove("is-open");
    customSelect.querySelector(".select-trigger")?.setAttribute("aria-expanded", "false");
    customSelect.querySelector(".select-menu").hidden = true;
  });
}

function enhanceSelects() {
  document.querySelectorAll("select").forEach((select) => {
    if (select.dataset.enhanced === "true") return;
    select.dataset.enhanced = "true";
    select.classList.add("native-select");

    const customSelect = document.createElement("div");
    customSelect.className = "custom-select";

    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.className = "select-trigger";
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.setAttribute("aria-expanded", "false");

    const value = document.createElement("span");
    value.className = "select-value";
    const arrow = document.createElement("span");
    arrow.className = "select-arrow";
    arrow.setAttribute("aria-hidden", "true");
    trigger.append(value, arrow);

    const menu = document.createElement("div");
    menu.className = "select-menu";
    menu.setAttribute("role", "listbox");
    menu.hidden = true;

    const options = Array.from(select.options).map((option) => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "select-option";
      item.dataset.value = option.value;
      item.setAttribute("role", "option");
      item.innerHTML = `<span>${option.textContent}</span><span aria-hidden="true">&#10003;</span>`;
      item.addEventListener("click", () => {
        select.value = option.value;
        select.dispatchEvent(new Event("input", { bubbles: true }));
        select.dispatchEvent(new Event("change", { bubbles: true }));
        closeCustomSelects();
        trigger.focus();
      });
      item.addEventListener("keydown", (event) => {
        const currentIndex = options.indexOf(item);
        if (event.key === "Escape") {
          event.preventDefault();
          closeCustomSelects();
          trigger.focus();
        } else if (event.key === "ArrowDown") {
          event.preventDefault();
          options[Math.min(currentIndex + 1, options.length - 1)].focus();
        } else if (event.key === "ArrowUp") {
          event.preventDefault();
          options[Math.max(currentIndex - 1, 0)].focus();
        }
      });
      menu.append(item);
      return item;
    });

    function update() {
      const selected = select.selectedOptions[0];
      value.textContent = selected?.textContent || "";
      options.forEach((item) => {
        const isSelected = item.dataset.value === select.value;
        item.classList.toggle("is-selected", isSelected);
        item.setAttribute("aria-selected", String(isSelected));
      });
    }

    function openMenu() {
      closeCustomSelects(customSelect);
      customSelect.classList.add("is-open");
      trigger.setAttribute("aria-expanded", "true");
      menu.hidden = false;
    }

    function toggleMenu() {
      if (customSelect.classList.contains("is-open")) {
        closeCustomSelects();
      } else {
        openMenu();
      }
    }

    trigger.addEventListener("click", toggleMenu);
    trigger.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        openMenu();
        const selectedIndex = Math.max(
          0,
          options.findIndex((item) => item.dataset.value === select.value)
        );
        options[selectedIndex].focus();
      } else if (event.key === "Escape") {
        closeCustomSelects();
      }
    });

    select.addEventListener("change", update);
    customSelect.append(trigger, menu);
    select.after(customSelect);
    update();
  });
}

let originSuggestions = [];
let activeOriginSuggestion = -1;
let originRequestId = 0;

function closeOriginSuggestions() {
  originSuggestionsEl.hidden = true;
  originInput.setAttribute("aria-expanded", "false");
  activeOriginSuggestion = -1;
}

function setActiveOriginSuggestion(index) {
  activeOriginSuggestion = index;
  originSuggestionsEl.querySelectorAll(".autocomplete-option").forEach((option, optionIndex) => {
    const active = optionIndex === activeOriginSuggestion;
    option.classList.toggle("is-active", active);
    option.setAttribute("aria-selected", String(active));
  });
}

function chooseOriginSuggestion(suggestion) {
  originInput.value = suggestion.label;
  originCodeInput.value = suggestion.code;
  closeOriginSuggestions();
  saveSettings(formPayload());
  markSearchInputsChanged();
  originInput.focus();
}

function renderOriginSuggestions(suggestions) {
  originSuggestions = suggestions;
  originSuggestionsEl.replaceChildren();

  if (!suggestions.length) {
    const empty = document.createElement("div");
    empty.className = "autocomplete-empty";
    empty.textContent = "No airport found. A 3-letter IATA code still works.";
    originSuggestionsEl.append(empty);
    originSuggestionsEl.hidden = false;
    originInput.setAttribute("aria-expanded", "true");
    return;
  }

  suggestions.forEach((suggestion, index) => {
    const option = document.createElement("button");
    option.type = "button";
    option.className = "autocomplete-option";
    option.setAttribute("role", "option");
    option.setAttribute("aria-selected", "false");
    const label = document.createElement("strong");
    label.textContent = suggestion.label;
    const detail = document.createElement("span");
    detail.textContent = suggestion.detail || suggestion.code;
    option.append(label, detail);
    option.addEventListener("mousedown", (event) => event.preventDefault());
    option.addEventListener("click", () => chooseOriginSuggestion(suggestion));
    option.addEventListener("mouseenter", () => setActiveOriginSuggestion(index));
    originSuggestionsEl.append(option);
  });

  originSuggestionsEl.hidden = false;
  originInput.setAttribute("aria-expanded", "true");
  setActiveOriginSuggestion(-1);
}

async function fetchOriginSuggestions(query) {
  const requestId = ++originRequestId;
  const response = await fetch(`/api/origins?q=${encodeURIComponent(query)}`);
  if (!response.ok || requestId !== originRequestId) return;
  const payload = await response.json();
  if (requestId !== originRequestId) return;
  renderOriginSuggestions(payload.suggestions || []);
}

function enhanceOriginAutocomplete() {
  originInput.addEventListener("focus", () => {
    fetchOriginSuggestions(originInput.value);
  });
  originInput.addEventListener("input", () => {
    originCodeInput.value = "";
    fetchOriginSuggestions(originInput.value);
  });
  originInput.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (originSuggestionsEl.hidden) {
        fetchOriginSuggestions(originInput.value);
        return;
      }
      setActiveOriginSuggestion(
        Math.min(activeOriginSuggestion + 1, originSuggestions.length - 1)
      );
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActiveOriginSuggestion(Math.max(activeOriginSuggestion - 1, 0));
    } else if (event.key === "Enter" && !originSuggestionsEl.hidden && activeOriginSuggestion >= 0) {
      event.preventDefault();
      chooseOriginSuggestion(originSuggestions[activeOriginSuggestion]);
    } else if (event.key === "Escape") {
      closeOriginSuggestions();
    }
  });
}

document.addEventListener("click", (event) => {
  if (!event.target.closest(".custom-select")) {
    closeCustomSelects();
  }
  if (!event.target.closest("#origin-autocomplete")) {
    closeOriginSuggestions();
  }
});

function stripHtml(raw) {
  return raw.replace(/<br>/g, " ").replace(/<[^>]+>/g, "");
}

function markerHtml(result) {
  const price = Math.round(result.detail_price || result.price);
  const airlines = formatAirlines(result);
  return `
    <strong>${result.destination}</strong><br>
    ${result.currency} ${price}<br>
    ${airlines ? `${airlines}<br>` : ""}
    Out ${result.outbound_departure_time || "?"} -> ${result.outbound_arrival_time || "?"}<br>
    Back ${result.return_departure_time || "?"} -> ${result.return_arrival_time || "?"}<br>
    ${result.detail_stops || result.stops || ""}
  `;
}

function formatAirlines(result) {
  const names = [
    ...(result.outbound_airlines || []),
    ...(result.return_airlines || []),
  ].filter(Boolean);
  return [...new Set(names)].join(" / ");
}

function payloadWithPartialResult(payload, partialResult) {
  const existing = payload.results || [];
  const key = `${partialResult.destination}:${partialResult.option_number || 1}:${partialResult.destination_airport_code || partialResult.destination_code}:${partialResult.return_airport_code || ""}`;
  const withoutDuplicate = existing.filter((result) => {
    const resultKey = `${result.destination}:${result.option_number || 1}:${result.destination_airport_code || result.destination_code}:${result.return_airport_code || ""}`;
    return resultKey !== key;
  });

  return {
    ...payload,
    result_count: withoutDuplicate.length + 1,
    results: [...withoutDuplicate, partialResult],
  };
}

let map;
let mapMarkers = [];

function initMap() {
  if (map || !window.maplibregl) return;

  map = new maplibregl.Map({
    container: mapEl,
    style: {
      version: 8,
      sources: {
        osm: {
          type: "raster",
          tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
          tileSize: 256,
          attribution: "© OpenStreetMap contributors",
        },
      },
      layers: [{ id: "osm", type: "raster", source: "osm" }],
    },
    center: [4.7639, 52.3086],
    zoom: 4,
    attributionControl: false,
  });
  map.addControl(new maplibregl.AttributionControl({ compact: true }), "bottom-right");
}

function clearMapMarkers() {
  mapMarkers.forEach((marker) => marker.remove());
  mapMarkers = [];
}

function addMapMarker({ lng, lat, className, html, popup, label }) {
  const element = document.createElement("div");
  element.className = `map-pin ${className}`;
  element.innerHTML = html;
  element.title = label || stripHtml(popup);
  element.setAttribute("role", "button");
  element.setAttribute("aria-label", label || stripHtml(popup));
  element.tabIndex = 0;
  const marker = new maplibregl.Marker({ element })
    .setLngLat([lng, lat])
    .setPopup(new maplibregl.Popup({ offset: 18 }).setHTML(popup))
    .addTo(map);
  element.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      marker.togglePopup();
    }
  });
  mapMarkers.push(marker);
}

function setLineLayer(origin, destinations) {
  if (!map.getSource("routes")) {
    map.addSource("routes", {
      type: "geojson",
      data: { type: "FeatureCollection", features: [] },
    });
    map.addLayer({
      id: "routes",
      type: "line",
      source: "routes",
      paint: {
        "line-color": "#ff5c39",
        "line-width": 2.4,
        "line-opacity": 0.72,
      },
    });
  }

  const features = origin
    ? destinations.map((result) => ({
        type: "Feature",
        geometry: {
          type: "LineString",
          coordinates: [
            [origin.lng, origin.lat],
            [result.coordinates.lng, result.coordinates.lat],
          ],
        },
      }))
    : [];

  map.getSource("routes").setData({ type: "FeatureCollection", features });
}

function resultPrice(result) {
  return Math.round(result.detail_price || result.price);
}

function cheapestPerCity(results) {
  const cheapest = new Map();
  results.forEach((result) => {
    const key = result.destination;
    const current = cheapest.get(key);
    if (!current || resultPrice(result) < resultPrice(current)) {
      cheapest.set(key, result);
    }
  });
  return [...cheapest.values()];
}

function renderMap(payload) {
  initMap();
  if (!map) {
    mapEl.innerHTML = '<div class="map-empty">Map could not load.</div>';
    return;
  }

  const draw = () => {
    clearMapMarkers();
    const origin = payload.origin_coordinates;
    const destinations = cheapestPerCity(
      (payload.results || []).filter((result) => result.coordinates)
    );
    setLineLayer(origin, destinations);

    const bounds = new maplibregl.LngLatBounds();

    if (origin) {
      addMapMarker({
        lng: origin.lng,
        lat: origin.lat,
        className: "origin",
        html: "",
        popup: `<strong>${payload.origin}</strong><br>${origin.name}`,
        label: `${payload.origin} origin`,
      });
      bounds.extend([origin.lng, origin.lat]);
    }

    destinations.forEach((result) => {
      const price = Math.round(result.detail_price || result.price);
      addMapMarker({
        lng: result.coordinates.lng,
        lat: result.coordinates.lat,
        className: "destination",
        html: `<span>${result.currency} ${price}</span>`,
        popup: markerHtml(result),
        label: `${result.destination}, ${result.currency} ${price}`,
      });
      bounds.extend([result.coordinates.lng, result.coordinates.lat]);
    });

    if (!bounds.isEmpty()) {
      map.fitBounds(bounds, { padding: 46, maxZoom: 6, duration: 0 });
    }
    map.resize();
  };

  if (map.loaded()) draw();
  else map.once("load", draw);
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[char]);
}

function destinationKey(name) {
  return String(name || "").toLowerCase().replace(/[^a-z]/g, "");
}

// Route-table candidates without a priced result, with their queue position.
function unpricedCandidates(payload) {
  if (!payload.candidates) return [];
  const pricedNames = new Set();
  const pricedCodes = new Set();
  (payload.results || []).forEach((result) => {
    pricedNames.add(destinationKey(result.destination));
    [result.destination_airport_code, result.return_airport_code]
      .filter(Boolean)
      .forEach((code) => pricedCodes.add(code));
  });
  return payload.candidates
    .map((candidate, index) => ({ ...candidate, index }))
    .filter((candidate) => {
      if (pricedNames.has(destinationKey(candidate.destination))) return false;
      const codes = String(candidate.destination_code || "").split("/");
      return !codes.some((code) => pricedCodes.has(code));
    });
}

function googleFlightsSearchUrl(payload, candidate) {
  const code = String(candidate.destination_code || "").split("/")[0];
  const query = `Flights from ${payload.origin} to ${code} on ${payload.departure_date} through ${payload.return_date}`;
  return `https://www.google.com/travel/flights?q=${encodeURIComponent(query)}`;
}

function renderMoreRoutes(payload, candidates) {
  if (!candidates.length) {
    moreRoutes.hidden = true;
    moreRoutes.innerHTML = "";
    return;
  }
  const originLabel = escapeHtml(payload.origin_label || payload.origin);
  const links = candidates
    .map(
      (candidate) => `<a href="${googleFlightsSearchUrl(payload, candidate)}" target="_blank" rel="noreferrer">${escapeHtml(candidate.destination)}</a>`
    )
    .join("");
  moreRoutes.hidden = false;
  moreRoutes.innerHTML = `
    <h3>More direct routes from ${originLabel}</h3>
    <p>Flown in the last four weeks, but not on this board: no fare fits your window, or we did not check it. Open one to look it up.</p>
    <div class="route-links">${links}</div>
  `;
}

function pendingCard(candidate) {
  const card = document.createElement("article");
  card.className = "result pending";
  const airlines = (candidate.airlines || []).slice(0, 3).join(" / ");
  const weekly = candidate.weekly_flights
    ? `~${Math.round(candidate.weekly_flights)} flights a week`
    : "";
  card.innerHTML = `
    <div>
      <h3>${escapeHtml(candidate.destination)}</h3>
      <p class="price pending-price">Checking price…</p>
    </div>
    <div class="times">
      ${airlines ? `<span>${escapeHtml(airlines)}</span>` : ""}
      ${weekly ? `<span>${weekly}</span>` : ""}
    </div>
    <div class="meta">
      <span>${escapeHtml(String(candidate.destination_code || "").split("/").join(" / "))}</span>
      <span>Direct</span>
      ${candidate.duration_minutes ? `<span>≈ ${formatDuration(candidate.duration_minutes)}</span>` : ""}
    </div>
  `;
  return card;
}

function renderResults(payload) {
  const results = payload.results || [];
  const unpriced = unpricedCandidates(payload);
  const pending = payload.loading
    ? unpriced.filter((candidate) => candidate.index < PRICED_ROUTE_CANDIDATES)
    : [];
  renderMoreRoutes(
    payload,
    payload.loading ? unpriced.filter((candidate) => candidate.index >= PRICED_ROUTE_CANDIDATES) : unpriced
  );
  grid.classList.toggle("empty", results.length === 0 && pending.length === 0);
  grid.innerHTML = "";

  const originLabel = payload.origin_label || payload.origin;
  eyebrow.textContent = `${originLabel} · ${payload.departure_date} to ${payload.return_date}`;
  title.textContent = payload.loading
    ? `Hunting exits${results.length ? ` (${results.length} found)` : ""}${pending.length ? ` · ${pending.length} routes to check` : ""}`
    : `${results.length} escape routes`;
  sourceLink.hidden = !payload.url;
  sourceLink.href = payload.url || "#";
  renderMap(payload);

  if (!results.length && payload.loading && !pending.length) {
    grid.innerHTML = "<p>Waiting for the first city that fits the window...</p>";
    return;
  }

  if (!results.length && !pending.length) {
    grid.innerHTML = "<p>No clean escape found. Try more stops, more results, or a wider time window.</p>";
    return;
  }

  const fragment = document.createDocumentFragment();
  results.forEach((result) => {
    const airportCode = result.destination_airport_code || result.coordinates?.code || "No airport";
    const returnAirport =
      result.return_airport_code && result.return_airport_code !== airportCode
        ? ` / ${result.return_airport_code}`
        : "";
    const optionSuffix =
      result.option_number && result.option_number > 1
        ? ` option ${result.option_number}`
        : "";
    const airlines = formatAirlines(result);
    const card = document.createElement("article");
    card.className = "result";
    card.innerHTML = `
      <div>
        <h3>${result.destination}${optionSuffix}</h3>
        <p class="price">${result.currency} ${Math.round(result.detail_price || result.price)}</p>
      </div>
      <div class="times">
        ${airlines ? `<span>${airlines}</span>` : ""}
        <span>Out ${result.outbound_departure_time || "?"} -> ${result.outbound_arrival_time || "?"}</span>
        <span>Back ${result.return_departure_time || "?"} -> ${result.return_arrival_time || "?"}</span>
      </div>
      <div class="meta">
        <span>${airportCode}${returnAirport}</span>
        <span>${result.detail_stops || result.stops || "Stops unknown"}</span>
        <span>Out ${formatDuration(result.outbound_duration_minutes || result.duration_minutes)}</span>
        ${
          result.return_duration_minutes
            ? `<span>Back ${formatDuration(result.return_duration_minutes)}</span>`
            : ""
        }
      </div>
      ${
        result.return_booking_url
          ? `<div class="booking-row">
              <a class="booking" href="${result.booking_url}" target="_blank" rel="noreferrer">Open out</a>
              <a class="booking" href="${result.return_booking_url}" target="_blank" rel="noreferrer">Open back</a>
            </div>`
          : result.booking_url
            ? `<a class="booking" href="${result.booking_url}" target="_blank" rel="noreferrer">Open flights</a>`
            : ""
      }
    `;
    fragment.append(card);
  });
  pending.forEach((candidate) => fragment.append(pendingCard(candidate)));
  grid.append(fragment);
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (activeSearch && !activeSearch.controller.signal.aborted) {
    activeSearch.controller.abort();
  }

  const controller = new AbortController();
  const search = {
    id: ++nextSearchId,
    controller,
    dirty: false,
  };
  activeSearch = search;

  const payload = formPayload();
  saveSettings(payload);

  setSearchingButton();
  const partialPayload = {
    origin: payload.origin,
    origin_label: payload.originLabel,
    departure_date: payload.departureDate,
    return_date: payload.returnDate,
    url: "",
    loading: true,
    results: [],
  };
  renderResults(partialPayload);
  const fallbackTimer = startFallbackProgress(
    payload,
    () => activeSearch?.id === search.id && !search.dirty
  );

  try {
    let finalPayload;
    const response = await fetch("/api/search-stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });

    if (!response.ok) {
      const result = await response.json();
      throw new Error(result.error || "Search failed.");
    }

    await readNdjson(response, (event) => {
      if (activeSearch?.id !== search.id) return;
      if (event.type === "progress") {
        if (!search.dirty) setStatus(event.message);
      } else if (event.type === "candidates") {
        partialPayload.candidates = event.candidates || [];
        renderResults(partialPayload);
      } else if (event.type === "partial-result") {
        partialPayload.results = payloadWithPartialResult(partialPayload, event.result).results;
        partialPayload.result_count = partialPayload.results.length;
        renderResults(partialPayload);
      } else if (event.type === "result") {
        finalPayload = event.payload;
      } else if (event.type === "error") {
        throw new Error(event.error || "Search failed.");
      }
    });

    if (!finalPayload) throw new Error("Search finished without results.");
    finalPayload.candidates = partialPayload.candidates;

    renderResults(finalPayload);
    setStatus("Board loaded.");
  } catch (error) {
    if (error.name === "AbortError" || activeSearch?.id !== search.id) return;
    setStatus(error.message, "error");
  } finally {
    clearInterval(fallbackTimer);
    if (activeSearch?.id === search.id) {
      activeSearch = null;
      resetSubmitButton();
    }
  }
});

applySettings(loadSettings());
enhanceSelects();
enhanceOriginAutocomplete();

function syncDateConstraints() {
  const departure = document.querySelector("#departureDate");
  const returnDate = document.querySelector("#returnDate");
  returnDate.min = departure.value || "";
  if (departure.value && (!returnDate.value || returnDate.value < departure.value)) {
    returnDate.value = departure.value;
  }
}

document.querySelector("#departureDate").addEventListener("change", syncDateConstraints);

function persistCurrentSettings() {
  syncDateConstraints();
  saveSettings(formPayload());
  markSearchInputsChanged();
}

syncDateConstraints();
form.addEventListener("change", persistCurrentSettings);
form.addEventListener("input", persistCurrentSettings);

// Times and secondary filters sit in a fold-out; its summary line keeps the
// active values visible while it is closed. Open by default on wide screens.
const moreFilters = document.querySelector("#more-filters");
const filterSummary = document.querySelector("#filter-summary");

function timeRange(after, before) {
  if (after && before) return `${after}–${before}`;
  if (after) return `after ${after}`;
  if (before) return `before ${before}`;
  return "any time";
}

function updateFilterSummary() {
  const value = (id) => document.querySelector(id).value;
  const parts = [
    `Out ${timeRange(value("#outboundAfter"), value("#outboundBefore"))}`,
    `back ${timeRange(value("#returnAfter"), value("#returnBefore"))}`,
    Number(value("#maxPrice")) > 0 ? `max €${value("#maxPrice")}` : "any price",
  ];
  filterSummary.textContent = parts.join(" · ");
}

if (window.matchMedia("(min-width: 821px)").matches) moreFilters.open = true;
updateFilterSummary();
form.addEventListener("change", updateFilterSummary);
form.addEventListener("input", updateFilterSummary);
