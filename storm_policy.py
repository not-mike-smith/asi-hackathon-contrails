import json
import math
from pathlib import Path
from typing import Any


MODEL_DIR = Path("models")
MODEL_PATH = MODEL_DIR / "storm_policy.pt"
SCALER_PATH = MODEL_DIR / "feature_scaler.json"
SCHEMA_PATH = MODEL_DIR / "feature_schema.json"
DEFAULT_ACTIONS = ["no_action", "reroute", "ground_delay", "altitude_change"]


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _load_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    with open(path) as f:
        return json.load(f)


def model_available() -> bool:
    return MODEL_PATH.exists() and SCALER_PATH.exists() and SCHEMA_PATH.exists()


def build_features(
    adaptation: dict[str, Any],
    current_time_s: float,
    storm: dict[str, Any],
    backlog: dict[str, Any] | None = None,
) -> dict[str, float]:
    airborne = 1.0 if adaptation.get("status_at_now") == "airborne" else 0.0
    top_airports = (backlog or {}).get("top_airports") or []
    airport_backlog = 0.0
    for rec in top_airports:
        if rec.get("airport") == adaptation.get("origin"):
            airport_backlog = _safe_float(rec.get("backlog_peak"))
            break

    return {
        "flight_status_airborne": airborne,
        "time_to_takeoff_s": _safe_float(adaptation.get("takeoff_s")) - current_time_s,
        "time_to_landing_s": _safe_float(adaptation.get("landing_s")) - current_time_s,
        "time_to_first_conflict_s": _safe_float(adaptation.get("first_conflict_time_s")) - current_time_s,
        "min_distance_to_storm_m": _safe_float(adaptation.get("min_distance_m")),
        "storm_radius_m": _safe_float(storm.get("radius_m")),
        "storm_duration_s": _safe_float(storm.get("end_time_s")) - _safe_float(storm.get("start_time_s")),
        "cruise_altitude_ft": _safe_float(adaptation.get("cruise_altitude_ft")),
        "cruise_speed_kt": _safe_float(adaptation.get("cruise_speed_kt")),
        "route_distance_m": _safe_float(adaptation.get("route_distance_m")),
        "local_origin_backlog": airport_backlog,
        "nearby_flight_density": _safe_float(adaptation.get("nearby_flight_density")),
        "synthetic_tail_chain_position": _safe_float(adaptation.get("synthetic_tail_chain_position")),
        "synthetic_tail_chain_length": _safe_float(adaptation.get("synthetic_tail_chain_length"), 1.0),
        "spare_aircraft_available": _safe_float(adaptation.get("spare_aircraft_available")),
    }


def _vectorize(features: dict[str, float], names: list[str], scaler: dict[str, Any]) -> list[float]:
    means = scaler.get("mean", {})
    scales = scaler.get("scale", {})
    values = []
    for name in names:
        raw = _safe_float(features.get(name))
        mean = _safe_float(means.get(name))
        scale = max(1e-9, _safe_float(scales.get(name), 1.0))
        values.append((raw - mean) / scale)
    return values


def _softmax(scores: list[float]) -> list[float]:
    if not scores:
        return []
    m = max(scores)
    exps = [math.exp(s - m) for s in scores]
    total = sum(exps) or 1.0
    return [v / total for v in exps]


def score_adaptation(
    adaptation: dict[str, Any],
    current_time_s: float,
    storm: dict[str, Any],
    backlog: dict[str, Any] | None = None,
) -> dict[str, Any]:
    model = _load_json(MODEL_PATH)
    scaler = _load_json(SCALER_PATH)
    schema = _load_json(SCHEMA_PATH)
    if not model or not scaler or not schema:
        return {"enabled": False, "action": None, "confidence": None}

    names = list(schema["features"])
    actions = list(schema.get("actions", DEFAULT_ACTIONS))
    x = _vectorize(build_features(adaptation, current_time_s, storm, backlog), names, scaler)

    cls_weights = model.get("classifier_weights", [])
    cls_bias = model.get("classifier_bias", [])
    scores = []
    for idx, weights in enumerate(cls_weights):
        bias = _safe_float(cls_bias[idx] if idx < len(cls_bias) else 0.0)
        scores.append(sum(w * v for w, v in zip(weights, x)) + bias)

    probs = _softmax(scores)
    best_idx = max(range(len(probs)), key=probs.__getitem__) if probs else 0

    regressions: dict[str, float] = {}
    for target, payload in model.get("regressors", {}).items():
        weights = payload.get("weights", [])
        bias = _safe_float(payload.get("bias"))
        target_mean = _safe_float(payload.get("target_mean"))
        target_scale = _safe_float(payload.get("target_scale"), 1.0)
        scaled = sum(w * v for w, v in zip(weights, x)) + bias
        regressions[target] = max(0.0, scaled * target_scale + target_mean)

    return {
        "enabled": True,
        "action": actions[best_idx] if best_idx < len(actions) else None,
        "confidence": round(probs[best_idx], 4) if probs else None,
        "probabilities": {actions[i]: round(p, 4) for i, p in enumerate(probs) if i < len(actions)},
        "cost_estimates": {k: round(v, 2) for k, v in regressions.items()},
    }


def annotate_adaptations_with_policy(
    adaptations: list[dict[str, Any]],
    current_time_s: float,
    storm: dict[str, Any],
    backlog: dict[str, Any] | None,
    policy_mode: str = "deterministic_with_ml_annotations",
    override_threshold: float = 0.95,
) -> list[dict[str, Any]]:
    annotated = []
    for item in adaptations:
        rec = dict(item)
        ml = score_adaptation(rec, current_time_s=current_time_s, storm=storm, backlog=backlog)
        rec["ml"] = ml
        if (
            policy_mode == "ml_override"
            and ml.get("enabled")
            and ml.get("action")
            and ml.get("confidence") is not None
            and ml["confidence"] >= override_threshold
        ):
            rec["deterministic_action"] = rec.get("action")
            rec["action"] = ml["action"]
            rec["policy_override_applied"] = True
        else:
            rec["policy_override_applied"] = False
        annotated.append(rec)
    return annotated
