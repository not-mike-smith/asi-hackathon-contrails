"""
Build synthesized/airports.json — one record per airport found across all scenarios.

Fields per airport
------------------
icao                 : 4-letter ICAO code
name                 : Full airport name (null if unknown)
city                 : City served (null if unknown)
state                : 2-letter US state abbreviation (null if unknown)
lat                  : Latitude derived from flight waypoints
lon                  : Longitude derived from flight waypoints
faa_hub_category     : large_hub | medium_hub | small_hub | nonhub_primary
                       | general_aviation | cargo_hub | bizjet_reliever
                       (cargo_hub / bizjet_reliever are overlay types, not NPIAS categories)
is_cargo_hub         : bool
cargo_operator       : "FedEx" | "UPS" | "Amazon Air" | "DHL" | "Multi" | null
is_bizjet_reliever   : bool — major GA / charter reliever serving a metro area
airline_hubs         : list of airline prefixes for which this is a named hub/focus city
weather_sensitivity  : list from {thunderstorm, fog, winter}
dominant_airline     : prefix with most departures across all scenarios
total_ops_all_scenarios : sum of arrivals + departures across all 11 scenarios

FAA hub categories (NPIAS 2025-2029, based on CY 2023 enplanements):
  large_hub   >= 1.0% of US annual enplanements   (31 airports)
  medium_hub  0.25 – 1.0%                         (~32 airports)
  small_hub   0.05 – 0.25%                        (~70 airports)
  nonhub_primary  >= 10,000 annual boardings       (~400 airports)
  general_aviation  below commercial threshold

Sources:
  FAA NPIAS 2025-2029 https://www.faa.gov/airports/planning_capacity/npias/current
  FAA Airport Categories https://www.faa.gov/airports/planning_capacity/categories
"""

import json
import os
from collections import Counter, defaultdict

# ---------------------------------------------------------------------------
# Hand-curated airport metadata
# Format: ICAO -> dict with name, city, state, faa_hub_category,
#         is_cargo_hub, cargo_operator, is_bizjet_reliever,
#         airline_hubs, weather_sensitivity
# ---------------------------------------------------------------------------

