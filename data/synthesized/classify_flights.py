"""
Classify each flight in every scenario by flight type.

Output per scenario: synthesized/<scenario>/flight_types.json
Output summary:      synthesized/classification_summary.json

Flight types
------------
passenger_mainline  : Major US scheduled carriers (Southwest, Delta, American, United, etc.)
passenger_regional  : Regional/commuter carriers operating as code-share feeders
passenger_leisure   : Ultra-low-cost carriers with primarily leisure traffic (Allegiant, Sun Country, Frontier)
cargo               : Known all-cargo operators (UPS, FedEx, Atlas, etc.)
business_jet        : Fractional ownership, charter, and private turbine aircraft (N-registered or known bizjet operators)
general_aviation    : Piston / light turboprop GA aircraft (low altitude + low speed, typically N-registered)
unknown             : ICAO prefix not in lookup and heuristics are ambiguous

Classification method precedence
---------------------------------
1. Exact ICAO prefix match (most reliable)
2. N-registration heuristic (altitude + speed)
3. Unknown fallback
"""

import json
import os
from datetime import datetime, timezone

# ---------------------------------------------------------------------------
# ICAO prefix lookup
# Tuple: (flight_type, operator_name)
# Sources: FAA operator list, airline ICAO allocations
# ---------------------------------------------------------------------------
ICAO_PREFIX_MAP: dict[str, tuple[str, str]] = {
    # --- Mainline passenger ---
    "SWA": ("passenger_mainline", "Southwest Airlines"),
    "DAL": ("passenger_mainline", "Delta Air Lines"),
    "AAL": ("passenger_mainline", "American Airlines"),
    "UAL": ("passenger_mainline", "United Airlines"),
    "JBU": ("passenger_mainline", "JetBlue Airways"),
    "NKS": ("passenger_mainline", "Spirit Airlines"),
    "ASA": ("passenger_mainline", "Alaska Airlines"),
    "HAL": ("passenger_mainline", "Hawaiian Airlines"),
    # --- Leisure / ULCC ---
    "FFT": ("passenger_leisure", "Frontier Airlines"),
    "SCX": ("passenger_leisure", "Sun Country Airlines"),
    "AAY": ("passenger_leisure", "Allegiant Air"),
    "MXY": ("passenger_leisure", "Breeze Airways"),
    # --- Regional / commuter ---
    "SKW": ("passenger_regional", "SkyWest Airlines"),
    "ENY": ("passenger_regional", "Envoy Air (American Eagle)"),
    "RPA": ("passenger_regional", "Republic Airways"),
    "EDV": ("passenger_regional", "Endeavor Air"),
    "JIA": ("passenger_regional", "Mesa Airlines"),
    "PDT": ("passenger_regional", "Piedmont Airlines"),
    "QXE": ("passenger_regional", "Horizon Air"),
    "ASH": ("passenger_regional", "Mesa Airlines"),
    "GJS": ("passenger_regional", "GoJet Airlines"),
    "UCA": ("passenger_regional", "CommutAir"),
    "CNS": ("passenger_regional", "Chautauqua Airlines"),
    "VJA": ("passenger_regional", "PSA Airlines"),
    "VTE": ("passenger_regional", "Air Wisconsin"),
    "WUP": ("passenger_regional", "Contour Airlines"),
    "ERY": ("passenger_regional", "Eastern Air Lines"),
    "JSX": ("passenger_regional", "JSX (semi-private)"),
    "KFS": ("passenger_regional", "Key Lime Air"),
    "AMF": ("passenger_regional", "Ameriflight"),        # cargo prop but similar profile
    "FDY": ("passenger_regional", "Freedom Airlines Express"),
    "GPD": ("passenger_regional", "Grand Canyon Airlines"),
    # --- Cargo ---
    "UPS": ("cargo", "UPS Airlines"),
    "FDX": ("cargo", "FedEx Express"),
    "ABX": ("cargo", "ABX Air"),
    "ATN": ("cargo", "Air Transport International"),
    "GTI": ("cargo", "Atlas Air"),
    "CLX": ("cargo", "Cargolux"),
    "NAX": ("cargo", "Northern Air Cargo"),
    "PAC": ("cargo", "Polar Air Cargo"),
    "SFL": ("cargo", "Southern Air Transport"),
    "AFC": ("cargo", "Air Cargo Carriers"),
    "AJT": ("cargo", "Amerijet International"),
    "NCR": ("cargo", "National Airlines"),
    "FFL": ("cargo", "Florida Freight Lines"),
    "CXK": ("cargo", "Cargojet"),
    # --- Business jet / charter / fractional ---
    "EJA": ("business_jet", "NetJets"),
    "LXJ": ("business_jet", "Flexjet"),
    "EJM": ("business_jet", "Executive Jet Management"),
    "JRE": ("business_jet", "Jet Right Executive"),
    "JTL": ("business_jet", "Jet Linx Aviation"),
    "JTZ": ("business_jet", "Jet Linx Aviation"),
    "WSN": ("business_jet", "Western Air Charter"),
    "SLH": ("business_jet", "Sun Air Charter"),
    "XSR": ("business_jet", "Executive Air Charter"),
    "TCN": ("business_jet", "Transcontinental Charter"),
    "VXP": ("business_jet", "Vexus Air"),
    "TWY": ("business_jet", "Tradewinds Aviation"),
    "KAP": ("business_jet", "Capital Air Service"),
    "N90": ("business_jet", "N90 Charter"),
}


