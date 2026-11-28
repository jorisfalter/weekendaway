#!/usr/bin/env bash
# Nightly ADS-B route table for Flights for Flaneurs.
#
# For every day in the rolling window that has no per-day file yet:
# stream the adsb.lol globe_history release (~3.6 GB) straight into tar,
# keep only traces/, build the per-day route file, delete the raw data.
# Then merge the window into $DATA/routes.json.
#
# Usage: adsb-routes-nightly.sh [YYYY-MM-DD ...]   (default: the last $WINDOW days)
# Docs:  experiments/google-flights-anywhere/docs/strategy-open-route-engine.md
set -euo pipefail

APP=${APP:-/opt/apps/flightsforflaneurs}
DATA=${DATA:-$APP/data/adsb}
WINDOW=${WINDOW:-28}
WORKERS=${WORKERS:-2}
BUILDER=$APP/experiments/google-flights-anywhere/route_sources/adsb_routes.py
STANDING=$DATA/standing-data

mkdir -p "$DATA/days" "$DATA/tmp"
exec 9>"$DATA/.lock"
flock -n 9 || { echo "$(date -u +%FT%TZ) another run is active"; exit 0; }

log() { echo "$(date -u +%FT%TZ) $*"; }

if [ -d "$STANDING/.git" ]; then
  git -C "$STANDING" pull -q --ff-only || log "standing-data pull failed, using existing copy"
else
  git clone -q --depth 1 https://github.com/vradarserver/standing-data.git "$STANDING"
fi

if [ $# -gt 0 ]; then
  dates=("$@")
else
  dates=()
  for i in $(seq "$WINDOW" -1 1); do dates+=("$(date -u -d "-$i day" +%F)"); done
fi

# One API call per year lists the release tags we need (unauthenticated limit: 60/h).
declare -A release_urls=()
for year in $(printf '%s\n' "${dates[@]}" | cut -c1-4 | sort -u); do
  while IFS=$'\t' read -r day urls; do
    release_urls[$day]=$urls
  done < <(
    for page in 1 2; do
      curl -fsS "https://api.github.com/repos/adsblol/globe_history_$year/releases?per_page=100&page=$page" || echo '[]'
    done | python3 -I -c '
import json, re, sys
decoder, text, pos, found = json.JSONDecoder(), sys.stdin.read(), 0, {}
while pos < len(text):
    while pos < len(text) and text[pos].isspace():
        pos += 1
    if pos >= len(text):
        break
    releases, pos = decoder.raw_decode(text, pos)
    for rel in releases if isinstance(releases, list) else []:
        m = re.match(r"v(\d{4})\.(\d\d)\.(\d\d)-planes-readsb-prod-\d+$", rel.get("tag_name", ""))
        if not m:
            continue
        urls = sorted(a["browser_download_url"] for a in rel.get("assets", []) if ".tar" in a["name"])
        if urls:
            found.setdefault("-".join(m.groups()), urls)
for day, urls in found.items():
    print(day + "\t" + " ".join(urls))
'
  )
done

build_day() {
  local day=$1 out=$DATA/days/$1.json.gz
  local urls=${release_urls[$day]:-}
  if [ -z "$urls" ]; then log "$day: no release yet"; return 0; fi
  rm -rf "$DATA/tmp" && mkdir -p "$DATA/tmp"
  log "$day: downloading and extracting"
  # shellcheck disable=SC2086
  if ! (for url in $urls; do curl -fsSL --retry 3 "$url" || exit 1; done) \
      | tar -x -C "$DATA/tmp" --wildcards './traces/*'; then
    log "$day: download or extract failed"; rm -rf "$DATA/tmp"; return 1
  fi
  log "$day: building routes"
  if ! nice -n 10 ionice -c3 python3 -I "$BUILDER" build-day \
      --traces "$DATA/tmp/traces" --standing-data "$STANDING" \
      --date "$day" --output "$out" --workers "$WORKERS"; then
    log "$day: build failed"; rm -rf "$DATA/tmp"; return 1
  fi
  rm -rf "$DATA/tmp"
}

failed=0
for day in "${dates[@]}"; do
  [ -f "$DATA/days/$day.json.gz" ] && continue
  build_day "$day" || failed=1
done

# Keep a week of slack beyond the window, drop older day files.
find "$DATA/days" -name '*.json.gz' -mtime +$((WINDOW + 7)) -delete

nice -n 10 python3 -I "$BUILDER" merge --days-dir "$DATA/days" \
  --standing-data "$STANDING" --output "$DATA/routes.json" --window "$WINDOW"
log "done (failed=$failed)"
exit "$failed"
