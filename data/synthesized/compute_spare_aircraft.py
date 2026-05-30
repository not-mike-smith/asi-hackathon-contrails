"""
Estimate spare / recovery aircraft available at each airport per scenario.

Two sources of spare aircraft are modeled:

1. DEDICATED HOT SPARES
   Airlines park a small number of reserve aircraft at their hub and focus-city
   airports, fuelled and ready to cover mechanical issues or weather disruptions.
   Calibrated to match industry estimates (~3-5% of active fleet system-wide,
   concentrated at hubs).

   Rule: departures by that airline at that airport in the 18h scenario window
         →  0-9 deps  = 0 spares
         → 10-24 deps = 1 spare
         → 25-49 deps = 2 spares
         → 50-99 deps = 3 spares
         →100-199 deps = 4 spares
         → 200+ deps  = 5 spares

   Sources:
     - US Airways: 13 mainline spares for ~300 active aircraft (4.3%) [Cranky Flier 2012]
     - British Airways: ~6 at Heathrow for ~250-300 aircraft [Simple Flying]
     - Industry consensus: spares concentrated at hub bases; spokes get zero
       [Airliners.net forums; View from the Wing]

2. PARKED / AVAILABLE AIRCRAFT FROM CHAINS
   Aircraft whose last scheduled leg in the synthetic tail-number chains ends
   at least 90 minutes before the scenario window closes.  These are aircraft
   that are sitting at a gate with nothing scheduled and can be pressed into
   recovery service without cancelling anything.

   These are "soft" spares: available but not pre-positioned for immediate
   dispatch.

Output: synthesized/<scenario>/spare_aircraft.json
Output: synthesized/spare_aircraft_summary.json
"""

import json
import os
from collections import defaultdict, Counter
from datetime import datetime, timezone, timedelta

# ---------------------------------------------------------------------------
# Model parameters
# ---------------------------------------------------------------------------

# Departures in 18h window -> dedicated hot spares
DEP_TO_SPARES = [
    (200, 5),
    (100, 4),
    ( 50, 3),
    ( 25, 2),
    ( 10, 1),
    (  0, 0),
]

# Parked aircraft filters:
#   - Chain must have >= 2 legs (proves the aircraft was actively scheduled;
#     single-leg chains are usually mid-day aircraft whose next leg is outside
#     the 18h window, not genuinely parked)
#   - Last leg must land >= 4 hours before window end (conservative: if an
#     aircraft has 4+ hours with nothing scheduled we have high confidence
#     it's genuinely done for the day within this window)
#   - Last leg must land at an airport where that airline has >= 10 departures
#     (spares parked at tiny spoke airports are not useful for recovery)
MIN_CHAIN_LEGS = 2
MIN_IDLE_BEFORE_WINDOW_END_MIN = 240   # 4 hours
MIN_AIRLINE_DEPS_AT_AIRPORT = 10


def deps_to_spares(n_deps: int) -> int:
    for threshold, spares in DEP_TO_SPARES:
        if n_deps >= threshold:
            return spares
    return 0


def flight_key(f: dict) -> str:
    return f"{f['flight_number']}|{f['take_off_time']}|{f['origin_airport_icao']}"


def get_prefix(flight_number: str) -> str:
    return flight_number[:3] if flight_number[:3].isalpha() else "NREG"


# ---------------------------------------------------------------------------
# Compute dedicated hot spares
# ---------------------------------------------------------------------------

def compute_dedicated_spares(flights: list[dict]) -> dict:
    """
    Returns: {airport: {airline_prefix: n_spares, ..., '_total': N}}
    """
    dep_counts: dict[str, Counter] = defaultdict(Counter)
    for f in flights:
        prefix = get_prefix(f["flight_number"])
        dep_counts[f["origin_airport_icao"]][prefix] += 1

    result = {}
    for airport, counts in dep_counts.items():
        entry = {}
        total = 0
        for prefix, n_deps in counts.items():
            if prefix == "NREG":
                continue   # N-registered GA/bizjet — no structured spare program
            n_spare = deps_to_spares(n_deps)
            if n_spare > 0:
                entry[prefix] = {"departures": n_deps, "dedicated_spares": n_spare}
                total += n_spare
        if total > 0:
            entry["_total_dedicated"] = total
            result[airport] = entry

    return result


# ---------------------------------------------------------------------------
# Compute parked aircraft from tail-number chains
# ---------------------------------------------------------------------------

