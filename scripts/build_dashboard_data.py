#!/usr/bin/env python3
"""Aggregate fleet_registry.csv and data/raw/*.jsonl into docs/data/summary.json for GitHub Pages."""

import csv
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

REGISTRY_PATH = Path("fleet_registry.csv")
RAW_DIR = Path("data/raw")
OUT_PATH = Path("docs/data/summary.json")
POLL_STATUSES = {"ACTIVE", "PARKED", "ON_ORDER"}


def load_fleet(path: Path) -> tuple[list[dict], dict[str, dict]]:
    rows: list[dict] = []
    by_hex: dict[str, dict] = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            status = (row.get("status") or "ACTIVE").strip().upper()
            hex_code = (row.get("icao_hex") or "").strip().lower()
            if not hex_code:
                continue
            seat_raw = (row.get("seat_count") or "").strip()
            entry = {
                "icao_hex": hex_code,
                "registration": (row.get("registration") or "").strip(),
                "fleet_number": (row.get("fleet_number") or "").strip(),
                "aircraft_type": (row.get("aircraft_type") or "").strip(),
                "sub_type": (row.get("sub_type") or "").strip(),
                "seat_config": (row.get("seat_config") or "").strip(),
                "seat_count": int(seat_raw) if seat_raw else None,
                "status": status,
                "delivered": (row.get("delivered") or "").strip(),
                "build_year": (row.get("build_year") or "").strip(),
                "owner": (row.get("owner") or "").strip(),
                "leased": (row.get("leased") or "").strip().lower() == "true",
                "remarks": (row.get("remarks") or "").strip(),
            }
            by_hex[hex_code] = entry
            if status in POLL_STATUSES:
                rows.append(entry)
    return rows, by_hex


def parse_ts(ts_str: str) -> datetime | None:
    if not ts_str:
        return None
    try:
        return datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    except ValueError:
        return None


def compact_ping(p: dict, day: str) -> dict:
    return {
        "ts_utc": p.get("ts_utc"),
        "day": day,
        "hex": (p.get("hex") or "").lower(),
        "reg": p.get("reg") or p.get("r"),
        "fleet_number": p.get("fleet_number"),
        "type": p.get("type") or p.get("t"),
        "sub_type": p.get("sub_type"),
        "seats": p.get("seats"),
        "seat_config": p.get("seat_config"),
        "callsign": (p.get("callsign") or p.get("flight") or "").strip(),
        "lat": p.get("lat"),
        "lon": p.get("lon"),
        "alt_baro": p.get("alt_baro"),
        "alt_geom": p.get("alt_geom"),
        "baro_rate": p.get("baro_rate"),
        "gs": p.get("gs"),
        "track": p.get("track"),
        "squawk": p.get("squawk"),
        "on_ground": bool(p.get("on_ground")),
        "route_codes": p.get("route_codes"),
        "route_iata": p.get("route_iata"),
        "route_plausible": p.get("route_plausible"),
        "route_airports": p.get("route_airports"),
    }


