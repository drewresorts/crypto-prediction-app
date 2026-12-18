"""Grade-estimation engine.

Turns a condition estimate (corner / edge / surface sub-grades plus measured
centering) into a probability distribution over the labels each grading
service would assign. Uncertainty in our own estimate and grader-to-grader
inconsistency are both modelled by Monte Carlo sampling, so the output reads
"PSA: 62% chance of a 9, 25% chance of a 10, ..." instead of a single number.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
SERVICES = ("PSA", "CGC", "BGS", "SGC", "TAG")

# Spread of a grader's judgement around the "true" condition, on the 10-point scale.
GRADER_SIGMA = 0.2
DEFAULT_SAMPLES = 4000


@lru_cache(maxsize=None)
def load_config(name: str) -> dict:
    with open(CONFIG_DIR / name, "r", encoding="utf-8") as fh:
        return json.load(fh)


@dataclass
class ConditionEstimate:
    """Our best guess of the card's condition and how sure we are about it.

    Sub-grades use a BGS-like 1-10 scale (10 = flawless under magnification,
    9.5 = gem mint, 9 = mint, 8 = near mint-mint, ...). Centering values are the
    larger border's share of the worst axis: 0.55 means 55/45.
    """

    corners: float
    edges: float
    surface: float
    centering_front: float
    centering_back: Optional[float] = None
    corners_sigma: float = 0.5
    edges_sigma: float = 0.5
    surface_sigma: float = 0.5
    centering_front_sigma: float = 0.02
    centering_back_sigma: float = 0.04

    def resolved_back(self) -> float:
        # Pokemon backs are usually less critical (looser tolerances); when we
        # have no back photo assume a typical 60/40 with wide uncertainty.
        return 0.60 if self.centering_back is None else self.centering_back

    def resolved_back_sigma(self) -> float:
        return 0.08 if self.centering_back is None else self.centering_back_sigma


def condition_score(corners, edges, surface):
    """Blend of worst and average attribute; graders weigh the worst flaw heavily."""
    stack = np.stack([np.asarray(corners, float), np.asarray(edges, float), np.asarray(surface, float)])
    return 0.55 * stack.min(axis=0) + 0.45 * stack.mean(axis=0)


def label_value(label: str) -> float:
    """Numeric value of a label, with special 10s ranked above a plain 10."""
    if label.startswith("Black Label"):
        return 10.2
    if label.startswith("Pristine"):
        return 10.1
    match = re.search(r"(\d+(?:\.\d+)?)\s*$", label)
    return float(match.group(1)) if match else 0.0


def is_gem(label: str) -> bool:
    return label_value(label) >= 10.0


def _first_index(conditions: np.ndarray) -> np.ndarray:
    """Index of the first True along axis 0 (rows ordered best -> worst)."""
    any_true = conditions.any(axis=0)
    idx = conditions.argmax(axis=0)
    return np.where(any_true, idx, conditions.shape[0] - 1)


def _centering_index(rows: List[list], front: np.ndarray, back: np.ndarray) -> np.ndarray:
    conds = np.stack([(front <= r[1] + 1e-9) & (back <= r[2] + 1e-9) for r in rows])
    return _first_index(conds)


def _threshold_service(std: dict, c, e, s, front, back, rng, grader_sigma) -> np.ndarray:
    bias = std.get("bias", {})
    q = condition_score(c + bias.get("corners", 0.0), e + bias.get("edges", 0.0), s + bias.get("surface", 0.0))
    if grader_sigma:
        q = q + rng.normal(0.0, grader_sigma, size=q.shape)
    labels = [t[0] for t in std["thresholds"]]
    q_idx = _first_index(np.stack([q >= t[1] for t in std["thresholds"]]))
    rows = std["centering"]
    cap_rows_idx = _centering_index(rows, front, back)
    cap_idx = np.array([labels.index(r[0]) for r in rows])[cap_rows_idx]
    final = np.maximum(q_idx, cap_idx)
    return np.array(labels, dtype=object)[final]


def _round_half(x: np.ndarray) -> np.ndarray:
    return np.clip(np.round(x * 2.0) / 2.0, 1.0, 10.0)


def bgs_subgrades(std: dict, c, e, s, front, back, rng=None, grader_sigma=0.0) -> Dict[str, np.ndarray]:
    bias = std.get("bias", {})

    def noise(shape):
        if rng is None or not grader_sigma:
            return 0.0
        return rng.normal(0.0, grader_sigma, size=shape)

    c = np.asarray(c, float)
    subs = {
        "corners": _round_half(c + bias.get("corners", 0.0) + noise(c.shape)),
        "edges": _round_half(np.asarray(e, float) + bias.get("edges", 0.0) + noise(c.shape)),
        "surface": _round_half(np.asarray(s, float) + bias.get("surface", 0.0) + noise(c.shape)),
    }
    rows = std["centering_subgrade"]
    idx = _centering_index(rows, np.asarray(front, float), np.asarray(back, float))
    subs["centering"] = np.array([float(r[0]) for r in rows])[idx]
    return subs


def _bgs_labels(subs: Dict[str, np.ndarray]) -> np.ndarray:
    stack = np.stack([subs["centering"], subs["corners"], subs["edges"], subs["surface"]])
    mean = stack.mean(axis=0)
    low = stack.min(axis=0)
    overall = np.floor(mean * 2.0 + 0.49) / 2.0
    overall = np.minimum(overall, low + 1.0)
    tens = (stack == 10.0).sum(axis=0)
    out = np.empty(overall.shape, dtype=object)
    for i, (ov, nt, lo) in enumerate(zip(overall.ravel(), tens.ravel(), low.ravel())):
        if nt == 4:
            out.flat[i] = "Black Label 10"
        elif nt == 3 and lo >= 9.5:
            out.flat[i] = "Pristine 10"
        else:
            ov = min(float(ov), 9.5)
            out.flat[i] = ("%g" % ov)
    return out


def _bgs_service(std: dict, c, e, s, front, back, rng, grader_sigma) -> np.ndarray:
    return _bgs_labels(bgs_subgrades(std, c, e, s, front, back, rng, grader_sigma))


def label_order(service: str) -> List[str]:
    std = load_config("grading_standards.json")[service]
    if std["scale"] == "subgrades":
        return ["Black Label 10", "Pristine 10"] + ["%g" % (x / 2.0) for x in range(19, 1, -1)]
    return [t[0] for t in std["thresholds"]]


def tag_score(est: ConditionEstimate) -> int:
    """Rough equivalent of TAG's 1-1000 score, for display only."""
    std = load_config("grading_standards.json")["TAG"]
    b = std.get("bias", {})
    q = float(condition_score(est.corners + b.get("corners", 0), est.edges + b.get("edges", 0),
                              est.surface + b.get("surface", 0)))
    cent = 10.0 - max(0.0, est.centering_front - 0.5) * 20.0 - max(0.0, est.resolved_back() - 0.5) * 5.0
    return int(round(np.clip(0.8 * q + 0.2 * cent, 0.0, 10.0) * 100))