def classify_n_registration(cruise_altitude_ft: int, cruise_speed_kt: int) -> tuple[str, str]:
    """
    Classify an N-registered aircraft by altitude/speed profile.
    N-reg covers everything from a 90-kt Cessna to a 500-kt Gulfstream.
    Turbine jets cruise fast (>=350 kt) and/or high (>=25,000 ft).
    Piston / light turboprop GA stays slower and lower.
    """
    is_turbine = cruise_altitude_ft >= 25_000 or cruise_speed_kt >= 350
    if is_turbine:
        return ("business_jet", "N-registered turbine (bizjet/charter)")
    else:
        return ("general_aviation", "N-registered piston/turboprop (GA)")


def classify_flight(flight: dict) -> dict:
    fn: str = flight["flight_number"]
    prefix = fn[:3] if fn[:3].isalpha() else None
    is_n_reg = fn.startswith("N") and not fn[:3].isalpha()

    if prefix and prefix in ICAO_PREFIX_MAP:
        flight_type, operator_name = ICAO_PREFIX_MAP[prefix]
        method = "icao_prefix"
    elif is_n_reg:
        flight_type, operator_name = classify_n_registration(
            flight["cruise_altitude_ft"], flight["cruise_speed_kt"]
        )
        method = "n_reg_heuristic"
    elif prefix:
        # Unknown ICAO prefix — apply heuristics on speed/altitude.
        # Most unrecognised 3-letter prefixes are small charter/corporate operators;
        # turbine performance (alt >= 20k OR spd >= 300) is a strong signal for bizjet.
        alt = flight["cruise_altitude_ft"]
        spd = flight["cruise_speed_kt"]
        if alt >= 20_000 or spd >= 300:
            flight_type, operator_name = "business_jet", f"Unknown ({prefix}, turbine profile)"
        elif alt < 15_000 and spd < 250:
            flight_type, operator_name = "general_aviation", f"Unknown ({prefix}, low/slow)"
        else:
            flight_type, operator_name = "unknown", f"Unknown ICAO prefix ({prefix})"
        method = "heuristic_fallback"
    else:
        flight_type, operator_name = "unknown", "Unrecognised identifier"
        method = "unrecognised"

    return {
        "flight_number": fn,
        "take_off_time": flight["take_off_time"],
        "origin_airport_icao": flight["origin_airport_icao"],
        "destination_airport_icao": flight["destination_airport_icao"],
        "flight_type": flight_type,
        "operator_name": operator_name,
        "classification_method": method,
    }


def process_scenario(scenario_dir: str, bundle_root: str) -> dict:
    routes_path = os.path.join(bundle_root, scenario_dir, "routes.json")
    data = json.load(open(routes_path))
    flights = data["flights"]

    classified = [classify_flight(f) for f in flights]

    # summary counts
    from collections import Counter
    counts = Counter(c["flight_type"] for c in classified)
    method_counts = Counter(c["classification_method"] for c in classified)

    result = {
        "scenario": scenario_dir,
        "asked_at": data["asked_at"],
        "window_start": data["window_start"],
        "window_end": data["window_end"],
        "total_flights": len(classified),
        "type_counts": dict(counts),
        "method_counts": dict(method_counts),
        "flights": classified,
    }
    return result


def main():
    bundle_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out_root = os.path.dirname(os.path.abspath(__file__))

    scenarios = sorted(
        d for d in os.listdir(bundle_root)
        if d.startswith("asked_at_") and os.path.isdir(os.path.join(bundle_root, d))
    )

    all_summaries = []

    for sc in scenarios:
        print(f"Processing {sc} ...", end=" ", flush=True)
        result = process_scenario(sc, bundle_root)

        # write per-scenario file
        sc_out_dir = os.path.join(out_root, sc)
        os.makedirs(sc_out_dir, exist_ok=True)
        out_path = os.path.join(sc_out_dir, "flight_types.json")
        with open(out_path, "w") as f:
            json.dump(result, f, separators=(",", ":"))

        counts = result["type_counts"]
        print(f"  {result['total_flights']} flights — " +
              ", ".join(f"{k}:{v}" for k, v in sorted(counts.items())))

        all_summaries.append({
            "scenario": sc,
            "asked_at": result["asked_at"],
            "total_flights": result["total_flights"],
            "type_counts": result["type_counts"],
            "method_counts": result["method_counts"],
        })

    # write combined summary
    summary_path = os.path.join(out_root, "classification_summary.json")
    with open(summary_path, "w") as f:
        json.dump({
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "scenarios": all_summaries,
        }, f, indent=2)

    print(f"\nSummary written to {summary_path}")
    print("Done.")


if __name__ == "__main__":
    main()
