from pathlib import Path

import orjson
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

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


# Serve frontend — must be last so API routes take priority
app.mount("/", StaticFiles(directory="frontend", html=True), name="static")
