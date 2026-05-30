from pathlib import Path

import orjson
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from adaptation_engine import analyze_storm_adaptation
from data_loader import extract_airports, load_trips

DATA_DIR = Path.home() / "Documents" / "hackathon_data_bundle"

app = FastAPI(title="Contrails Flight Viewer")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)


def _orjson_response(data) -> Response:
    return Response(content=orjson.dumps(data), media_type="application/json")


class StormAdaptationRequest(BaseModel):
    current_time_s: float = Field(ge=0)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    radius_m: float = Field(gt=0)
    start_time_s: float | None = Field(default=None, ge=0)
    end_time_s: float | None = Field(default=None, ge=0)
    buffer_m: float = Field(default=18_520.0, ge=0)
    policy_mode: str = Field(default="deterministic_with_ml_annotations")
    ml_override_threshold: float = Field(default=0.95, ge=0, le=1)


@app.get("/api/scenarios")
def list_scenarios():
    names = sorted(
        d.name for d in DATA_DIR.iterdir()
        if d.is_dir() and d.name.startswith("asked_at_")
    )
    return _orjson_response({"scenarios": names})


@app.get("/api/scenarios/{scenario_name}/trips")
def get_trips(scenario_name: str):
    routes_path = DATA_DIR / scenario_name / "routes.json"
    if not routes_path.exists():
        raise HTTPException(status_code=404, detail="Scenario not found")
    payload = load_trips(routes_path)
    return _orjson_response(payload)


@app.get("/api/scenarios/{scenario_name}/airports")
def get_airports(scenario_name: str):
    routes_path = DATA_DIR / scenario_name / "routes.json"
    if not routes_path.exists():
        raise HTTPException(status_code=404, detail="Scenario not found")
    return _orjson_response({"airports": extract_airports(routes_path)})


@app.post("/api/scenarios/{scenario_name}/adaptation")
def get_storm_adaptation(scenario_name: str, req: StormAdaptationRequest):
    routes_path = DATA_DIR / scenario_name / "routes.json"
    if not routes_path.exists():
        raise HTTPException(status_code=404, detail="Scenario not found")
    if req.end_time_s is not None and req.start_time_s is not None and req.end_time_s <= req.start_time_s:
        raise HTTPException(status_code=400, detail="end_time_s must be after start_time_s")

    payload = analyze_storm_adaptation(
        routes_path=routes_path,
        current_time_s=req.current_time_s,
        storm_lat=req.lat,
        storm_lon=req.lon,
        storm_radius_m=req.radius_m,
        storm_start_s=req.start_time_s,
        storm_end_s=req.end_time_s,
        buffer_m=req.buffer_m,
        policy_mode=req.policy_mode,
        ml_override_threshold=req.ml_override_threshold,
    )
    return _orjson_response(payload)


SYNTH_DIR = DATA_DIR / "synthesized"


@app.get("/api/scenarios/{scenario_name}/flight-types")
def get_flight_types(scenario_name: str):
    path = SYNTH_DIR / scenario_name / "flight_types.json"
    if not path.exists():
        return _orjson_response({})
    data = orjson.loads(path.read_bytes())
    lookup = {}
    for f in data.get("flights", []):
        key = f"{f['flight_number']}|{f['take_off_time']}|{f['origin_airport_icao']}"
        lookup[key] = {"flight_type": f["flight_type"], "operator_name": f["operator_name"]}
    return _orjson_response(lookup)


@app.get("/api/scenarios/{scenario_name}/tail-chains")
def get_tail_chains(scenario_name: str):
    path = SYNTH_DIR / scenario_name / "tail_numbers.json"
    if not path.exists():
        return _orjson_response({})
    data = orjson.loads(path.read_bytes())
    lookup = {}
    for key, val in data.get("assignments", {}).items():
        lookup[key] = {
            "chain_position": val["chain_position"],
            "chain_length": val["chain_length"],
            "has_next_leg": val["chain_position"] < val["chain_length"] - 1,
            "turnaround_min_after": val.get("turnaround_min_after"),
        }
    return _orjson_response(lookup)


# Serve frontend — must be last so API routes take priority
app.mount("/", StaticFiles(directory="frontend", html=True), name="static")
