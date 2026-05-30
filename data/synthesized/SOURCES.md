# Synthesized Data — Sources and Methodology

All files in this directory were derived from **publicly available** aviation data sources.
None of ASI's proprietary scenario data (routes, weather grids, sectors) is included here.
Per-scenario output files that reproduce ASI flight identifiers (`flight_types.json`,
`tail_numbers.json`, `spare_aircraft.json`) are intentionally excluded and can be regenerated
locally by running the scripts against an ASI data bundle.

---

## Flight Classification (`classify_flights.py`)

Classifies each flight as passenger_mainline, passenger_regional, cargo, business_jet,
general_aviation, or passenger_leisure.

**Sources:**
- **ICAO 3-letter airline designators**: FAA Air Traffic Organization, Order JO 7340.2
  ("Contractions"), publicly published. Maps prefix (e.g. AAL, DAL, UPS) to operator and
  service type.
- **N-number registration format**: FAA Civil Aviation Registry (publicly searchable at
  registry.faa.gov). N-registered flights (general aviation / bizjet) are identified by their
  flight_number, then classified by altitude/speed heuristics.
- **Altitude/speed thresholds for bizjet classification**: Derived from FAA Type Certificate
  Data Sheets and manufacturer-published performance data. Turbine aircraft cruising above
  25,000 ft or above 350 kt are classified as business jets.

---

## Airport Metadata (`build_airports.py` → `airports.json`)

Covers all 1,850 unique airports that appear across the 11 ASI scenarios, with curated
metadata for the ~215 airports that handle meaningful traffic.

**Sources:**
- **Hub classification** (large_hub / medium_hub / small_hub / nonhub_primary):
  FAA National Plan of Integrated Airport Systems (NPIAS), most recent public report.
  Thresholds: large_hub ≥ 1% of national enplanements, medium_hub 0.25–1%,
  small_hub 0.05–0.25%.
- **Cargo hub designations**: FedEx and UPS public operational disclosures and investor
  presentations; Amazon Air public reporting. Primary hubs: KMEM (FedEx), KSDF (UPS),
  KCVG (Amazon/DHL).
- **Airport coordinates**: Derived from flight waypoints in the ASI data, cross-referenced
  against publicly known airport locations. Accurate to ~100 m for major airports.
- **Weather sensitivity profiles**: NOAA/NWS historical severe weather climatology;
  thunderstorm climatology (KATL, KORD, KDFW, KDEN), fog climatology (KSFO, KBOS, KJFK),
  winter storm climatology (KORD, KDEN, KMSP).
- **Bizjet reliever airports**: FAA NPIAS reliever airport designation program.

---

## Spare Aircraft Estimates (`compute_spare_aircraft.py`)

Estimates the number of dedicated hot-spare aircraft each airline maintains at each station,
based on departure volume.

**Sources:**
- **Fleet spare ratio benchmarks**: US Airways 2004 10-K SEC filing (13 spares / 300 mainline
  aircraft ≈ 4.3%); British Airways public annual report (approximately 6 spare aircraft at
  LHR). Calibrated to a 3–5% system-wide spare ratio.
- **Step-function model**: 0–9 departures → 0 spares; 10–24 → 1; 25–49 → 2; 50–99 → 3;
  100–199 → 4; 200+ → 5. Designed to match the above benchmarks at aggregate level.
- **FAA Part 121 operational requirements**: 14 CFR Part 121 (publicly available federal
  regulation) — informs minimum fleet reserves and duty/rest cycles.

---

## Synthetic Tail Number Chains (`assign_tail_numbers.py`)

Reconstructs probable aircraft routing by greedily chaining arrivals to departures at the
same (airline, airport) pair within realistic turnaround windows.

**Sources:**
- **Turnaround time windows**: FAA Part 121 minimum ground times and industry-standard
  gate turnaround data (mainline 30–120 min, regional 25–90 min, cargo 45–180 min,
  bizjet 20–120 min, GA 15–90 min).
- No external dataset required — the algorithm operates purely on the ASI flight schedule
  structure. Output tail numbers (e.g. SWA-0001) are synthetic identifiers, not real FAA
  registrations.
