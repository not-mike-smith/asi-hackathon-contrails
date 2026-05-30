import json
import math
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from conflict_engine import assess_and_deconflict
from storm_policy import annotate_adaptations_with_policy


EARTH_RADIUS_M = 6_371_000.0
KNOT_TO_MPS = 0.514444
DEFAULT_BUFFER_M = 18_520.0  # 10 nautical miles
DEFAULT_STORM_DURATION_S = 90 * 60
DEFAULT_RELEASE_BUFFER_S = 10 * 60
BUCKET_SECONDS = 15 * 60


def _parse_dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return EARTH_RADIUS_M * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dlon = math.radians(lon2 - lon1)
    lat1r, lat2r = math.radians(lat1), math.radians(lat2)
    y = math.sin(dlon) * math.cos(lat2r)
    x = math.cos(lat1r) * math.sin(lat2r) - math.sin(lat1r) * math.cos(lat2r) * math.cos(dlon)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def _destination(lat: float, lon: float, bearing_deg: float, distance_m: float) -> tuple[float, float]:
    bearing = math.radians(bearing_deg)
    lat1 = math.radians(lat)
    lon1 = math.radians(lon)
    angular = distance_m / EARTH_RADIUS_M
    lat2 = math.asin(
        math.sin(lat1) * math.cos(angular)
        + math.cos(lat1) * math.sin(angular) * math.cos(bearing)
    )
    lon2 = lon1 + math.atan2(
        math.sin(bearing) * math.sin(angular) * math.cos(lat1),
        math.cos(angular) - math.sin(lat1) * math.sin(lat2),
    )
    return math.degrees(lat2), ((math.degrees(lon2) + 540) % 360) - 180


def _flight_key(flight: dict[str, Any]) -> str:
    return f"{flight['flight_number']}|{flight['take_off_time']}|{flight['origin_airport_icao']}"


def _build_timed_path(flight: dict[str, Any], window_start_ts: float) -> dict[str, Any] | None:
    lats = flight["lats"]
    lons = flight["lons"]
    if len(lats) < 2 or len(lats) != len(lons):
        return None

    t_start = _parse_dt(flight["take_off_time"]).timestamp() - window_start_ts
    t_end = _parse_dt(flight["scheduled_landing_time"]).timestamp() - window_start_ts
    duration = t_end - t_start
    if duration <= 0:
        return None

    distances = [0.0]
    for idx in range(1, len(lats)):
        distances.append(distances[-1] + _haversine_m(lats[idx - 1], lons[idx - 1], lats[idx], lons[idx]))
    total_distance = distances[-1]
    if total_distance <= 0:
        return None

    timestamps = [t_start + (dist / total_distance) * duration for dist in distances]
    return {
        "key": _flight_key(flight),
        "flight_number": flight["flight_number"],
        "origin": flight["origin_airport_icao"],
        "destination": flight["destination_airport_icao"],
        "cruise_altitude_ft": flight["cruise_altitude_ft"],
        "cruise_speed_kt": flight["cruise_speed_kt"],
        "takeoff_s": t_start,
        "landing_s": t_end,
        "path": [[lons[i], lats[i], flight["cruise_altitude_ft"] * 0.3048] for i in range(len(lats))],
        "timestamps": timestamps,
        "total_distance_m": total_distance,
    }


def _interpolate(path: list[list[float]], timestamps: list[float], t: float) -> tuple[float, float, int] | None:
    if t < timestamps[0] or t >= timestamps[-1]:
        return None
    lo, hi = 0, len(timestamps) - 2
    while lo < hi:
        mid = (lo + hi + 1) >> 1
        if timestamps[mid] <= t:
            lo = mid
        else:
            hi = mid - 1
    denom = timestamps[lo + 1] - timestamps[lo]
    frac = 0 if denom <= 0 else (t - timestamps[lo]) / denom
    p0, p1 = path[lo], path[lo + 1]
    lon = p0[0] + frac * (p1[0] - p0[0])
    lat = p0[1] + frac * (p1[1] - p0[1])
    return lon, lat, lo