def main() -> None:
    tracked_fleet, fleet_by_hex = load_fleet(REGISTRY_PATH)

    all_pings: list[dict] = []
    if RAW_DIR.exists():
        for jsonl_file in sorted(RAW_DIR.glob("*.jsonl")):
            day = jsonl_file.stem
            with jsonl_file.open(encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        raw = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    all_pings.append(compact_ping(raw, day))

    # Sort chronologically
    all_pings.sort(key=lambda r: r.get("ts_utc") or "")

    # Group by poll timestamp and day
    by_day: dict[str, list[dict]] = defaultdict(list)
    by_poll: dict[str, list[dict]] = defaultdict(list)
    last_seen_by_hex: dict[str, dict] = {}
    ping_count_by_hex: Counter[str] = Counter()

    for p in all_pings:
        day = p["day"]
        ts = p.get("ts_utc") or ""
        h = p["hex"]
        by_day[day].append(p)
        if ts:
            by_poll[ts].append(p)
        if h:
            ping_count_by_hex[h] += 1
            last_seen_by_hex[h] = p

    latest_poll_ts = max(by_poll.keys()) if by_poll else None
    latest_snapshot = by_poll[latest_poll_ts] if latest_poll_ts else []
    latest_day = latest_poll_ts[:10] if latest_poll_ts else None

    # Build 24h flight trails relative to latest poll
    recent_tracks: dict[str, list[list]] = {}
    if latest_poll_ts:
        latest_dt = parse_ts(latest_poll_ts)
        if latest_dt:
            cutoff = latest_dt - timedelta(hours=24)
            tracks_map: dict[str, list[list]] = defaultdict(list)
            for p in all_pings:
                dt = parse_ts(p.get("ts_utc") or "")
                if dt and dt >= cutoff and p.get("lat") is not None and p.get("lon") is not None:
                    tracks_map[p["hex"]].append(
                        [round(float(p["lat"]), 4), round(float(p["lon"]), 4), p.get("ts_utc"), p.get("callsign")]
                    )
            # Only keep trails with 2+ points
            recent_tracks = {h: pts for h, pts in tracks_map.items() if len(pts) >= 2}

    # Daily summary stats
    daily_stats: list[dict] = []
    for day in sorted(by_day.keys()):
        day_pings = by_day[day]
        day_polls: dict[str, list[dict]] = defaultdict(list)
        for p in day_pings:
            day_polls[p.get("ts_utc") or ""].append(p)

        airborne = [p for p in day_pings if not p["on_ground"] and isinstance(p.get("alt_baro"), (int, float)) and p["alt_baro"] > 0]
        max_conc = max(
            (sum(1 for x in pts if not x["on_ground"]) for pts in day_polls.values()),
            default=0,
        )
        max_total = max((len(pts) for pts in day_polls.values()), default=0)
        by_type = Counter(p.get("type") or "UNK" for p in day_pings)
        daily_stats.append(
            {
                "date": day,
                "polls": len(day_polls),
                "pings": len(day_pings),
                "unique_tails": len({p["hex"] for p in day_pings if p["hex"]}),
                "airborne_pings": len(airborne),
                "max_concurrent_airborne": max_conc,
                "max_concurrent_total": max_total,
                "avg_cruise_alt": round(sum(p["alt_baro"] for p in airborne) / len(airborne)) if airborne else None,
                "avg_gs": round(sum((p.get("gs") or 0) for p in airborne) / len(airborne), 1) if airborne else None,
                "by_type": dict(by_type),
            }
        )

    # Enrich fleet roster with live sighting status
    latest_hexes = {p["hex"] for p in latest_snapshot}
    today_hexes = {p["hex"] for p in by_day.get(latest_day or "", [])}
    fleet_roster: list[dict] = []
    for ac in tracked_fleet:
        h = ac["icao_hex"]
        last = last_seen_by_hex.get(h)
        fleet_roster.append(
            {
                **ac,
                "total_pings": ping_count_by_hex.get(h, 0),
                "in_latest_poll": h in latest_hexes,
                "seen_latest_day": h in today_hexes,
                "last_seen": last.get("ts_utc") if last else None,
                "last_callsign": last.get("callsign") if last else None,
                "last_alt": last.get("alt_baro") if last else None,
                "last_gs": last.get("gs") if last else None,
                "last_on_ground": last.get("on_ground") if last else None,
                "last_route": (last.get("route_iata") or last.get("route_codes")) if last else None,
            }
        )

    # Fleet aggregates
    status_counts = Counter(ac["status"] for ac in tracked_fleet)
    type_counts = Counter(ac["aircraft_type"] for ac in tracked_fleet)
    config_counts = Counter(ac["seat_config"] for ac in tracked_fleet if ac["seat_config"])
    total_seats = sum(ac["seat_count"] or 0 for ac in tracked_fleet)

    summary = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "latest_poll_ts": latest_poll_ts,
        "total_pings": len(all_pings),
        "total_polls": len(by_poll),
        "total_days": len(by_day),
        "fleet_summary": {
            "tracked": len(tracked_fleet),
            "active": status_counts.get("ACTIVE", 0),
            "parked": status_counts.get("PARKED", 0),
            "on_order": status_counts.get("ON_ORDER", 0),
            "total_seats": total_seats,
            "by_type": dict(type_counts),
            "by_seat_config": dict(config_counts),
        },
        "latest_snapshot": latest_snapshot,
        "recent_tracks": recent_tracks,
        "daily_stats": daily_stats,
        "recent_pings": all_pings[-300:],
        "fleet_roster": fleet_roster,
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(summary, separators=(",", ":")), encoding="utf-8")
    print(
        f"[OK] Wrote {OUT_PATH} ({len(all_pings)} total pings, "
        f"{len(latest_snapshot)} in latest poll, {len(fleet_roster)} tracked aircraft)"
    )


if __name__ == "__main__":
    main()
