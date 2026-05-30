import math
from collections import defaultdict
from typing import Any


EARTH_RADIUS_M = 6_371_000.0
LATERAL_SEPARATION_M = 9_260.0  # 5 NM
VERTICAL_SEPARATION_M = 304.8  # 1,000 ft
SAMPLE_STEP_S = 60.0


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return EARTH_RADIUS_M * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _interpolate(plan: dict[str, Any], t: float) -> tuple[float, float, float] | None:
    timestamps = plan["timestamps"]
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
    p0, p1 = plan["path"][lo], plan["path"][lo + 1]
    lon = p0[0] + frac * (p1[0] - p0[0])
    lat = p0[1] + frac * (p1[1] - p0[1])
    alt = p0[2] + frac * (p1[2] - p0[2]) + plan.get("altitude_offset_m", 0.0)
    return lon, lat, alt


def _retime_path(path: list[list[float]], start_s: float, speed_mps: float) -> list[float]:
    timestamps = [start_s]
    for idx in range(1, len(path)):
        d = _haversine_m(path[idx - 1][1], path[idx - 1][0], path[idx][1], path[idx][0])
        timestamps.append(timestamps[-1] + d / max(80.0, speed_mps))
    return timestamps


def _plan_from_trip(trip: dict[str, Any], adaptation: dict[str, Any] | None = None) -> dict[str, Any]:
    path = trip["path"]
    timestamps = trip["timestamps"]
    action = "original"
    altitude_offset_m = 0.0

    if adaptation:
        action = adaptation.get("action", "original")
        if action in {"reroute", "divert"} and adaptation.get("adapted_path"):
            path = adaptation["adapted_path"]
            speed_mps = max(80.0, float(trip["cruise_speed_kt"]) * 0.514444)
            timestamps = _retime_path(path, trip["takeoff_s"], speed_mps)
        elif action == "ground_delay":
            delay_s = float(adaptation.get("delay_s", 0.0))
            timestamps = [t + delay_s for t in trip["timestamps"]]

        offset_ft = float(adaptation.get("deconfliction", {}).get("altitude_offset_ft", 0.0) or 0.0)
        altitude_offset_m = offset_ft * 0.3048

    return {
        "flight_key": trip["key"],
        "flight_number": trip["flight_number"],
        "origin": trip["origin"],
        "destination": trip["destination"],
        "path": path,
        "timestamps": timestamps,
        "action": action,
        "is_adapted": adaptation is not None,
        "altitude_offset_m": altitude_offset_m,
    }


def _scan_conflicts(
    plans: list[dict[str, Any]],
    start_s: float,
    end_s: float,
    max_conflicts: int = 500,
) -> list[dict[str, Any]]:
    conflicts = []
    cell_deg = 0.45
    t = start_s
    while t <= end_s:
        buckets: dict[tuple[int, int, int], list[dict[str, Any]]] = defaultdict(list)
        for plan in plans:
            pos = _interpolate(plan, t)
            if not pos:
                continue
            lon, lat, alt = pos
            buckets[(math.floor(lon / cell_deg), math.floor(lat / cell_deg), math.floor(alt / 600.0))].append({
                "plan": plan,
                "lon": lon,
                "lat": lat,
                "alt": alt,
            })

        checked = set()
        for key, bucket in buckets.items():
            neighbor_points = []
            x, y, z = key
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        neighbor_points.extend(buckets.get((x + dx, y + dy, z + dz), []))

            for a in bucket:
                for b in neighbor_points:
                    ak = a["plan"]["flight_key"]
                    bk = b["plan"]["flight_key"]
                    if ak >= bk:
                        continue
                    pair_key = (round(t), ak, bk)
                    if pair_key in checked:
                        continue
                    checked.add(pair_key)
                    vertical_m = abs(a["alt"] - b["alt"])
                    if vertical_m >= VERTICAL_SEPARATION_M:
                        continue
                    lateral_m = _haversine_m(a["lat"], a["lon"], b["lat"], b["lon"])
                    if lateral_m >= LATERAL_SEPARATION_M:
                        continue
                    conflicts.append({
                        "time_s": round(t, 1),
                        "flight_a": ak,
                        "flight_b": bk,
                        "flight_number_a": a["plan"]["flight_number"],
                        "flight_number_b": b["plan"]["flight_number"],
                        "lateral_m": round(lateral_m),
                        "vertical_m": round(vertical_m),
                        "lat": round((a["lat"] + b["lat"]) / 2, 5),
                        "lon": round((a["lon"] + b["lon"]) / 2, 5),
                        "involves_adapted": a["plan"]["is_adapted"] or b["plan"]["is_adapted"],
                    })
                    if len(conflicts) >= max_conflicts:
                        return conflicts
        t += SAMPLE_STEP_S
    return conflicts