def _sample_future_exposure(
    trip: dict[str, Any],
    current_time_s: float,
    storm: dict[str, float],
    storm_start_s: float,
    storm_end_s: float,
) -> dict[str, Any] | None:
    start = max(current_time_s, trip["takeoff_s"], storm_start_s)
    end = min(trip["landing_s"], storm_end_s)
    if start >= end:
        return None

    speed_mps = max(80.0, trip["cruise_speed_kt"] * KNOT_TO_MPS)
    step_s = max(30.0, min(180.0, 20_000.0 / speed_mps))
    threshold_m = storm["radius_m"] + storm.get("buffer_m", DEFAULT_BUFFER_M)

    first_hit = None
    last_hit = None
    min_distance = float("inf")
    hit_count = 0
    t = start
    while t <= end:
        pos = _interpolate(trip["path"], trip["timestamps"], t)
        if pos:
            lon, lat, seg_idx = pos
            dist = _haversine_m(lat, lon, storm["lat"], storm["lon"])
            min_distance = min(min_distance, dist)
            if dist <= threshold_m:
                hit_count += 1
                hit = {"time_s": round(t, 1), "lon": round(lon, 5), "lat": round(lat, 5), "seg_idx": seg_idx}
                if first_hit is None:
                    first_hit = hit
                last_hit = hit
        t += step_s

    if first_hit is None:
        return None
    return {
        "first_hit": first_hit,
        "last_hit": last_hit,
        "min_distance_m": round(min_distance),
        "sample_hits": hit_count,
    }


def _route_distance(path: list[list[float]]) -> float:
    return sum(
        _haversine_m(path[idx - 1][1], path[idx - 1][0], path[idx][1], path[idx][0])
        for idx in range(1, len(path))
    )


def _extract_airports(data: dict[str, Any]) -> dict[str, dict[str, float]]:
    airports: dict[str, dict[str, float]] = {}
    for flight in data["flights"]:
        lats = flight.get("lats") or []
        lons = flight.get("lons") or []
        if not lats or not lons:
            continue
        airports.setdefault(
            flight["origin_airport_icao"],
            {"icao": flight["origin_airport_icao"], "lat": lats[0], "lon": lons[0]},
        )
        airports.setdefault(
            flight["destination_airport_icao"],
            {"icao": flight["destination_airport_icao"], "lat": lats[-1], "lon": lons[-1]},
        )
    return airports


def _closed_airports(airports: dict[str, dict[str, float]], storm: dict[str, float]) -> set[str]:
    threshold_m = storm["radius_m"] + storm.get("buffer_m", DEFAULT_BUFFER_M)
    return {
        code
        for code, airport in airports.items()
        if _haversine_m(airport["lat"], airport["lon"], storm["lat"], storm["lon"]) <= threshold_m
    }


def _nearest_open_airport(
    target: dict[str, float],
    airports: dict[str, dict[str, float]],
    closed: set[str],
    exclude: set[str],
) -> dict[str, float] | None:
    candidates = [
        airport for code, airport in airports.items()
        if code not in closed and code not in exclude
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda airport: _haversine_m(target["lat"], target["lon"], airport["lat"], airport["lon"]))


def _path_min_distance_to_storm(path: list[list[float]], storm: dict[str, float]) -> float:
    min_distance = float("inf")
    for idx in range(1, len(path)):
        min_distance = min(min_distance, _segment_min_distance_to_storm(path[idx - 1], path[idx], storm))
    return min_distance


def _segment_min_distance_to_storm(start: list[float], end: list[float], storm: dict[str, float]) -> float:
    min_distance = float("inf")
    segment_distance = _haversine_m(start[1], start[0], end[1], end[0])
    steps = max(1, math.ceil(segment_distance / 10_000.0))
    for step in range(steps + 1):
        frac = step / steps
        lon = start[0] + (end[0] - start[0]) * frac
        lat = start[1] + (end[1] - start[1]) * frac
        min_distance = min(min_distance, _haversine_m(lat, lon, storm["lat"], storm["lon"]))
    return min_distance


