#!/usr/bin/env python3
import argparse
import json
import random
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adaptation_engine import (  # noqa: E402
    DEFAULT_BUFFER_M,
    DEFAULT_STORM_DURATION_S,
    _build_timed_path,
    _parse_dt,
    _sample_future_exposure,
    analyze_storm_adaptation,
)
from storm_policy import build_features  # noqa: E402


FEATURES = [
    "flight_status_airborne",
    "time_to_takeoff_s",
    "time_to_landing_s",
    "time_to_first_conflict_s",
    "min_distance_to_storm_m",
    "storm_radius_m",
    "storm_duration_s",
    "cruise_altitude_ft",
    "cruise_speed_kt",
    "route_distance_m",
    "local_origin_backlog",
    "nearby_flight_density",
    "synthetic_tail_chain_position",
    "synthetic_tail_chain_length",
    "spare_aircraft_available",
]


def _load_json(path: Path) -> dict[str, Any]:
    with open(path) as f:
        return json.load(f)


def _choose_storm(flights: list[dict[str, Any]], rng: random.Random) -> tuple[float, float]:
    flight = rng.choice([f for f in flights if len(f.get("lats", [])) >= 2])
    idx = rng.randrange(len(flight["lats"]))
    lat = flight["lats"][idx] + rng.uniform(-1.0, 1.0)
    lon = flight["lons"][idx] + rng.uniform(-1.0, 1.0)
    return lat, lon


def _action_labels(adaptations: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {item["flight_key"]: item for item in adaptations}


def _backlog_by_airport(backlog: dict[str, Any]) -> dict[str, float]:
    return {item["airport"]: float(item.get("backlog_peak", 0)) for item in backlog.get("top_airports", [])}


def _sample_rows_for_storm(
    routes_path: Path,
    storm_idx: int,
    current_time_s: float,
    storm_lat: float,
    storm_lon: float,
    radius_m: float,
    duration_s: float,
    max_flights: int,
    rng: random.Random,
) -> list[dict[str, Any]]:
    data = _load_json(routes_path)
    window_start_ts = _parse_dt(data["window_start"]).timestamp()
    storm_start_s = current_time_s
    storm_end_s = current_time_s + duration_s
    payload = analyze_storm_adaptation(
        routes_path=routes_path,
        current_time_s=current_time_s,
        storm_lat=storm_lat,
        storm_lon=storm_lon,
        storm_radius_m=radius_m,
        storm_start_s=storm_start_s,
        storm_end_s=storm_end_s,
        buffer_m=DEFAULT_BUFFER_M,
    )
    labels = _action_labels(payload["adaptations"])
    airport_backlog = _backlog_by_airport(payload["backlog"])
    storm = {
        "lat": storm_lat,
        "lon": storm_lon,
        "radius_m": radius_m,
        "buffer_m": DEFAULT_BUFFER_M,
        "start_time_s": storm_start_s,
        "end_time_s": storm_end_s,
    }

    candidate_flights = data["flights"][:]
    rng.shuffle(candidate_flights)
    rows: list[dict[str, Any]] = []
    affected_seen = set(labels)
    affected_selected = []
    unaffected_selected = []
    for raw in candidate_flights:
        trip = _build_timed_path(raw, window_start_ts)
        if not trip:
            continue
        if trip["key"] in affected_seen:
            affected_selected.append((raw, trip))
        elif len(unaffected_selected) < max_flights:
            unaffected_selected.append((raw, trip))
        if len(affected_selected) >= len(affected_seen) and len(unaffected_selected) >= max_flights:
            break

    selected = (affected_selected + unaffected_selected)[:max_flights]
    for raw, trip in selected:
        exposure = _sample_future_exposure(trip, current_time_s, storm, storm_start_s, storm_end_s)
        teacher = labels.get(trip["key"])
        if teacher:
            action = teacher["action"]
            first_conflict_time_s = teacher["first_conflict_time_s"]
            min_distance_m = teacher["min_distance_m"]
            added_time_s = float(teacher.get("added_time_s", 0))
            delay_s = float(teacher.get("delay_s", 0))
        else:
            action = "no_action"
            first_conflict_time_s = exposure["first_hit"]["time_s"] if exposure else current_time_s
            min_distance_m = exposure["min_distance_m"] if exposure else radius_m + DEFAULT_BUFFER_M * 2
            added_time_s = 0.0
            delay_s = 0.0

        pseudo_adaptation = {
            "flight_key": trip["key"],
            "origin": trip["origin"],
            "destination": trip["destination"],
            "status_at_now": "airborne" if trip["takeoff_s"] <= current_time_s < trip["landing_s"] else "not_departed",
            "takeoff_s": trip["takeoff_s"],
            "landing_s": trip["landing_s"],
            "first_conflict_time_s": first_conflict_time_s,
            "min_distance_m": min_distance_m,
            "cruise_altitude_ft": trip["cruise_altitude_ft"],
            "cruise_speed_kt": trip["cruise_speed_kt"],
            "route_distance_m": trip["total_distance_m"],
            "local_origin_backlog": airport_backlog.get(trip["origin"], 0),
            "synthetic_tail_chain_position": 0,
            "synthetic_tail_chain_length": 1,
            "spare_aircraft_available": 0,
        }
        features = build_features(pseudo_adaptation, current_time_s=current_time_s, storm=storm, backlog=payload["backlog"])
        rows.append({
            "scenario": routes_path.parent.name,
            "storm_id": storm_idx,
            "flight_key": trip["key"],
            "features": {name: features[name] for name in FEATURES},
            "labels": {
                "teacher_action": action,
                "teacher_added_time_s": added_time_s,
                "teacher_delay_s": delay_s,
                "teacher_backlog_peak": float(payload["backlog"]["system_backlog_peak"]),
                "teacher_total_delay_min": float(payload["backlog"]["total_delay_min"]),
            },
        })
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=str(Path.home() / "Documents" / "hackathon_data_bundle"))
    ap.add_argument("--output", default="data/training/storm_policy_train.jsonl")
    ap.add_argument("--storms-per-scenario", type=int, default=8)
    ap.add_argument("--max-flights-per-storm", type=int, default=700)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    data_dir = Path(args.data_dir)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    scenarios = sorted(p for p in data_dir.iterdir() if p.is_dir() and p.name.startswith("asked_at_"))
    radius_choices = [40_000.0, 80_000.0, 120_000.0, 180_000.0]
    duration_choices = [30 * 60.0, 60 * 60.0, 90 * 60.0, 120 * 60.0]

    total = 0
    with open(out, "w") as f:
        for scenario in scenarios:
            routes_path = scenario / "routes.json"
            data = _load_json(routes_path)
            duration = _parse_dt(data["window_end"]).timestamp() - _parse_dt(data["window_start"]).timestamp()
            for storm_idx in range(args.storms_per_scenario):
                lat, lon = _choose_storm(data["flights"], rng)
                current_time_s = rng.uniform(0, max(1, duration - DEFAULT_STORM_DURATION_S))
                rows = _sample_rows_for_storm(
                    routes_path=routes_path,
                    storm_idx=storm_idx,
                    current_time_s=current_time_s,
                    storm_lat=lat,
                    storm_lon=lon,
                    radius_m=rng.choice(radius_choices),
                    duration_s=rng.choice(duration_choices),
                    max_flights=args.max_flights_per_storm,
                    rng=rng,
                )
                for row in rows:
                    f.write(json.dumps(row, separators=(",", ":")) + "\n")
                total += len(rows)

    print(json.dumps({"output": str(out), "rows": total, "scenarios": len(scenarios)}, indent=2))


if __name__ == "__main__":
    main()