def compute_parked_aircraft(
    flights: list[dict],
    chains: list[dict],
    window_end_iso: str,
) -> dict:
    """
    Returns: {airport: [list of {tail_number, flight_number, landed_at, idle_min}]}

    Filters (all must pass):
      - Chain has >= MIN_CHAIN_LEGS legs  (single-leg = probably mid-day, not end-of-day)
      - Last leg lands >= MIN_IDLE_BEFORE_WINDOW_END_MIN before window end
      - Last leg lands at airport where that airline has >= MIN_AIRLINE_DEPS_AT_AIRPORT
        departures (parked at a meaningful station, not a random spoke)
    """
    window_end = datetime.fromisoformat(window_end_iso)
    cutoff = window_end - timedelta(minutes=MIN_IDLE_BEFORE_WINDOW_END_MIN)

    # Build departure counts per (prefix, airport) for the hub-presence filter
    dep_counts: dict[tuple, int] = defaultdict(int)
    for f in flights:
        prefix = get_prefix(f["flight_number"])
        dep_counts[(prefix, f["origin_airport_icao"])] += 1

    parked: dict[str, list] = defaultdict(list)

    for chain in chains:
        legs = chain["legs"]
        if len(legs) < MIN_CHAIN_LEGS:
            continue

        last_leg = legs[-1]
        t_land = datetime.fromisoformat(last_leg["scheduled_landing_time"])
        if t_land > cutoff:
            continue

        airport = last_leg["destination_airport_icao"]
        prefix  = get_prefix(last_leg["flight_number"])
        if dep_counts.get((prefix, airport), 0) < MIN_AIRLINE_DEPS_AT_AIRPORT:
            continue

        idle_min = int((window_end - t_land).total_seconds() / 60)
        parked[airport].append({
            "tail_number":   chain["tail_number"],
            "flight_number": last_leg["flight_number"],
            "landed_at":     last_leg["scheduled_landing_time"],
            "idle_min":      idle_min,
            "chain_legs":    len(legs),
        })

    # Sort each airport's list by idle time descending (most available first)
    for airport in parked:
        parked[airport].sort(key=lambda x: -x["idle_min"])

    return dict(parked)


# ---------------------------------------------------------------------------
# Per-scenario driver
# ---------------------------------------------------------------------------

def process_scenario(scenario_dir: str, bundle_root: str, synth_root: str) -> dict:
    routes_path = os.path.join(bundle_root, scenario_dir, "routes.json")
    tails_path  = os.path.join(synth_root, scenario_dir, "tail_numbers.json")

    routes_data = json.load(open(routes_path))
    flights     = routes_data["flights"]
    window_end  = routes_data["window_end"]

    tails_data  = json.load(open(tails_path))
    chains      = tails_data["chains"]

    dedicated = compute_dedicated_spares(flights)
    parked    = compute_parked_aircraft(flights, chains, window_end)

    # Merge into per-airport summary
    # Primary metric: dedicated spares (defensible, calibrated to industry data)
    # Secondary annotation: parked aircraft from chains (informational; many
    #   overnight parked aircraft already have next-day departures outside the
    #   18h window, so treat this as an upper bound rather than hard availability)
    all_airports = sorted(set(dedicated) | set(parked))
    airport_summary = {}
    for ap in all_airports:
        ded  = dedicated.get(ap, {})
        par  = parked.get(ap, [])
        n_ded = ded.get("_total_dedicated", 0)
        airport_summary[ap] = {
            "dedicated_spares":           ded,
            "parked_aircraft_annotation": par,   # upper bound; may have next-day duties
            "total_dedicated_spares":     n_ded,
            "parked_count_upper_bound":   len(par),
        }

    # Aggregate stats
    all_dedicated = sum(v["total_dedicated_spares"] for v in airport_summary.values())

    # Top airports by dedicated spares
    top_by_dedicated = sorted(
        [(ap, v) for ap, v in airport_summary.items() if v["total_dedicated_spares"] > 0],
        key=lambda x: -x[1]["total_dedicated_spares"]
    )[:20]

    result = {
        "scenario":   scenario_dir,
        "window_end": window_end,
        "stats": {
            "airports_with_dedicated_spares": sum(
                1 for v in airport_summary.values() if v["total_dedicated_spares"] > 0
            ),
            "total_dedicated_spares_systemwide": all_dedicated,
            "model_note": (
                "Dedicated spares estimated from departure counts per airline per airport. "
                "Rule: 0-9 deps→0, 10-24→1, 25-49→2, 50-99→3, 100-199→4, 200+→5 spares. "
                "Calibrated to ~3-5% system-wide fleet spare ratio (US Airways/BA benchmarks). "
                "Parked aircraft annotation is an upper bound; many have next-day duties "
                "outside this 18h window — compute dynamic ground availability in-app."
            ),
        },
        "airports": airport_summary,
    }
    return result, top_by_dedicated


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    bundle_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    synth_root  = os.path.dirname(os.path.abspath(__file__))

    scenarios = sorted(
        d for d in os.listdir(bundle_root)
        if d.startswith("asked_at_") and os.path.isdir(os.path.join(bundle_root, d))
    )

    all_summaries = []

    for sc in scenarios:
        print(f"Processing {sc} ...", end=" ", flush=True)
        result, top = process_scenario(sc, bundle_root, synth_root)

        sc_out_dir = os.path.join(synth_root, sc)
        os.makedirs(sc_out_dir, exist_ok=True)
        out_path = os.path.join(sc_out_dir, "spare_aircraft.json")
        with open(out_path, "w") as fh:
            json.dump(result, fh, separators=(",", ":"))

        s = result["stats"]
        print(
            f"  {s['airports_with_dedicated_spares']} airports with spares  "
            f"dedicated={s['total_dedicated_spares_systemwide']} systemwide"
        )
        print("  Top 5 by dedicated spares:", ", ".join(
            f"{ap}({v['total_dedicated_spares']})" for ap, v in top[:5]
        ))

        all_summaries.append({"scenario": sc, **s})

    summary_path = os.path.join(synth_root, "spare_aircraft_summary.json")
    with open(summary_path, "w") as fh:
        json.dump(
            {"generated_at": datetime.now(timezone.utc).isoformat(), "scenarios": all_summaries},
            fh, indent=2,
        )

    print(f"\nSummary → {summary_path}")
    print("Done.")


if __name__ == "__main__":
    main()