def _build_detour_path(trip: dict[str, Any], exposure: dict[str, Any], storm: dict[str, float]) -> dict[str, Any]:
    path = trip["path"]
    first = exposure["first_hit"]
    last = exposure["last_hit"]
    threshold_m = storm["radius_m"] + storm.get("buffer_m", DEFAULT_BUFFER_M)
    altitude_m = trip["cruise_altitude_ft"] * 0.3048

    start_idx = max(0, first["seg_idx"])
    while start_idx > 0 and _haversine_m(path[start_idx][1], path[start_idx][0], storm["lat"], storm["lon"]) <= threshold_m:
        start_idx -= 1

    end_idx = min(len(path) - 2, last["seg_idx"])
    while (
        end_idx + 1 < len(path) - 1
        and _haversine_m(path[end_idx + 1][1], path[end_idx + 1][0], storm["lat"], storm["lon"]) <= threshold_m
    ):
        end_idx += 1

    crossing_segments = [
        idx
        for idx in range(1, len(path))
        if _segment_min_distance_to_storm(path[idx - 1], path[idx], storm) <= threshold_m
    ]
    if crossing_segments:
        start_idx = min(start_idx, max(0, min(crossing_segments) - 1))
        end_idx = max(end_idx, min(len(path) - 2, max(crossing_segments)))

    before = path[max(0, start_idx)]
    after = path[min(len(path) - 1, end_idx + 1)]
    route_bearing = _bearing_deg(before[1], before[0], after[1], after[0])
    before_bearing = _bearing_deg(storm["lat"], storm["lon"], before[1], before[0])
    after_bearing = _bearing_deg(storm["lat"], storm["lon"], after[1], after[0])

    candidates = []
    for side in (-1, 1):
        side_bearing = (route_bearing + side * 90) % 360
        for multiplier in (1.35, 1.7, 2.1, 2.6, 3.2):
            offset_distance = threshold_m * multiplier
            single_lat, single_lon = _destination(storm["lat"], storm["lon"], side_bearing, offset_distance)
            single_detour = [single_lon, single_lat, altitude_m]
            single_path = path[: start_idx + 1] + [single_detour] + path[end_idx + 1 :]
            candidates.append((single_path, single_detour, _path_min_distance_to_storm(single_path[start_idx : end_idx + 3], storm)))

            for angle_pad in (35, 55, 75, 100, 125):
                entry_lat, entry_lon = _destination(
                    storm["lat"],
                    storm["lon"],
                    (before_bearing + side * angle_pad) % 360,
                    offset_distance,
                )
                exit_lat, exit_lon = _destination(
                    storm["lat"],
                    storm["lon"],
                    (after_bearing - side * angle_pad) % 360,
                    offset_distance,
                )
                detours = [[entry_lon, entry_lat, altitude_m], [exit_lon, exit_lat, altitude_m]]
                candidate_path = path[: start_idx + 1] + detours + path[end_idx + 1 :]
                candidates.append((candidate_path, detours[0], _path_min_distance_to_storm(candidate_path[start_idx : end_idx + 4], storm)))

    original_slice = path[start_idx : end_idx + 2]
    original_distance = _route_distance(original_slice)
    valid_candidates = [item for item in candidates if item[2] >= threshold_m]
    if valid_candidates:
        best_path, best_detour, _ = min(valid_candidates, key=lambda item: _route_distance(item[0][start_idx : end_idx + 4]))
    else:
        best_path, best_detour, _ = max(candidates, key=lambda item: item[2])
    detour_slice = best_path[start_idx : min(len(best_path), end_idx + 4)]
    added_distance = max(0.0, _route_distance(detour_slice) - original_distance)
    speed_mps = max(80.0, trip["cruise_speed_kt"] * KNOT_TO_MPS)
    added_time_s = added_distance / speed_mps

    return {
        "adapted_path": [[round(p[0], 5), round(p[1], 5), round(p[2], 1)] for p in best_path],
        "detour_waypoint": [round(best_detour[0], 5), round(best_detour[1], 5)],
        "added_distance_m": round(added_distance),
        "added_time_s": round(added_time_s),
    }


