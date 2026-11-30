#!/usr/bin/env python3
"""Poll adsb.lol v2 API for Allegiant Air fleet hex codes and append rich JSONL telemetry."""

import argparse
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API_BASE = "https://api.adsb.lol/v2/hex/"
USER_AGENT = "allegiant-adsb-tracker/1.1 (research PoC)"
REGISTRY_PATH = Path("fleet_registry.csv")
OUTPUT_DIR = Path("data/raw")
BATCH_SIZE = 100  # Keeps URL under HTTP length limits & matches routeset 100-plane max
POLL_STATUSES = {"ACTIVE", "PARKED", "ON_ORDER"}


def load_tracked_fleet(path: Path) -> dict[str, dict]:
    """Return {icao_hex_lower: metadata} for all tracked aircraft in fleet_registry.csv."""
    fleet: dict[str, dict] = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            status = row.get("status", "ACTIVE").strip().upper()
            if status not in POLL_STATUSES:
                continue
            hex_code = row["icao_hex"].strip().lower()
            if not hex_code:
                continue
            seat_raw = (row.get("seat_count") or "").strip()
            fleet[hex_code] = {
                "registration": (row.get("registration") or "").strip(),
                "fleet_number": (row.get("fleet_number") or "").strip() or None,
                "aircraft_type": (row.get("aircraft_type") or "").strip(),
                "sub_type": (row.get("sub_type") or "").strip() or None,
                "seat_config": (row.get("seat_config") or "").strip() or None,
                "seat_count": int(seat_raw) if seat_raw else None,
                "status": status,
            }
    return fleet


def fetch_batch(hex_codes: list[str], api_key: str | None) -> tuple[list[dict], float | None]:
    """Query adsb.lol for a comma-separated batch of ICAO hex codes.

    Returns (aircraft_list, api_now_epoch).
    """
    url = API_BASE + ",".join(hex_codes)
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    if api_key:
        headers["x-api-key"] = api_key

    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            return payload.get("ac", []), payload.get("now")
    except urllib.error.HTTPError as e:
        if e.code == 429:
            retry_after = e.headers.get("Retry-After", "unknown")
            print(f"[WARN] Rate limited (429). Retry-After: {retry_after}", file=sys.stderr)
        else:
            print(f"[ERROR] HTTP {e.code} for batch: {e.reason}", file=sys.stderr)
        return [], None
    except Exception as e:
        print(f"[ERROR] Request failed: {e}", file=sys.stderr)
        return [], None


ROUTESET_URLS = (
    "https://api.adsb.lol/api/0/routeset",
    "https://adsb.im/api/0/routeset",
)


def fetch_routes(aircraft_list: list[dict], api_key: str | None) -> dict[str, dict]:
    """Batch-resolve origin/destination routes via adsb.lol / adsb.im routeset (best-effort)."""
    planes_by_cs: dict[str, dict] = {}
    for ac in aircraft_list:
        callsign = (ac.get("flight") or "").strip()
        lat = ac.get("lat")
        lon = ac.get("lon")
        if callsign and lat is not None and lon is not None and callsign not in planes_by_cs:
            planes_by_cs[callsign] = {
                "callsign": callsign,
                "lat": float(lat),
                "lng": float(lon),
            }

    if not planes_by_cs:
        return {}

    planes = list(planes_by_cs.values())
    for endpoint in ROUTESET_URLS:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if api_key and "adsb.lol" in endpoint:
            headers["x-api-key"] = api_key

        routes: dict[str, dict] = {}
        for i in range(0, len(planes), BATCH_SIZE):
            chunk = planes[i : i + BATCH_SIZE]
            body = json.dumps({"planes": chunk}).encode("utf-8")
            req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    items = json.loads(resp.read().decode("utf-8"))
                    if isinstance(items, list):
                        for item in items:
                            cs = (item.get("callsign") or "").strip()
                            if cs and item.get("airport_codes") not in (None, "", "unknown"):
                                routes[cs] = item
            except Exception as e:
                print(f"[WARN] Routeset lookup failed on {endpoint}: {e}", file=sys.stderr)
            if i + BATCH_SIZE < len(planes):
                time.sleep(0.5)

        if routes:
            return routes

    return {}