def _sample(est: ConditionEstimate, n: int, rng: np.random.Generator):
    def draw(mu, sigma, lo, hi):
        return np.clip(rng.normal(mu, sigma, size=n), lo, hi)

    return (
        draw(est.corners, est.corners_sigma, 1.0, 10.0),
        draw(est.edges, est.edges_sigma, 1.0, 10.0),
        draw(est.surface, est.surface_sigma, 1.0, 10.0),
        draw(est.centering_front, est.centering_front_sigma, 0.5, 1.0),
        draw(est.resolved_back(), est.resolved_back_sigma(), 0.5, 1.0),
    )


def point_grade(service: str, est: ConditionEstimate) -> str:
    """The label the service would give if our estimate were exactly right."""
    std = load_config("grading_standards.json")[service]
    args = (np.array([est.corners]), np.array([est.edges]), np.array([est.surface]),
            np.array([est.centering_front]), np.array([est.resolved_back()]))
    if std["scale"] == "subgrades":
        return str(_bgs_service(std, *args, None, 0.0)[0])
    return str(_threshold_service(std, *args, None, 0.0)[0])


def simulate(est: ConditionEstimate, n: int = DEFAULT_SAMPLES, seed: int = 7,
             grader_sigma: float = GRADER_SIGMA) -> Dict[str, dict]:
    """Probability distribution over each service's grade labels."""
    standards = load_config("grading_standards.json")
    rng = np.random.default_rng(seed)
    samples = _sample(est, n, rng)
    results: Dict[str, dict] = {}
    for service in SERVICES:
        std = standards[service]
        fn = _bgs_service if std["scale"] == "subgrades" else _threshold_service
        labels = fn(std, *samples, rng, grader_sigma)
        uniq, counts = np.unique(labels.astype(str), return_counts=True)
        probs = {str(u): float(cnt) / n for u, cnt in zip(uniq, counts)}
        order = label_order(service)
        dist = [{"label": lab, "prob": round(probs[lab], 4)} for lab in order if probs.get(lab, 0.0) >= 0.005]
        most_likely = max(probs.items(), key=lambda kv: kv[1])[0]
        entry = {
            "distribution": dist,
            "probabilities": probs,
            "most_likely": most_likely,
            "point_estimate": point_grade(service, est),
            "expected_grade": round(sum(min(label_value(k), 10.0) * p for k, p in probs.items()), 2),
            "p_gem": round(sum(p for k, p in probs.items() if is_gem(k)), 4),
        }
        if std["scale"] == "subgrades":
            subs = bgs_subgrades(std, np.array([est.corners]), np.array([est.edges]), np.array([est.surface]),
                                 np.array([est.centering_front]), np.array([est.resolved_back()]))
            entry["subgrades"] = {k: float(v[0]) for k, v in subs.items()}
        if service == "TAG":
            entry["score_estimate"] = tag_score(est)
        results[service] = entry
    return results