def _build_diversion_path(
    trip: dict[str, Any],
    current_time_s: float,
    storm: dict[str, float],
    airports: dict[str, dict[str, float]],
    closed: set[str],
) -> dict[str, Any] | None:
    dest_airport = airports.get(trip["destination"])
    if not dest_airport:
        return None
    alternate = _nearest_open_airport(
        target=dest_airport,
        airports=airports,
        closed=closed,
        exclude={trip["origin"], trip["destination"]},
    )
    if not alternate:
        return None

    pos = _interpolate(trip["path"], trip["timestamps"], current_time_s)
    if not pos:
        return None
    lon, lat, seg_idx = pos
    altitude_m = trip["cruise_altitude_ft"] * 0.3048
    current_point = [lon, lat, altitude_m]
    alternate_point = [alternate["lon"], alternate["lat"], altitude_m]
    prefix = trip["path"][: seg_idx + 1] + [current_point]
    threshold_m = storm["radius_m"] + storm.get("buffer_m", DEFAULT_BUFFER_M)

    candidates = [prefix + [alternate_point]]
    route_bearing = _bearing_deg(lat, lon, alternate["lat"], alternate["lon"])
    for side in (-1, 1):
        for multiplier in (1.35, 1.8, 2.4, 3.0):
            detour_lat, detour_lon = _destination(
                storm["lat"],
                storm["lon"],
                (route_bearing + side * 90) % 360,
                threshold_m * multiplier,
            )
            candidates.append(prefix + [[detour_lon, detour_lat, altitude_m], alternate_point])

    valid = [path for path in candidates if _path_min_distance_to_storm(path[seg_idx:], storm) > storm["radius_m"]]
    best_path = min(valid or candidates, key=_route_distance)
    original_remaining = _route_distance([current_point] + trip["path"][seg_idx + 1 :])
    adapted_remaining = _route_distance(best_path[seg_idx:])
    added_distance = max(0.0, adapted_remaining - original_remaining)
    added_time_s = added_distance / max(80.0, trip["cruise_speed_kt"] * KNOT_TO_MPS)

    return {
        "adapted_path": [[round(p[0], 5), round(p[1], 5), round(p[2], 1)] for p in best_path],
        "diversion_airport": alternate["icao"],
        "diversion_lat": round(alternate["lat"], 5),
        "diversion_lon": round(alternate["lon"], 5),
        "added_distance_m": round(added_distance),
        "added_time_s": round(added_time_s),
    }


