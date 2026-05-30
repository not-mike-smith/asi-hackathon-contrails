import json
import math
from datetime import datetime, timezone
from pathlib import Path


def _parse_dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    R = 6_371_000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def load_trips(routes_path: Path) -> dict:
    with open(routes_path) as f:
        data = json.load(f)

    window_start = _parse_dt(data["window_start"])
    window_end = _parse_dt(data["window_end"])
    t0 = window_start.timestamp()
    duration = window_end.timestamp() - t0

    trips = []
    for flight in data["flights"]:
        lats = flight["lats"]
        lons = flight["lons"]
        n = len(lats)
        if n < 2:
            continue

        t_start = _parse_dt(flight["take_off_time"]).timestamp() - t0
        t_end = _parse_dt(flight["scheduled_landing_time"]).timestamp() - t0
        flight_dur = t_end - t_start
        if flight_dur <= 0:
            continue

        # Cumulative distance along route
        dists = [0.0]
        for i in range(1, n):
            dists.append(dists[-1] + _haversine_m(lats[i - 1], lons[i - 1], lats[i], lons[i]))
        total = dists[-1]
        if total == 0:
            continue

        timestamps = [round(t_start + (d / total) * flight_dur, 1) for d in dists]
        altitude_m = round(flight["cruise_altitude_ft"] * 0.3048, 1)
        path = [[round(lons[i], 5), round(lats[i], 5), altitude_m] for i in range(n)]

        trips.append({
            "flight_key": f"{flight['flight_number']}|{flight['take_off_time']}|{flight['origin_airport_icao']}",
            "path": path,
            "timestamps": timestamps,
            "flight_number": flight["flight_number"],
            "origin": flight["origin_airport_icao"],
            "destination": flight["destination_airport_icao"],
            "takeoff_s": round(t_start, 1),
            "landing_s": round(t_end, 1),
            "cruise_altitude_ft": flight["cruise_altitude_ft"],
            "cruise_speed_kt": flight["cruise_speed_kt"],
            "altitude_m": altitude_m,
        })

    return {
        "trips": trips,
        "window_start": data["window_start"],
        "window_end": data["window_end"],
        "duration_seconds": round(duration, 1),
    }


def extract_airports(routes_path: Path) -> list:
    with open(routes_path) as f:
        data = json.load(f)
    airports: dict = {}
    for flight in data["flights"]:
        o = flight["origin_airport_icao"]
        d = flight["destination_airport_icao"]
        lats, lons = flight["lats"], flight["lons"]
        if not lats:
            continue
        if o not in airports:
            airports[o] = {"icao": o, "lat": round(lats[0], 5), "lon": round(lons[0], 5)}
        if d not in airports:
            airports[d] = {"icao": d, "lat": round(lats[-1], 5), "lon": round(lons[-1], 5)}
    return list(airports.values())