def _sector_pressure(plans: list[dict[str, Any]], start_s: float, end_s: float) -> dict[str, Any]:
    peak_by_sector: dict[str, int] = defaultdict(int)
    t = start_s
    while t <= end_s:
        counts: dict[str, int] = defaultdict(int)
        for plan in plans:
            pos = _interpolate(plan, t)
            if not pos:
                continue
            lon, lat, _alt = pos
            sector = f"{math.floor(lat / 2) * 2:+.0f},{math.floor(lon / 2) * 2:+.0f}"
            counts[sector] += 1
        for sector, count in counts.items():
            peak_by_sector[sector] = max(peak_by_sector[sector], count)
        t += SAMPLE_STEP_S

    top = sorted(
        ({"sector": sector, "peak_aircraft": count, "over_capacity_by": max(0, count - 40)} for sector, count in peak_by_sector.items()),
        key=lambda rec: rec["peak_aircraft"],
        reverse=True,
    )[:10]
    return {
        "sector_size_deg": 2,
        "capacity_threshold_aircraft": 40,
        "overloaded_sector_count": sum(1 for count in peak_by_sector.values() if count > 40),
        "top_sectors": top,
    }


def _affected_neighborhood(trips: list[dict[str, Any]], adaptations_by_key: dict[str, dict[str, Any]], current_time_s: float) -> list[dict[str, Any]]:
    affected_keys = set(adaptations_by_key)
    included = []
    adapted_bounds = []
    for trip in trips:
        if trip["key"] not in affected_keys:
            continue
        points = adaptations_by_key[trip["key"]].get("adapted_path") or trip["path"]
        lons = [p[0] for p in points]
        lats = [p[1] for p in points]
        adapted_bounds.append((min(lons) - 1.5, max(lons) + 1.5, min(lats) - 1.5, max(lats) + 1.5))

    for trip in trips:
        if trip["landing_s"] < current_time_s or trip["takeoff_s"] > current_time_s + 3 * 3600:
            continue
        if trip["key"] in affected_keys:
            included.append(trip)
            continue
        for min_lon, max_lon, min_lat, max_lat in adapted_bounds:
            if any(min_lon <= p[0] <= max_lon and min_lat <= p[1] <= max_lat for p in trip["path"][:: max(1, len(trip["path"]) // 8)]):
                included.append(trip)
                break
    return included


def assess_and_deconflict(
    trips: list[dict[str, Any]],
    adaptations: list[dict[str, Any]],
    current_time_s: float,
    horizon_s: float,
    iterations: int = 2,
) -> dict[str, Any]:
    adaptations_by_key = {item["flight_key"]: item for item in adaptations}
    affected_keys = set(adaptations_by_key)
    neighborhood = _affected_neighborhood(trips, adaptations_by_key, current_time_s)
    horizon_end = current_time_s + horizon_s

    before_plans = [_plan_from_trip(trip, adaptations_by_key.get(trip["key"])) for trip in neighborhood]
    before = _scan_conflicts(before_plans, current_time_s, horizon_end)

    advisory_by_key: dict[str, dict[str, Any]] = {}
    offsets = [2000, -2000, 4000, -4000, 6000, -6000]
    for _ in range(iterations):
        plans = [_plan_from_trip(trip, adaptations_by_key.get(trip["key"])) for trip in neighborhood]
        current_conflicts = _scan_conflicts(plans, current_time_s, horizon_end)
        if not current_conflicts:
            break
        pressure = defaultdict(int)
        for conflict in current_conflicts:
            for key in (conflict["flight_a"], conflict["flight_b"]):
                if key in affected_keys:
                    pressure[key] += 1
        if not pressure:
            break
        for key, _count in sorted(pressure.items(), key=lambda item: item[1], reverse=True)[:40]:
            if key in advisory_by_key:
                continue
            offset_ft = offsets[len(advisory_by_key) % len(offsets)]
            advisory_by_key[key] = {
                "action": "altitude_change",
                "altitude_offset_ft": offset_ft,
                "reason": "post-reroute separation conflict",
            }
            adaptations_by_key[key]["deconfliction"] = advisory_by_key[key]

    after_plans = [_plan_from_trip(trip, adaptations_by_key.get(trip["key"])) for trip in neighborhood]
    after = _scan_conflicts(after_plans, current_time_s, horizon_end)
    adapted_before = [c for c in before if c["involves_adapted"]]
    adapted_after = [c for c in after if c["involves_adapted"]]
    spacing_advisories = 0
    for conflict in adapted_after:
        for key in (conflict["flight_a"], conflict["flight_b"]):
            if key not in affected_keys:
                continue
            existing = advisory_by_key.setdefault(key, {})
            existing.setdefault("action", "speed_spacing")
            existing.setdefault("reason", "remaining post-altitude separation conflict")
            existing["speed_adjustment_kt"] = -20
            existing["spacing_delay_s"] = 120
            adaptations_by_key[key]["deconfliction"] = existing
            spacing_advisories += 1
            break
    sector_pressure = _sector_pressure(after_plans, current_time_s, horizon_end)

    return {
        "enabled": True,
        "sample_step_s": SAMPLE_STEP_S,
        "lateral_separation_m": LATERAL_SEPARATION_M,
        "vertical_separation_m": VERTICAL_SEPARATION_M,
        "horizon_s": horizon_s,
        "traffic_checked": len(neighborhood),
        "conflicts_before": len(before),
        "conflicts_after": len(after),
        "adapted_conflicts_before": len(adapted_before),
        "adapted_conflicts_after": len(adapted_after),
        "altitude_advisories": len(advisory_by_key),
        "spacing_advisories": spacing_advisories,
        "sector_pressure": sector_pressure,
        "top_conflicts": after[:50],
        "advisories": advisory_by_key,
    }