def _summarize_backlog(delayed: list[dict[str, Any]]) -> dict[str, Any]:
    by_airport: dict[str, dict[str, Any]] = {}
    by_bucket: dict[int, int] = defaultdict(int)

    for item in delayed:
        origin = item["origin"]
        delay_s = item["delay_s"]
        original = item["original_takeoff_s"]
        adapted = item["adapted_takeoff_s"]
        if origin not in by_airport:
            by_airport[origin] = {
                "airport": origin,
                "delayed_flights": 0,
                "total_delay_min": 0.0,
                "max_delay_min": 0.0,
                "backlog_peak": 0,
            }
        rec = by_airport[origin]
        rec["delayed_flights"] += 1
        rec["total_delay_min"] += delay_s / 60
        rec["max_delay_min"] = max(rec["max_delay_min"], delay_s / 60)

        bucket = int(original // BUCKET_SECONDS) * BUCKET_SECONDS
        end_bucket = int(adapted // BUCKET_SECONDS) * BUCKET_SECONDS
        while bucket < end_bucket:
            by_bucket[bucket] += 1
            rec["backlog_peak"] += 0  # keeps key explicit before second pass
            bucket += BUCKET_SECONDS

    airport_bucket_counts: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for item in delayed:
        bucket = int(item["original_takeoff_s"] // BUCKET_SECONDS) * BUCKET_SECONDS
        end_bucket = int(item["adapted_takeoff_s"] // BUCKET_SECONDS) * BUCKET_SECONDS
        while bucket < end_bucket:
            airport_bucket_counts[item["origin"]][bucket] += 1
            bucket += BUCKET_SECONDS

    for airport, buckets in airport_bucket_counts.items():
        by_airport[airport]["backlog_peak"] = max(buckets.values()) if buckets else 0

    top_airports = sorted(
        by_airport.values(),
        key=lambda rec: (rec["delayed_flights"], rec["total_delay_min"]),
        reverse=True,
    )[:20]
    for rec in top_airports:
        rec["total_delay_min"] = round(rec["total_delay_min"], 1)
        rec["max_delay_min"] = round(rec["max_delay_min"], 1)

    return {
        "delayed_flights": len(delayed),
        "total_delay_min": round(sum(item["delay_s"] for item in delayed) / 60, 1),
        "system_backlog_peak": max(by_bucket.values()) if by_bucket else 0,
        "top_airports": top_airports,
    }


def analyze_storm_adaptation(
    routes_path: Path,
    current_time_s: float,
    storm_lat: float,
    storm_lon: float,
    storm_radius_m: float,
    storm_start_s: float | None = None,
    storm_end_s: float | None = None,
    buffer_m: float = DEFAULT_BUFFER_M,
    policy_mode: str = "deterministic_with_ml_annotations",
    ml_override_threshold: float = 0.95,
) -> dict[str, Any]:
    with open(routes_path) as f:
        data = json.load(f)

    window_start_ts = _parse_dt(data["window_start"]).timestamp()
    storm_start = current_time_s if storm_start_s is None else storm_start_s
    storm_end = storm_start + DEFAULT_STORM_DURATION_S if storm_end_s is None else storm_end_s
    storm = {"lat": storm_lat, "lon": storm_lon, "radius_m": storm_radius_m, "buffer_m": buffer_m}
    airports = _extract_airports(data)
    closed = _closed_airports(airports, storm)

    adaptations = []
    delayed_for_backlog = []
    all_trips = []
    rerouted = 0
    diverted = 0
    grounded = 0
    already_in_air = 0

    for raw in data["flights"]:
        trip = _build_timed_path(raw, window_start_ts)
        if not trip:
            continue
        all_trips.append(trip)
        exposure = _sample_future_exposure(trip, current_time_s, storm, storm_start, storm_end)
        origin_closed = trip["origin"] in closed
        destination_closed = trip["destination"] in closed
        if not exposure and not origin_closed and not destination_closed:
            continue

        airborne_at_now = trip["takeoff_s"] <= current_time_s < trip["landing_s"]
        if airborne_at_now:
            already_in_air += 1
            if destination_closed:
                diversion = _build_diversion_path(trip, current_time_s, storm, airports, closed)
                if not diversion:
                    continue
                diverted += 1
                action = "divert"
                action_payload = diversion
                reason = "destination airport closed by storm"
            elif exposure:
                action_payload = _build_detour_path(trip, exposure, storm)
                rerouted += 1
                action = "reroute"
                reason = "future path intersects storm"
            else:
                continue
            conflict = exposure or {
                "first_hit": {"time_s": current_time_s},
                "last_hit": {"time_s": min(trip["landing_s"], storm_end)},
                "min_distance_m": round(_haversine_m(
                    airports[trip["destination"]]["lat"],
                    airports[trip["destination"]]["lon"],
                    storm["lat"],
                    storm["lon"],
                )),
            }
            adaptations.append({
                "flight_key": trip["key"],
                "flight_number": trip["flight_number"],
                "origin": trip["origin"],
                "destination": trip["destination"],
                "status_at_now": "airborne",
                "action": action,
                "reason": reason,
                "first_conflict_time_s": conflict["first_hit"]["time_s"],
                "last_conflict_time_s": conflict["last_hit"]["time_s"],
                "min_distance_m": conflict["min_distance_m"],
                "takeoff_s": round(trip["takeoff_s"], 1),
                "landing_s": round(trip["landing_s"], 1),
                "cruise_altitude_ft": trip["cruise_altitude_ft"],
                "cruise_speed_kt": trip["cruise_speed_kt"],
                "route_distance_m": round(trip["total_distance_m"]),
                **action_payload,
            })
        else:
            release_time = max(trip["takeoff_s"], storm_end + DEFAULT_RELEASE_BUFFER_S)
            delay_s = max(0.0, release_time - trip["takeoff_s"])
            if delay_s <= 0:
                continue
            grounded += 1
            conflict = exposure or {
                "first_hit": {"time_s": max(current_time_s, trip["takeoff_s"])},
                "last_hit": {"time_s": min(trip["landing_s"], storm_end)},
                "min_distance_m": 0 if origin_closed or destination_closed else None,
            }
            item = {
                "origin": trip["origin"],
                "delay_s": delay_s,
                "original_takeoff_s": trip["takeoff_s"],
                "adapted_takeoff_s": trip["takeoff_s"] + delay_s,
            }
            delayed_for_backlog.append(item)
            adaptations.append({
                "flight_key": trip["key"],
                "flight_number": trip["flight_number"],
                "origin": trip["origin"],
                "destination": trip["destination"],
                "status_at_now": "not_departed",
                "action": "ground_delay",
                "reason": "airport closed by storm" if origin_closed or destination_closed else "future path intersects storm",
                "first_conflict_time_s": conflict["first_hit"]["time_s"],
                "last_conflict_time_s": conflict["last_hit"]["time_s"],
                "min_distance_m": conflict["min_distance_m"],
                "takeoff_s": round(trip["takeoff_s"], 1),
                "landing_s": round(trip["landing_s"], 1),
                "cruise_altitude_ft": trip["cruise_altitude_ft"],
                "cruise_speed_kt": trip["cruise_speed_kt"],
                "route_distance_m": round(trip["total_distance_m"]),
                "delay_s": round(delay_s),
                "adapted_takeoff_s": round(trip["takeoff_s"] + delay_s),
            })

    backlog = _summarize_backlog(delayed_for_backlog)
    adaptations.sort(key=lambda item: (item["first_conflict_time_s"], item["flight_number"]))
    safety = assess_and_deconflict(
        trips=all_trips,
        adaptations=adaptations,
        current_time_s=current_time_s,
        horizon_s=max(3600.0, min(3 * 3600.0, storm_end - current_time_s + 3600.0)),
    )
    for item in adaptations:
        advisory = safety["advisories"].get(item["flight_key"])
        if advisory:
            item["deconfliction"] = advisory
        else:
            item["deconfliction"] = {
                "action": "none",
                "altitude_offset_ft": 0,
                "reason": "no post-adaptation separation advisory",
            }

    storm_payload = {
        "lat": storm_lat,
        "lon": storm_lon,
        "radius_m": storm_radius_m,
        "buffer_m": buffer_m,
        "start_time_s": storm_start,
        "end_time_s": storm_end,
    }
    adaptations = annotate_adaptations_with_policy(
        adaptations=adaptations,
        current_time_s=current_time_s,
        storm=storm_payload,
        backlog=backlog,
        policy_mode=policy_mode,
        override_threshold=ml_override_threshold,
    )

    return {
        "scenario": routes_path.parent.name,
        "window_start": data["window_start"],
        "window_end": data["window_end"],
        "current_time_s": round(current_time_s, 1),
        "storm": {
            **storm_payload,
            "start_time_s": round(storm_start, 1),
            "end_time_s": round(storm_end, 1),
        },
        "policy_mode": policy_mode,
        "summary": {
            "affected_flights": len(adaptations),
            "airborne_affected": already_in_air,
            "rerouted": rerouted,
            "diverted": diverted,
            "ground_delayed": grounded,
            "closed_airports": len(closed),
            "total_ground_delay_min": backlog["total_delay_min"],
            "system_backlog_peak": backlog["system_backlog_peak"],
            "separation_conflicts_before": safety["adapted_conflicts_before"],
            "separation_conflicts_after": safety["adapted_conflicts_after"],
            "altitude_advisories": safety["altitude_advisories"],
            "spacing_advisories": safety["spacing_advisories"],
            "overloaded_sectors": safety["sector_pressure"]["overloaded_sector_count"],
        },
        "backlog": backlog,
        "closed_airports": sorted(closed),
        "safety": safety,
        "adaptations": adaptations[:1000],
        "truncated": len(adaptations) > 1000,
    }