def build_record(
    ac: dict,
    ts_utc: str,
    api_now: float | None,
    fleet: dict[str, dict],
    routes: dict[str, dict],
) -> dict:
    """Preserve all raw adsb.lol telemetry fields and attach normalized/fleet/route metadata."""
    hex_code = str(ac.get("hex", "")).strip().lower()
    alt_baro = ac.get("alt_baro")
    on_ground = alt_baro == "ground"
    callsign = (ac.get("flight") or "").strip()
    meta = fleet.get(hex_code, {})

    # Start with every raw field returned by adsb.lol so no telemetry is lost.
    # Preserve raw ADS-B source type (e.g. adsb_icao, mlat) before setting aircraft type.
    record: dict = dict(ac)
    if "type" in ac:
        record["source_type"] = ac["type"]

    # Standardize key top-level fields (backwards-compatible with earlier JSONL schema)
    record.update(
        {
            "ts_utc": ts_utc,
            "api_now": api_now,
            "hex": hex_code,
            "reg": ac.get("r") or meta.get("registration"),
            "fleet_number": meta.get("fleet_number"),
            "type": ac.get("t") or meta.get("aircraft_type"),
            "sub_type": meta.get("sub_type"),
            "seats": meta.get("seat_count"),
            "seat_config": meta.get("seat_config"),
            "fleet_status": meta.get("status"),
            "callsign": callsign,
            "alt_baro": 0 if on_ground else alt_baro,
            "on_ground": on_ground,
        }
    )
    if on_ground:
        record["alt_baro_raw"] = alt_baro

    route = routes.get(callsign) if callsign else None
    if route:
        airports = [
            {
                "icao": ap.get("icao"),
                "iata": ap.get("iata"),
                "name": ap.get("name"),
                "lat": ap.get("lat"),
                "lon": ap.get("lon"),
            }
            for ap in route.get("_airports") or []
        ]
        record["route_codes"] = route.get("airport_codes")
        if route.get("_airport_codes_iata"):
            record["route_iata"] = route.get("_airport_codes_iata")
        record["route_plausible"] = route.get("plausible")
        if airports:
            record["route_airports"] = airports

    return record


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Print results without writing to disk")
    parser.add_argument("--no-routes", action="store_true", help="Skip adsb.lol routeset enrichment")
    args = parser.parse_args()

    if not REGISTRY_PATH.exists():
        sys.exit(f"Missing {REGISTRY_PATH}. Create it before running.")

    fleet = load_tracked_fleet(REGISTRY_PATH)
    hex_list = list(fleet.keys())
    api_key = os.getenv("ADSB_LOL_API_KEY") or None

    now = datetime.now(timezone.utc)
    ts_utc = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    raw_aircraft: list[tuple[dict, float | None]] = []

    for i in range(0, len(hex_list), BATCH_SIZE):
        batch = hex_list[i : i + BATCH_SIZE]
        aircraft_list, api_now = fetch_batch(batch, api_key)
        for ac in aircraft_list:
            raw_aircraft.append((ac, api_now))
        if i + BATCH_SIZE < len(hex_list):
            time.sleep(1)

    routes: dict[str, dict] = {}
    if raw_aircraft and not args.no_routes:
        routes = fetch_routes([ac for ac, _ in raw_aircraft], api_key)

    records = [
        build_record(ac, ts_utc, api_now, fleet, routes)
        for ac, api_now in raw_aircraft
    ]

    if args.dry_run:
        print(f"Fetched {len(records)} active aircraft out of {len(hex_list)} tracked at {ts_utc}:")
        for r in records[:10]:
            print(json.dumps(r))
        return

    if not records:
        print(f"[INFO] 0 aircraft returned at {ts_utc}; nothing written.")
        return

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out_file = OUTPUT_DIR / f"{now.strftime('%Y-%m-%d')}.jsonl"
    with out_file.open("a", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, separators=(",", ":")) + "\n")

    print(
        f"[OK] Appended {len(records)} records ({len(routes)} routes resolved) to {out_file}"
    )


if __name__ == "__main__":
    main()
