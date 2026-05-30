"""
Assign synthetic tail numbers by chaining flight legs.

A chain is a sequence of flights operated by the same aircraft:
  flight A lands at KORD → same aircraft departs as flight B → lands at KDEN → ...

Algorithm
---------
1. For each (airline_prefix, airport) pair, collect all arrivals and departures.
2. Sort both lists by time. Greedily match each arrival to the earliest
   feasible next departure: same prefix, same airport, turnaround gap within
   the type-specific window (e.g. 30–120 min for mainline pax).
3. Walk the arrival→departure matches to build full chains.
4. Assign tail numbers:
   - N-registered flights: the flight_number IS the FAA registration / tail number.
   - All others: PREFIX-NNNN  (e.g. SWA-0001, DAL-0042, UPS-0007)

Turnaround windows by flight type (minutes)
-------------------------------------------
passenger_mainline  : 30 – 120
passenger_regional  : 25 –  90
passenger_leisure   : 30 – 120
cargo               : 45 – 180
business_jet        : 20 – 120
general_aviation    : 15 –  90
unknown             : 30 – 120

Output per scenario: synthesized/<scenario>/tail_numbers.json
Output summary:      synthesized/tail_number_summary.json
"""

import json
import os
from collections import defaultdict, Counter
from datetime import datetime, timezone

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

