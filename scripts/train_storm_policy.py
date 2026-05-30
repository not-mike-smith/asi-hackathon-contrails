#!/usr/bin/env python3
import argparse
import json
import math
import random
from collections import Counter
from pathlib import Path
from typing import Any


ACTIONS = ["no_action", "reroute", "ground_delay", "altitude_change"]
TARGETS = [
    "teacher_added_time_s",
    "teacher_delay_s",
    "teacher_backlog_peak",
    "teacher_total_delay_min",
]


def _load_rows(path: Path) -> list[dict[str, Any]]:
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def _feature_names(rows: list[dict[str, Any]]) -> list[str]:
    return sorted(rows[0]["features"])


def _scale(rows: list[dict[str, Any]], names: list[str]) -> tuple[list[list[float]], dict[str, Any]]:
    means = {}
    scales = {}
    for name in names:
        vals = [float(r["features"].get(name, 0.0)) for r in rows]
        mean = sum(vals) / len(vals)
        var = sum((v - mean) ** 2 for v in vals) / max(1, len(vals) - 1)
        means[name] = mean
        scales[name] = math.sqrt(var) or 1.0
    x = [[(float(r["features"].get(name, 0.0)) - means[name]) / scales[name] for name in names] for r in rows]
    return x, {"mean": means, "scale": scales}


def _softmax(scores: list[float]) -> list[float]:
    m = max(scores)
    exps = [math.exp(s - m) for s in scores]
    total = sum(exps) or 1.0
    return [v / total for v in exps]


def _train_classifier(x: list[list[float]], y: list[int], n_actions: int, epochs: int, lr: float) -> tuple[list[list[float]], list[float]]:
    n_features = len(x[0])
    weights = [[0.0] * n_features for _ in range(n_actions)]
    bias = [0.0] * n_actions
    for _ in range(epochs):
        for xi, yi in zip(x, y):
            probs = _softmax([sum(w * v for w, v in zip(weights[k], xi)) + bias[k] for k in range(n_actions)])
            for k in range(n_actions):
                grad = probs[k] - (1.0 if k == yi else 0.0)
                for j, value in enumerate(xi):
                    weights[k][j] -= lr * grad * value
                bias[k] -= lr * grad
    return weights, bias


def _train_regressor(x: list[list[float]], y: list[float], epochs: int, lr: float) -> dict[str, Any]:
    n_features = len(x[0])
    mean = sum(y) / len(y)
    variance = sum((v - mean) ** 2 for v in y) / max(1, len(y) - 1)
    scale = math.sqrt(variance) or 1.0
    y_scaled = [(v - mean) / scale for v in y]
    weights = [0.0] * n_features
    bias = 0.0
    for _ in range(epochs):
        for xi, yi in zip(x, y_scaled):
            pred = sum(w * v for w, v in zip(weights, xi)) + bias
            grad = pred - yi
            for j, value in enumerate(xi):
                weights[j] -= lr * grad * value
            bias -= lr * grad
    return {"weights": weights, "bias": bias, "target_mean": mean, "target_scale": scale}


def _predict_action(xi: list[float], weights: list[list[float]], bias: list[float]) -> int:
    scores = [sum(w * v for w, v in zip(weights[k], xi)) + bias[k] for k in range(len(weights))]
    return max(range(len(scores)), key=scores.__getitem__)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="data/training/storm_policy_train.jsonl")
    ap.add_argument("--models-dir", default="models")
    ap.add_argument("--epochs", type=int, default=6)
    ap.add_argument("--lr", type=float, default=0.01)
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args()

    rows = _load_rows(Path(args.input))
    if len(rows) < 20:
        raise SystemExit("Need at least 20 training rows")
    rng = random.Random(args.seed)
    rng.shuffle(rows)
    split = max(1, int(len(rows) * 0.8))
    train = rows[:split]
    test = rows[split:]
    names = _feature_names(rows)
    x_all, scaler = _scale(rows, names)
    x_train = x_all[:split]
    x_test = x_all[split:]
    y_train = [ACTIONS.index(r["labels"]["teacher_action"]) for r in train]
    y_test = [ACTIONS.index(r["labels"]["teacher_action"]) for r in test]

    cls_weights, cls_bias = _train_classifier(x_train, y_train, len(ACTIONS), args.epochs, args.lr)
    correct = sum(1 for xi, yi in zip(x_test, y_test) if _predict_action(xi, cls_weights, cls_bias) == yi)
    action_accuracy = correct / max(1, len(y_test))

    regressors = {}
    regression_report = {}
    for target in TARGETS:
        reg = _train_regressor(x_train, [float(r["labels"].get(target, 0.0)) for r in train], args.epochs, args.lr)
        regressors[target] = reg
        errors = []
        for xi, row in zip(x_test, test):
            scaled_pred = sum(w * v for w, v in zip(reg["weights"], xi)) + reg["bias"]
            pred = max(0.0, scaled_pred * reg["target_scale"] + reg["target_mean"])
            errors.append(abs(pred - float(row["labels"].get(target, 0.0))))
        regression_report[target + "_mae"] = sum(errors) / max(1, len(errors))

    models_dir = Path(args.models_dir)
    models_dir.mkdir(parents=True, exist_ok=True)
    with open(models_dir / "storm_policy.pt", "w") as f:
        json.dump({
            "classifier_weights": cls_weights,
            "classifier_bias": cls_bias,
            "regressors": regressors,
        }, f)
    with open(models_dir / "feature_scaler.json", "w") as f:
        json.dump(scaler, f, indent=2)
    with open(models_dir / "feature_schema.json", "w") as f:
        json.dump({"features": names, "actions": ACTIONS, "targets": TARGETS}, f, indent=2)

    report = {
        "rows": len(rows),
        "train_rows": len(train),
        "test_rows": len(test),
        "action_counts": Counter(r["labels"]["teacher_action"] for r in rows),
        "action_accuracy": action_accuracy,
        **regression_report,
    }
    with open(models_dir / "training_report.json", "w") as f:
        json.dump(report, f, indent=2)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