AIRPORT_META = {

    # ===== FAA LARGE HUBS (31 airports, >= 1% US enplanements) =====

    "KATL": dict(name="Hartsfield-Jackson Atlanta International", city="Atlanta", state="GA",
                 faa_hub_category="large_hub", airline_hubs=["DAL", "SWA"],
                 weather_sensitivity=["thunderstorm"]),
    "KLAX": dict(name="Los Angeles International", city="Los Angeles", state="CA",
                 faa_hub_category="large_hub", airline_hubs=["UAL", "DAL", "AAL", "ASA"],
                 weather_sensitivity=["fog"]),
    "KORD": dict(name="Chicago O'Hare International", city="Chicago", state="IL",
                 faa_hub_category="large_hub", airline_hubs=["UAL", "AAL"],
                 weather_sensitivity=["thunderstorm", "winter"]),
    "KDFW": dict(name="Dallas/Fort Worth International", city="Dallas", state="TX",
                 faa_hub_category="large_hub", airline_hubs=["AAL"],
                 weather_sensitivity=["thunderstorm"]),
    "KDEN": dict(name="Denver International", city="Denver", state="CO",
                 faa_hub_category="large_hub", airline_hubs=["UAL", "SWA", "FFT"],
                 weather_sensitivity=["thunderstorm", "winter"]),
    "KJFK": dict(name="John F. Kennedy International", city="New York", state="NY",
                 faa_hub_category="large_hub", airline_hubs=["JBU", "DAL", "AAL"],
                 weather_sensitivity=["fog", "winter"]),
    "KSFO": dict(name="San Francisco International", city="San Francisco", state="CA",
                 faa_hub_category="large_hub", airline_hubs=["UAL"],
                 weather_sensitivity=["fog"]),
    "KSEA": dict(name="Seattle-Tacoma International", city="Seattle", state="WA",
                 faa_hub_category="large_hub", airline_hubs=["ASA", "DAL"],
                 weather_sensitivity=["fog"]),
    "KMCO": dict(name="Orlando International", city="Orlando", state="FL",
                 faa_hub_category="large_hub", airline_hubs=["SWA", "NKS"],
                 weather_sensitivity=["thunderstorm"]),
    "KLAS": dict(name="Harry Reid International", city="Las Vegas", state="NV",
                 faa_hub_category="large_hub", airline_hubs=["SWA"],
                 weather_sensitivity=[]),
    "KIAH": dict(name="George Bush Intercontinental", city="Houston", state="TX",
                 faa_hub_category="large_hub", airline_hubs=["UAL"],
                 weather_sensitivity=["thunderstorm"]),
    "KBOS": dict(name="Boston Logan International", city="Boston", state="MA",
                 faa_hub_category="large_hub", airline_hubs=["JBU"],
                 weather_sensitivity=["fog", "winter"]),
    "KCLT": dict(name="Charlotte Douglas International", city="Charlotte", state="NC",
                 faa_hub_category="large_hub", airline_hubs=["AAL"],
                 weather_sensitivity=["thunderstorm"]),
    "KPHX": dict(name="Phoenix Sky Harbor International", city="Phoenix", state="AZ",
                 faa_hub_category="large_hub", airline_hubs=["SWA", "AAL"],
                 weather_sensitivity=[]),
    "KLGA": dict(name="LaGuardia Airport", city="New York", state="NY",
                 faa_hub_category="large_hub", airline_hubs=["DAL", "AAL"],
                 weather_sensitivity=["winter"]),
    "KEWR": dict(name="Newark Liberty International", city="Newark", state="NJ",
                 faa_hub_category="large_hub", airline_hubs=["UAL"],
                 weather_sensitivity=["winter"]),
    "KMSP": dict(name="Minneapolis-Saint Paul International", city="Minneapolis", state="MN",
                 faa_hub_category="large_hub", airline_hubs=["DAL"],
                 weather_sensitivity=["thunderstorm", "winter"]),
    "KDTW": dict(name="Detroit Metropolitan Wayne County", city="Detroit", state="MI",
                 faa_hub_category="large_hub", airline_hubs=["DAL"],
                 weather_sensitivity=["thunderstorm", "winter"]),
    "KBWI": dict(name="Baltimore/Washington International Thurgood Marshall", city="Baltimore", state="MD",
                 faa_hub_category="large_hub", airline_hubs=["SWA"],
                 weather_sensitivity=["winter"]),
    "KFLL": dict(name="Fort Lauderdale-Hollywood International", city="Fort Lauderdale", state="FL",
                 faa_hub_category="large_hub", airline_hubs=["JBU", "NKS"],
                 weather_sensitivity=["thunderstorm"]),
    "KPHL": dict(name="Philadelphia International", city="Philadelphia", state="PA",
                 faa_hub_category="large_hub", airline_hubs=["AAL"],
                 weather_sensitivity=["fog", "winter"]),
    "KMDW": dict(name="Chicago Midway International", city="Chicago", state="IL",
                 faa_hub_category="large_hub", airline_hubs=["SWA"],
                 weather_sensitivity=["thunderstorm", "winter"]),
    "KMIA": dict(name="Miami International", city="Miami", state="FL",
                 faa_hub_category="large_hub", airline_hubs=["AAL"],
                 weather_sensitivity=["thunderstorm"]),
    "KSLC": dict(name="Salt Lake City International", city="Salt Lake City", state="UT",
                 faa_hub_category="large_hub", airline_hubs=["DAL"],
                 weather_sensitivity=["winter"]),
    "KDCA": dict(name="Ronald Reagan Washington National", city="Washington", state="DC",
                 faa_hub_category="large_hub", airline_hubs=["AAL"],
                 weather_sensitivity=["winter"]),
    "KIAD": dict(name="Washington Dulles International", city="Washington", state="DC",
                 faa_hub_category="large_hub", airline_hubs=["UAL"],
                 weather_sensitivity=["winter"]),
    "KSAN": dict(name="San Diego International", city="San Diego", state="CA",
                 faa_hub_category="large_hub", airline_hubs=["SWA"],
                 weather_sensitivity=["fog"]),
    "KTPA": dict(name="Tampa International", city="Tampa", state="FL",
                 faa_hub_category="large_hub", airline_hubs=["SWA"],
                 weather_sensitivity=["thunderstorm"]),
    "KPDX": dict(name="Portland International", city="Portland", state="OR",
                 faa_hub_category="large_hub", airline_hubs=["ASA"],
                 weather_sensitivity=["fog"]),
    "KAUS": dict(name="Austin-Bergstrom International", city="Austin", state="TX",
                 faa_hub_category="large_hub", airline_hubs=["SWA"],
                 weather_sensitivity=["thunderstorm"]),
    "KRDU": dict(name="Raleigh-Durham International", city="Raleigh", state="NC",
                 faa_hub_category="large_hub", airline_hubs=[],
                 weather_sensitivity=["thunderstorm"]),

    # ===== FAA MEDIUM HUBS (0.25 – 1.0% of US enplanements) =====

    "KBNA": dict(name="Nashville International", city="Nashville", state="TN",
                 faa_hub_category="medium_hub", airline_hubs=["SWA"],
                 weather_sensitivity=["thunderstorm"]),
    "KDAL": dict(name="Dallas Love Field", city="Dallas", state="TX",
                 faa_hub_category="medium_hub", airline_hubs=["SWA"],
                 weather_sensitivity=["thunderstorm"]),
    "KHOU": dict(name="William P. Hobby Airport", city="Houston", state="TX",
                 faa_hub_category="medium_hub", airline_hubs=["SWA"],
                 weather_sensitivity=["thunderstorm"]),
    "KMCI": dict(name="Kansas City International", city="Kansas City", state="MO",
                 faa_hub_category="medium_hub", airline_hubs=["SWA"],
                 weather_sensitivity=["thunderstorm", "winter"]),
    "KSTL": dict(name="St. Louis Lambert International", city="St. Louis", state="MO",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["thunderstorm", "winter"]),
    "KSMF": dict(name="Sacramento International", city="Sacramento", state="CA",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KCLE": dict(name="Cleveland Hopkins International", city="Cleveland", state="OH",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["thunderstorm", "winter"]),
    "KOAK": dict(name="Oakland International", city="Oakland", state="CA",
                 is_cargo_hub=True, cargo_operator="FedEx",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["fog"]),
    "KSNA": dict(name="John Wayne Airport", city="Orange County", state="CA",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KSJC": dict(name="Norman Y. Mineta San Jose International", city="San Jose", state="CA",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["fog"]),
    "KMKE": dict(name="General Mitchell International", city="Milwaukee", state="WI",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KMSY": dict(name="Louis Armstrong New Orleans International", city="New Orleans", state="LA",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["thunderstorm"]),
    "KPIT": dict(name="Pittsburgh International", city="Pittsburgh", state="PA",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KSAT": dict(name="San Antonio International", city="San Antonio", state="TX",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["thunderstorm"]),
    "KRIC": dict(name="Richmond International", city="Richmond", state="VA",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KTUS": dict(name="Tucson International", city="Tucson", state="AZ",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KABQ": dict(name="Albuquerque International Sunport", city="Albuquerque", state="NM",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KOMA": dict(name="Eppley Airfield", city="Omaha", state="NE",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KCMH": dict(name="John Glenn Columbus International", city="Columbus", state="OH",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KBDL": dict(name="Bradley International", city="Hartford", state="CT",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KPVD": dict(name="T.F. Green Providence Airport", city="Providence", state="RI",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KGRR": dict(name="Gerald R. Ford International", city="Grand Rapids", state="MI",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KFAT": dict(name="Fresno Yosemite International", city="Fresno", state="CA",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KBUR": dict(name="Hollywood Burbank Airport", city="Burbank", state="CA",
                 faa_hub_category="medium_hub", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=[]),
    "KRNO": dict(name="Reno-Tahoe International", city="Reno", state="NV",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KPBI": dict(name="Palm Beach International", city="West Palm Beach", state="FL",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["thunderstorm"]),
    "KELP": dict(name="El Paso International", city="El Paso", state="TX",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KBUF": dict(name="Buffalo Niagara International", city="Buffalo", state="NY",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KTUL": dict(name="Tulsa International", city="Tulsa", state="OK",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["thunderstorm"]),
    "KOKC": dict(name="Will Rogers World Airport", city="Oklahoma City", state="OK",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["thunderstorm"]),
    "KJAX": dict(name="Jacksonville International", city="Jacksonville", state="FL",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["thunderstorm"]),
    "KBHM": dict(name="Birmingham-Shuttlesworth International", city="Birmingham", state="AL",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["thunderstorm"]),
    "KRSW": dict(name="Southwest Florida International", city="Fort Myers", state="FL",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["thunderstorm"]),
    "KBOI": dict(name="Boise Airport", city="Boise", state="ID",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KGEG": dict(name="Spokane International", city="Spokane", state="WA",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KLEX": dict(name="Blue Grass Airport", city="Lexington", state="KY",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KCOS": dict(name="Colorado Springs Airport", city="Colorado Springs", state="CO",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KDSM": dict(name="Des Moines International", city="Des Moines", state="IA",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KGSP": dict(name="Greenville-Spartanburg International", city="Greenville", state="SC",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KCHS": dict(name="Charleston International", city="Charleston", state="SC",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KSAV": dict(name="Savannah/Hilton Head International", city="Savannah", state="GA",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KCHA": dict(name="Chattanooga Metropolitan Airport", city="Chattanooga", state="TN",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KAVL": dict(name="Asheville Regional Airport", city="Asheville", state="NC",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KLNK": dict(name="Lincoln Airport", city="Lincoln", state="NE",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KBZN": dict(name="Bozeman Yellowstone International", city="Bozeman", state="MT",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KASE": dict(name="Aspen/Pitkin County Airport", city="Aspen", state="CO",
                 faa_hub_category="small_hub", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=["winter"]),
    "KMRY": dict(name="Monterey Regional Airport", city="Monterey", state="CA",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=["fog"]),
    "KSBA": dict(name="Santa Barbara Airport", city="Santa Barbara", state="CA",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KSJC": dict(name="Norman Y. Mineta San Jose International", city="San Jose", state="CA",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KONT": dict(name="Ontario International", city="Ontario", state="CA",
                 is_cargo_hub=True, cargo_operator="UPS",
                 faa_hub_category="medium_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KPSP": dict(name="Palm Springs International", city="Palm Springs", state="CA",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KSAN": dict(name="San Diego International", city="San Diego", state="CA",
                 faa_hub_category="large_hub", airline_hubs=[],
                 weather_sensitivity=["fog"]),
    "KPHF": dict(name="Newport News/Williamsburg International", city="Newport News", state="VA",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KNORFOLK": dict(name="Norfolk International", city="Norfolk", state="VA",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KORF": dict(name="Norfolk Island Airport", city="Norfolk", state="VA",
                 faa_hub_category="nonhub_primary", airline_hubs=[],
                 weather_sensitivity=[]),

    # ===== CARGO HUBS =====

    "KMEM": dict(name="Memphis International", city="Memphis", state="TN",
                 faa_hub_category="medium_hub",
                 is_cargo_hub=True, cargo_operator="FedEx",
                 airline_hubs=[], weather_sensitivity=["thunderstorm"]),
    "KSDF": dict(name="Louisville Muhammad Ali International", city="Louisville", state="KY",
                 faa_hub_category="medium_hub",
                 is_cargo_hub=True, cargo_operator="UPS",
                 airline_hubs=[], weather_sensitivity=["thunderstorm"]),
    "KCVG": dict(name="Cincinnati/Northern Kentucky International", city="Cincinnati", state="OH",
                 faa_hub_category="medium_hub",
                 is_cargo_hub=True, cargo_operator="Amazon Air/DHL",
                 airline_hubs=[], weather_sensitivity=["thunderstorm", "winter"]),
    "KIND": dict(name="Indianapolis International", city="Indianapolis", state="IN",
                 faa_hub_category="medium_hub",
                 is_cargo_hub=True, cargo_operator="FedEx",
                 airline_hubs=[], weather_sensitivity=["thunderstorm", "winter"]),
    "KAFW": dict(name="Fort Worth Alliance Airport", city="Fort Worth", state="TX",
                 faa_hub_category="nonhub_primary",
                 is_cargo_hub=True, cargo_operator="FedEx",
                 airline_hubs=[], weather_sensitivity=["thunderstorm"]),
    "KGSO": dict(name="Piedmont Triad International", city="Greensboro", state="NC",
                 faa_hub_category="small_hub",
                 is_cargo_hub=True, cargo_operator="FedEx",
                 airline_hubs=[], weather_sensitivity=[]),
    "KALB": dict(name="Albany International", city="Albany", state="NY",
                 faa_hub_category="small_hub",
                 is_cargo_hub=True, cargo_operator="FedEx",
                 airline_hubs=[], weather_sensitivity=["winter"]),
    "KRFD": dict(name="Chicago Rockford International", city="Rockford", state="IL",
                 faa_hub_category="small_hub",
                 is_cargo_hub=True, cargo_operator="UPS",
                 airline_hubs=[], weather_sensitivity=["winter"]),

    # ===== BIZJET RELIEVER AIRPORTS =====

    "KTEB": dict(name="Teterboro Airport", city="Teterboro", state="NJ",
                 faa_hub_category="general_aviation", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=["winter"]),
    "KHPN": dict(name="Westchester County Airport", city="White Plains", state="NY",
                 faa_hub_category="general_aviation", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=["winter"]),
    "KVNY": dict(name="Van Nuys Airport", city="Van Nuys", state="CA",
                 faa_hub_category="general_aviation", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=[]),
    "KPDK": dict(name="DeKalb-Peachtree Airport", city="Atlanta", state="GA",
                 faa_hub_category="general_aviation", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=["thunderstorm"]),
    "KADS": dict(name="Addison Airport", city="Dallas", state="TX",
                 faa_hub_category="general_aviation", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=["thunderstorm"]),
    "KPAO": dict(name="Palo Alto Airport", city="Palo Alto", state="CA",
                 faa_hub_category="general_aviation", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=["fog"]),
    "KSDL": dict(name="Scottsdale Airport", city="Scottsdale", state="AZ",
                 faa_hub_category="general_aviation", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=[]),
    "KFTY": dict(name="Fulton County Airport", city="Atlanta", state="GA",
                 faa_hub_category="general_aviation", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=["thunderstorm"]),
    "KPWK": dict(name="Chicago Executive Airport", city="Wheeling", state="IL",
                 faa_hub_category="general_aviation", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=["winter"]),
    "KBFI": dict(name="Boeing Field/King County International", city="Seattle", state="WA",
                 faa_hub_category="general_aviation", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=["fog"]),
    "KDVN": dict(name="Davenport Municipal Airport", city="Davenport", state="IA",
                 faa_hub_category="general_aviation", is_bizjet_reliever=False,
                 airline_hubs=[], weather_sensitivity=["winter"]),
    "KACT": dict(name="Waco Regional Airport", city="Waco", state="TX",
                 faa_hub_category="nonhub_primary", airline_hubs=[],
                 weather_sensitivity=["thunderstorm"]),

    # ===== OTHER NOTABLE AIRPORTS (small/medium hubs commonly in data) =====

    "KBZN": dict(name="Bozeman Yellowstone International", city="Bozeman", state="MT",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KTYS": dict(name="McGhee Tyson Airport", city="Knoxville", state="TN",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KPWM": dict(name="Portland International Jetport", city="Portland", state="ME",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KBGR": dict(name="Bangor International", city="Bangor", state="ME",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KALB": dict(name="Albany International", city="Albany", state="NY",
                 faa_hub_category="small_hub", is_cargo_hub=True, cargo_operator="FedEx",
                 airline_hubs=[], weather_sensitivity=["winter"]),
    "KSYR": dict(name="Syracuse Hancock International", city="Syracuse", state="NY",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KBGM": dict(name="Greater Binghamton Airport", city="Binghamton", state="NY",
                 faa_hub_category="nonhub_primary", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KITH": dict(name="Ithaca Tompkins International", city="Ithaca", state="NY",
                 faa_hub_category="nonhub_primary", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KBUR": dict(name="Hollywood Burbank Airport", city="Burbank", state="CA",
                 faa_hub_category="medium_hub", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=[]),
    "KHND": dict(name="Henderson Executive Airport", city="Henderson", state="NV",
                 faa_hub_category="general_aviation", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=[]),
    "KASE": dict(name="Aspen/Pitkin County Airport", city="Aspen", state="CO",
                 faa_hub_category="small_hub", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=["winter"]),
    "KEGE": dict(name="Eagle County Regional Airport", city="Vail", state="CO",
                 faa_hub_category="small_hub", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=["winter"]),
    "KHYA": dict(name="Barnstable Municipal Airport", city="Hyannis", state="MA",
                 faa_hub_category="nonhub_primary", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KACK": dict(name="Nantucket Memorial Airport", city="Nantucket", state="MA",
                 faa_hub_category="nonhub_primary", airline_hubs=[],
                 weather_sensitivity=["winter", "fog"]),
    "KMVY": dict(name="Martha's Vineyard Airport", city="Martha's Vineyard", state="MA",
                 faa_hub_category="nonhub_primary", airline_hubs=[],
                 weather_sensitivity=["fog"]),
    "KPSC": dict(name="Tri-Cities Airport", city="Pasco", state="WA",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KRDM": dict(name="Roberts Field", city="Redmond", state="OR",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=[]),
    "KHLN": dict(name="Helena Regional Airport", city="Helena", state="MT",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KPUW": dict(name="Pullman-Moscow Regional Airport", city="Pullman", state="WA",
                 faa_hub_category="nonhub_primary", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KGRB": dict(name="Austin Straubel International", city="Green Bay", state="WI",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KLIT": dict(name="Bill and Hillary Clinton National Airport", city="Little Rock", state="AR",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=["thunderstorm"]),
    "KBTV": dict(name="Burlington International", city="Burlington", state="VT",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KPIR": dict(name="Pierre Regional Airport", city="Pierre", state="SD",
                 faa_hub_category="nonhub_primary", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KSTP": dict(name="St. Paul Downtown Holman Field", city="St. Paul", state="MN",
                 faa_hub_category="nonhub_primary", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KFSD": dict(name="Sioux Falls Regional Airport", city="Sioux Falls", state="SD",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KMSN": dict(name="Dane County Regional Airport", city="Madison", state="WI",
                 faa_hub_category="small_hub", airline_hubs=[],
                 weather_sensitivity=["winter"]),
    "KORF": dict(name="Norfolk Island Airport", city="Norfolk", state="VA",
                 faa_hub_category="nonhub_primary", airline_hubs=[],
                 weather_sensitivity=[]),
    "KOPF": dict(name="Miami Opa-locka Executive Airport", city="Miami", state="FL",
                 faa_hub_category="general_aviation", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=["thunderstorm"]),
    "KSUS": dict(name="Spirit of St. Louis Airport", city="St. Louis", state="MO",
                 faa_hub_category="general_aviation", is_bizjet_reliever=True,
                 airline_hubs=[], weather_sensitivity=["thunderstorm", "winter"]),
}

# ---------------------------------------------------------------------------
# Supplementary lookup — additional airports with 200+ ops found in data
# ---------------------------------------------------------------------------

AIRPORT_META_SUPPLEMENTARY = {
    # --- Florida leisure / regional ---
    "KSRQ": dict(name="Sarasota Bradenton International",          city="Sarasota",          state="FL", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KPNS": dict(name="Pensacola International",                   city="Pensacola",         state="FL", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KMYR": dict(name="Myrtle Beach International",                city="Myrtle Beach",      state="SC", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KPIE": dict(name="St. Pete-Clearwater International",         city="Clearwater",        state="FL", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KECP": dict(name="Northwest Florida Beaches International",   city="Panama City",       state="FL", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KVPS": dict(name="Destin-Fort Walton Beach Airport",          city="Valparaiso",        state="FL", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KSFB": dict(name="Orlando Sanford International",             city="Sanford",           state="FL", faa_hub_category="small_hub",        airline_hubs=["AAY"], weather_sensitivity=["thunderstorm"]),
    "KEYW": dict(name="Key West International",                    city="Key West",          state="FL", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KTLH": dict(name="Tallahassee International",                 city="Tallahassee",       state="FL", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KPGD": dict(name="Punta Gorda Airport",                      city="Punta Gorda",       state="FL", faa_hub_category="small_hub",        airline_hubs=["AAY"], weather_sensitivity=["thunderstorm"]),
    "KDAB": dict(name="Daytona Beach International",               city="Daytona Beach",     state="FL", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KGNV": dict(name="Gainesville Regional",                      city="Gainesville",       state="FL", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KAPF": dict(name="Naples Municipal Airport",                  city="Naples",            state="FL", faa_hub_category="small_hub",        is_bizjet_reliever=True, weather_sensitivity=["thunderstorm"]),
    "KGPT": dict(name="Gulfport-Biloxi International",             city="Gulfport",          state="MS", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    # --- Southeast / Mid-Atlantic regional ---
    "KHSV": dict(name="Huntsville International",                  city="Huntsville",        state="AL", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KILM": dict(name="Wilmington International",                  city="Wilmington",        state="NC", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KSGF": dict(name="Springfield-Branson National",              city="Springfield",       state="MO", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KCAE": dict(name="Columbia Metropolitan",                     city="Columbia",          state="SC", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KAGS": dict(name="Augusta Regional",                          city="Augusta",           state="GA", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KJAN": dict(name="Jackson-Medgar Wiley Evers International",  city="Jackson",           state="MS", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KBTR": dict(name="Baton Rouge Metropolitan",                  city="Baton Rouge",       state="LA", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KTRI": dict(name="Tri-Cities Regional",                       city="Blountville",       state="TN", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KROA": dict(name="Roanoke-Blacksburg Regional",               city="Roanoke",           state="VA", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KCHO": dict(name="Charlottesville-Albemarle Airport",         city="Charlottesville",   state="VA", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KMOB": dict(name="Mobile Regional",                           city="Mobile",            state="AL", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KSHV": dict(name="Shreveport Regional",                       city="Shreveport",        state="LA", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KEVV": dict(name="Evansville Regional",                       city="Evansville",        state="IN", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KLRD": dict(name="Laredo International",                      city="Laredo",            state="TX", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KHRL": dict(name="Valley International",                      city="Harlingen",         state="TX", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KMFE": dict(name="McAllen Miller International",              city="McAllen",           state="TX", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KCRP": dict(name="Corpus Christi International",              city="Corpus Christi",    state="TX", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KAMA": dict(name="Rick Husband Amarillo International",       city="Amarillo",          state="TX", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KLBB": dict(name="Preston Smith International",               city="Lubbock",           state="TX", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KMAF": dict(name="Midland International Air & Space Port",    city="Midland",           state="TX", faa_hub_category="small_hub",        weather_sensitivity=[]),
    # --- Midwest / Plains regional ---
    "KICT": dict(name="Dwight D. Eisenhower National",             city="Wichita",           state="KS", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KFAR": dict(name="Hector International",                      city="Fargo",             state="ND", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KBIS": dict(name="Bismarck Municipal",                        city="Bismarck",          state="ND", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KRST": dict(name="Rochester International",                   city="Rochester",         state="MN", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KPIA": dict(name="General Downing-Peoria International",      city="Peoria",            state="IL", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KMLI": dict(name="Quad City International",                   city="Moline",            state="IL", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KCID": dict(name="The Eastern Iowa Airport",                  city="Cedar Rapids",      state="IA", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KSBN": dict(name="South Bend International",                  city="South Bend",        state="IN", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KATW": dict(name="Appleton International",                    city="Appleton",          state="WI", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KFWA": dict(name="Fort Wayne International",                  city="Fort Wayne",        state="IN", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KCAK": dict(name="Akron-Canton Airport",                      city="Akron",             state="OH", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KDAY": dict(name="Dayton International",                      city="Dayton",            state="OH", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KLFT": dict(name="Lafayette Regional",                        city="Lafayette",         state="LA", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    # --- Northeast regional ---
    "KROC": dict(name="Greater Rochester International",           city="Rochester",         state="NY", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KMDT": dict(name="Harrisburg International",                  city="Harrisburg",        state="PA", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KABE": dict(name="Lehigh Valley International",               city="Allentown",         state="PA", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KMHT": dict(name="Manchester-Boston Regional",                city="Manchester",        state="NH", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KISP": dict(name="Long Island MacArthur Airport",             city="Islip",             state="NY", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KHVN": dict(name="Tweed-New Haven Airport",                   city="New Haven",         state="CT", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KTVC": dict(name="Cherry Capital Airport",                    city="Traverse City",     state="MI", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KGRB": dict(name="Austin Straubel International",             city="Green Bay",         state="WI", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    # --- Mountain West / Pacific Northwest ---
    "KXNA": dict(name="Northwest Arkansas National",               city="Bentonville",       state="AR", faa_hub_category="small_hub",        weather_sensitivity=["thunderstorm"]),
    "KJAC": dict(name="Jackson Hole Airport",                      city="Jackson",           state="WY", faa_hub_category="small_hub",        is_bizjet_reliever=True, weather_sensitivity=["winter"]),
    "KBIL": dict(name="Billings Logan International",              city="Billings",          state="MT", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KGPI": dict(name="Glacier Park International",                city="Kalispell",         state="MT", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KHLH": dict(name="Helena Regional",                           city="Helena",            state="MT", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KMSO": dict(name="Missoula Montana Airport",                  city="Missoula",          state="MT", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KRAP": dict(name="Rapid City Regional",                       city="Rapid City",        state="SD", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KIDA": dict(name="Idaho Falls Regional",                      city="Idaho Falls",       state="ID", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KSUN": dict(name="Friedman Memorial Airport",                 city="Hailey",            state="ID", faa_hub_category="small_hub",        is_bizjet_reliever=True, weather_sensitivity=["winter"]),
    "KSGU": dict(name="St. George Regional",                       city="St. George",        state="UT", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KGJT": dict(name="Grand Junction Regional",                   city="Grand Junction",    state="CO", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KDRO": dict(name="Durango-La Plata County Airport",           city="Durango",           state="CO", faa_hub_category="small_hub",        weather_sensitivity=["winter"]),
    "KEUG": dict(name="Mahlon Sweet Field",                        city="Eugene",            state="OR", faa_hub_category="small_hub",        weather_sensitivity=["fog"]),
    "KMFR": dict(name="Rogue Valley International-Medford",        city="Medford",           state="OR", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KSTS": dict(name="Charles M. Schulz-Sonoma County Airport",   city="Santa Rosa",        state="CA", faa_hub_category="small_hub",        weather_sensitivity=["fog"]),
    "KSBP": dict(name="San Luis Obispo County Regional",           city="San Luis Obispo",   state="CA", faa_hub_category="small_hub",        weather_sensitivity=["fog"]),
    "KLGB": dict(name="Long Beach Airport",                        city="Long Beach",        state="CA", faa_hub_category="small_hub",        airline_hubs=["SWA"], weather_sensitivity=[]),
    "KCRQ": dict(name="McClellan-Palomar Airport",                 city="Carlsbad",          state="CA", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KSAF": dict(name="Santa Fe Regional",                         city="Santa Fe",          state="NM", faa_hub_category="small_hub",        weather_sensitivity=[]),
    "KPAE": dict(name="Paine Field",                               city="Everett",           state="WA", faa_hub_category="small_hub",        weather_sensitivity=["fog"]),
    # --- Phoenix metro / Southwest leisure ---
    "KIWA": dict(name="Phoenix-Mesa Gateway Airport",              city="Mesa",              state="AZ", faa_hub_category="small_hub",        airline_hubs=["AAY"], weather_sensitivity=[]),
    # --- Utah / Intermountain ---
    "KPVU": dict(name="Provo Municipal Airport",                   city="Provo",             state="UT", faa_hub_category="small_hub",        airline_hubs=["MXY"], weather_sensitivity=["winter"]),
    # --- Bizjet relievers (additional) ---
    "KAPA": dict(name="Centennial Airport",                        city="Englewood",         state="CO", faa_hub_category="general_aviation", is_bizjet_reliever=True, weather_sensitivity=["thunderstorm"]),
    "KBED": dict(name="Laurence G. Hanscom Field",                 city="Bedford",           state="MA", faa_hub_category="general_aviation", is_bizjet_reliever=True, weather_sensitivity=["winter"]),
    "KLUK": dict(name="Cincinnati Municipal Airport (Lunken)",     city="Cincinnati",        state="OH", faa_hub_category="general_aviation", is_bizjet_reliever=True, weather_sensitivity=["winter"]),
    "KPTK": dict(name="Oakland County International",              city="Pontiac",           state="MI", faa_hub_category="general_aviation", is_bizjet_reliever=True, weather_sensitivity=["winter"]),
    "KFTW": dict(name="Fort Worth Meacham International",          city="Fort Worth",        state="TX", faa_hub_category="general_aviation", is_bizjet_reliever=True, weather_sensitivity=["thunderstorm"]),
    "KORL": dict(name="Orlando Executive Airport",                 city="Orlando",           state="FL", faa_hub_category="general_aviation", is_bizjet_reliever=True, weather_sensitivity=["thunderstorm"]),
    "KJWN": dict(name="John Tune Airport",                         city="Nashville",         state="TN", faa_hub_category="general_aviation", is_bizjet_reliever=True, weather_sensitivity=["thunderstorm"]),
    "KBCT": dict(name="Boca Raton Airport",                        city="Boca Raton",        state="FL", faa_hub_category="general_aviation", is_bizjet_reliever=True, weather_sensitivity=["thunderstorm"]),
    "KMKC": dict(name="Charles B. Wheeler Downtown Airport",       city="Kansas City",       state="MO", faa_hub_category="general_aviation", is_bizjet_reliever=True, weather_sensitivity=["thunderstorm"]),
    "KSGR": dict(name="Sugar Land Regional Airport",               city="Sugar Land",        state="TX", faa_hub_category="general_aviation", is_bizjet_reliever=True, weather_sensitivity=["thunderstorm"]),
    "KBJC": dict(name="Rocky Mountain Metropolitan Airport",       city="Broomfield",        state="CO", faa_hub_category="general_aviation", is_bizjet_reliever=True, weather_sensitivity=["thunderstorm"]),
    "KFXE": dict(name="Fort Lauderdale Executive Airport",         city="Fort Lauderdale",   state="FL", faa_hub_category="general_aviation", is_bizjet_reliever=True, weather_sensitivity=["thunderstorm"]),
    "KMMU": dict(name="Morristown Municipal Airport",              city="Morristown",        state="NJ", faa_hub_category="general_aviation", is_bizjet_reliever=True, weather_sensitivity=["winter"]),
}

AIRPORT_META.update(AIRPORT_META_SUPPLEMENTARY)

# Fill in defaults for any airport in AIRPORT_META missing optional keys
_DEFAULTS = dict(is_cargo_hub=False, cargo_operator=None, is_bizjet_reliever=False,
                 airline_hubs=[], weather_sensitivity=[])
for ap, meta in AIRPORT_META.items():
    for k, v in _DEFAULTS.items():
        meta.setdefault(k, v)


# ---------------------------------------------------------------------------
# Ops-based FAA category fallback for airports not in the lookup table.
# These thresholds are calibrated against the 11-scenario aggregate op counts.
# Large/medium hubs should all be in the lookup table above; this fallback
# handles the long tail of smaller airports.
# ---------------------------------------------------------------------------

def ops_to_faa_category(total_ops: int) -> str:
    if total_ops >= 5000:
        return "large_hub"       # should be in lookup; this is a safety net
    if total_ops >= 1500:
        return "medium_hub"
    if total_ops >= 400:
        return "small_hub"
    if total_ops >= 50:
        return "nonhub_primary"
    return "general_aviation"


# ---------------------------------------------------------------------------
# Main builder
# ---------------------------------------------------------------------------

def build_airports(bundle_root: str, synth_root: str) -> None:
    scenarios = sorted(
        d for d in os.listdir(bundle_root)
        if d.startswith("asked_at_") and os.path.isdir(os.path.join(bundle_root, d))
    )

    airport_lats: dict[str, float] = {}
    airport_lons: dict[str, float] = {}
    total_ops: Counter = Counter()
    dep_counts: dict[str, Counter] = defaultdict(Counter)

    for sc in scenarios:
        data = json.load(open(os.path.join(bundle_root, sc, "routes.json")))
        for f in data["flights"]:
            orig, dest = f["origin_airport_icao"], f["destination_airport_icao"]
            total_ops[orig] += 1
            total_ops[dest] += 1
            prefix = f["flight_number"][:3] if f["flight_number"][:3].isalpha() else "NREG"
            dep_counts[orig][prefix] += 1
            if orig not in airport_lats and f["lats"]:
                airport_lats[orig] = round(f["lats"][0], 6)
                airport_lons[orig] = round(f["lons"][0], 6)
            if dest not in airport_lats and f["lats"]:
                airport_lats[dest] = round(f["lats"][-1], 6)
                airport_lons[dest] = round(f["lons"][-1], 6)

    airports = []
    n_from_lookup = 0
    n_from_fallback = 0

    for icao, ops in sorted(total_ops.items(), key=lambda x: -x[1]):
        meta = AIRPORT_META.get(icao)

        # Dominant airline (exclude NREG — not an airline)
        airline_counts = {k: v for k, v in dep_counts[icao].items() if k != "NREG"}
        dominant = max(airline_counts, key=airline_counts.get) if airline_counts else None

        if meta:
            n_from_lookup += 1
            record = {
                "icao":                  icao,
                "name":                  meta.get("name"),
                "city":                  meta.get("city"),
                "state":                 meta.get("state"),
                "lat":                   airport_lats.get(icao),
                "lon":                   airport_lons.get(icao),
                "faa_hub_category":      meta["faa_hub_category"],
                "is_cargo_hub":          meta["is_cargo_hub"],
                "cargo_operator":        meta["cargo_operator"],
                "is_bizjet_reliever":    meta["is_bizjet_reliever"],
                "airline_hubs":          meta["airline_hubs"],
                "weather_sensitivity":   meta["weather_sensitivity"],
                "dominant_airline":      dominant,
                "total_ops_all_scenarios": ops,
            }
        else:
            n_from_fallback += 1
            record = {
                "icao":                  icao,
                "name":                  None,
                "city":                  None,
                "state":                 None,
                "lat":                   airport_lats.get(icao),
                "lon":                   airport_lons.get(icao),
                "faa_hub_category":      ops_to_faa_category(ops),
                "is_cargo_hub":          False,
                "cargo_operator":        None,
                "is_bizjet_reliever":    False,
                "airline_hubs":          [],
                "weather_sensitivity":   [],
                "dominant_airline":      dominant,
                "total_ops_all_scenarios": ops,
            }

        airports.append(record)

    out_path = os.path.join(synth_root, "airports.json")
    with open(out_path, "w") as fh:
        json.dump({
            "total_airports": len(airports),
            "from_curated_lookup": n_from_lookup,
            "from_ops_fallback": n_from_fallback,
            "airports": airports,
        }, fh, separators=(",", ":"))

    print(f"Written: {out_path}")
    print(f"  Total airports: {len(airports)}")
    print(f"  From curated lookup: {n_from_lookup}")
    print(f"  From ops fallback (no name/metadata): {n_from_fallback}")

    # Print tier breakdown
    tiers = Counter(a["faa_hub_category"] for a in airports)
    print("\nTier breakdown:")
    for tier, n in sorted(tiers.items(), key=lambda x: -x[1]):
        print(f"  {tier:20s}: {n}")

    # Print airports in fallback with >= 200 ops (should be in lookup)
    missing_big = [(a["icao"], a["total_ops_all_scenarios"])
                   for a in airports if a["name"] is None and a["total_ops_all_scenarios"] >= 200]
    if missing_big:
        print(f"\nAirports with 200+ ops missing from curated lookup ({len(missing_big)}):")
        for icao, ops in sorted(missing_big, key=lambda x: -x[1]):
            dom = next((a["dominant_airline"] for a in airports if a["icao"] == icao), "?")
            print(f"  {icao}: {ops} ops  dominant={dom}")


if __name__ == "__main__":
    bundle_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    synth_root  = os.path.dirname(os.path.abspath(__file__))
    build_airports(bundle_root, synth_root)