TURN_WINDOWS: dict[str, tuple[int, int]] = {
    "passenger_mainline": (30, 120),
    "passenger_regional": (25, 90),
    "passenger_leisure":  (30, 120),
    "cargo":              (45, 180),
    "business_jet":       (20, 120),
    "general_aviation":   (15, 90),
    "unknown":            (30, 120),
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def flight_key(f: dict) -> str:
    return f"{f['flight_number']}|{f['take_off_time']}|{f['origin_airport_icao']}"


def get_prefix(flight_number: str) -> str:
    return flight_number[:3] if flight_number[:3].isalpha() else "NREG"


def is_n_registered(flight_number: str) -> bool:
    return flight_number.startswith("N") and not flight_number[:3].isalpha()


# ---------------------------------------------------------------------------
# Step 1: Greedy leg matching
# ---------------------------------------------------------------------------

def match_legs(
    flights: list[dict],
    type_by_idx: dict[int, str],
) -> dict[int, int]:
    """
    Returns matches: {arrival_flight_idx -> next_departure_flight_idx}

    Sorted-greedy: for each arrival (in landing-time order), pick the
    earliest unmatched departure at the same airport by the same airline
    that falls within the turnaround window.  Departures are pre-sorted so
    we can break early when the gap exceeds max_turn.
    """
    # (prefix, airport) -> sorted list of (time, flight_idx)
    arrivals: dict[tuple, list] = defaultdict(list)
    departures: dict[tuple, list] = defaultdict(list)

    for i, f in enumerate(flights):
        prefix = get_prefix(f["flight_number"])
        t_land = datetime.fromisoformat(f["scheduled_landing_time"])
        t_dep  = datetime.fromisoformat(f["take_off_time"])
        arrivals[(prefix, f["destination_airport_icao"])].append((t_land, i))
        departures[(prefix, f["origin_airport_icao"])].append((t_dep, i))

    for lst in arrivals.values():   lst.sort()
    for lst in departures.values(): lst.sort()

    matches: dict[int, int] = {}
    matched_deps: set[int] = set()

    for (prefix, airport), arr_list in arrivals.items():
        dep_list = departures.get((prefix, airport), [])

        for t_land, arr_idx in arr_list:
            ftype = type_by_idx.get(arr_idx, "unknown")
            min_t, max_t = TURN_WINDOWS.get(ftype, (30, 120))

            for t_dep, dep_idx in dep_list:
                if dep_idx in matched_deps:
                    continue
                gap = (t_dep - t_land).total_seconds() / 60.0
                if gap < min_t:
                    continue
                if gap > max_t:
                    break  # dep_list is sorted; all later entries are even longer
                matches[arr_idx] = dep_idx
                matched_deps.add(dep_idx)
                break

    return matches


# ---------------------------------------------------------------------------
# Step 2: Build chains from matches
# ---------------------------------------------------------------------------

def build_chains(n_flights: int, matches: dict[int, int]) -> list[list[int]]:
    """
    Walk arrival→departure links to build ordered chains.
    A chain head is any flight that no other flight's arrival points to.
    """
    pointed_to = set(matches.values())
    visited: set[int] = set()
    chains: list[list[int]] = []

    for i in range(n_flights):
        if i in visited or i in pointed_to:
            continue
        # i is a chain head
        chain = [i]
        visited.add(i)
        cur = i
        while cur in matches:
            nxt = matches[cur]
            if nxt in visited:
                break
            chain.append(nxt)
            visited.add(nxt)
            cur = nxt
        chains.append(chain)

    return chains


# ---------------------------------------------------------------------------
# Step 3: Assign tail numbers
# ---------------------------------------------------------------------------

def assign_tail_numbers(
    flights: list[dict],
    chains: list[list[int]],
) -> tuple[dict, list]:
    """
    Returns
    -------
    assignments : dict
        { flight_key -> {tail_number, chain_id, chain_position, chain_length,
                         turnaround_min_after} }
        turnaround_min_after: ground time (minutes) before the NEXT leg, or null.

    chain_records : list of dicts
        Full chain info for cascade analysis.
    """
    prefix_counters: Counter = Counter()
    assignments: dict = {}
    chain_records: list = []

    for chain in chains:
        first_flight = flights[chain[0]]

        if is_n_registered(first_flight["flight_number"]):
            # FAA registration number == tail number for GA / bizjets
            tail = first_flight["flight_number"]
        else:
            prefix = get_prefix(first_flight["flight_number"])
            prefix_counters[prefix] += 1
            tail = f"{prefix}-{prefix_counters[prefix]:04d}"

        legs = []
        for pos, idx in enumerate(chain):
            f = flights[idx]
            key = flight_key(f)

            # Ground time before next leg (turnaround)
            turnaround_min = None
            if pos < len(chain) - 1:
                next_f = flights[chain[pos + 1]]
                t_land = datetime.fromisoformat(f["scheduled_landing_time"])
                t_next_dep = datetime.fromisoformat(next_f["take_off_time"])
                turnaround_min = round((t_next_dep - t_land).total_seconds() / 60)

            assignments[key] = {
                "tail_number":        tail,
                "chain_id":           tail,
                "chain_position":     pos,
                "chain_length":       len(chain),
                "turnaround_min_after": turnaround_min,
            }
            legs.append({
                "flight_number":          f["flight_number"],
                "take_off_time":          f["take_off_time"],
                "scheduled_landing_time": f["scheduled_landing_time"],
                "origin_airport_icao":    f["origin_airport_icao"],
                "destination_airport_icao": f["destination_airport_icao"],
                "cruise_altitude_ft":     f["cruise_altitude_ft"],
                "chain_position":         pos,
                "turnaround_min_after":   turnaround_min,
            })

        chain_records.append({"tail_number": tail, "legs": legs})

    return assignments, chain_records


# ---------------------------------------------------------------------------
# Per-scenario driver
# ---------------------------------------------------------------------------

def process_scenario(scenario_dir: str, bundle_root: str, synth_root: str) -> dict:
    routes_path = os.path.join(bundle_root, scenario_dir, "routes.json")
    types_path  = os.path.join(synth_root, scenario_dir, "flight_types.json")

    flights    = json.load(open(routes_path))["flights"]
    types_data = json.load(open(types_path))

    # Build type lookup: flight_key -> flight_type
    type_by_key = {
        f"{t['flight_number']}|{t['take_off_time']}|{t['origin_airport_icao']}": t["flight_type"]
        for t in types_data["flights"]
    }
    type_by_idx = {i: type_by_key.get(flight_key(f), "unknown") for i, f in enumerate(flights)}

    matches      = match_legs(flights, type_by_idx)
    chains       = build_chains(len(flights), matches)
    assignments, chain_records = assign_tail_numbers(flights, chains)

    # Stats
    lengths = [len(c) for c in chains]
    length_dist = Counter(lengths)
    chained_flights = sum(1 for l in lengths if l > 1) * 1  # count of flights in multi-leg chains
    # More precisely: count flights whose chain_length > 1
    chained_flights = sum(
        info["chain_length"] for info in assignments.values()
        if info["chain_length"] > 1
    ) // max(1, 1)  # just sum chain_length for multi-leg, then divide would double-count
    # Simpler:
    chained_flights = sum(l for l in lengths if l > 1)

    result = {
        "scenario": scenario_dir,
        "stats": {
            "total_flights":           len(flights),
            "total_chains":            len(chains),
            "flights_in_multi_leg_chains": chained_flights,
            "single_leg_aircraft":     sum(1 for l in lengths if l == 1),
            "avg_chain_length":        round(sum(lengths) / max(len(lengths), 1), 2),
            "max_chain_length":        max(lengths),
            "chain_length_distribution": {str(k): v for k, v in sorted(length_dist.items())},
            "matches_made":            len(matches),
        },
        "assignments": assignments,
        "chains":      chain_records,
    }
    return result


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
        result = process_scenario(sc, bundle_root, synth_root)

        sc_out_dir = os.path.join(synth_root, sc)
        os.makedirs(sc_out_dir, exist_ok=True)
        out_path = os.path.join(sc_out_dir, "tail_numbers.json")
        with open(out_path, "w") as fh:
            json.dump(result, fh, separators=(",", ":"))

        s = result["stats"]
        print(
            f"  {s['total_flights']} flights → {s['total_chains']} chains  "
            f"(avg {s['avg_chain_length']} legs, max {s['max_chain_length']}, "
            f"{s['flights_in_multi_leg_chains']} flights chained)"
        )
        all_summaries.append({"scenario": sc, **s})

    summary_path = os.path.join(synth_root, "tail_number_summary.json")
    with open(summary_path, "w") as fh:
        json.dump(
            {"generated_at": datetime.now(timezone.utc).isoformat(), "scenarios": all_summaries},
            fh, indent=2,
        )

    print(f"\nSummary written to {summary_path}")
    print("Done.")


if __name__ == "__main__":
    main()
