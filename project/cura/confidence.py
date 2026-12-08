"""Confidence-aware reasoning: combine retrieval, consistency and verification signals into one score."""
import json
import math
import os
from dataclasses import dataclass

import numpy as np


def _clip(x: float) -> float:
    return float(min(max(x, 0.0), 1.0))


def _scale(x: float, lo: float, hi: float) -> float:
    return _clip((x - lo) / (hi - lo))


@dataclass
class ConfidenceFeatures:
    retrieval: float     # strength of the best evidence
    coverage: float      # how many relevant passages were found
    consistency: float   # agreement between the answer and resampled answers
    support: float       # share of claims the evidence supports

    def as_list(self) -> list[float]:
        return [self.retrieval, self.coverage, self.consistency, self.support]


FEATURE_NAMES = ["retrieval", "coverage", "consistency", "support"]
DEFAULT_WEIGHTS = [0.30, 0.10, 0.25, 0.35]


def features(similarities: list[float], top_k: int, answer_vec: list[float] | None,
             sample_vecs: list[list[float]], support_ratio: float) -> ConfidenceFeatures:
    top = sorted(similarities, reverse=True)[:3]
    retrieval = _scale(float(np.mean(top)), 0.30, 0.75) if top else 0.0
    coverage = _clip(len(similarities) / max(top_k, 1))
    if answer_vec is not None and sample_vecs:
        a = np.asarray(answer_vec)
        cos = [float(np.dot(a, s) / (np.linalg.norm(a) * np.linalg.norm(s) + 1e-9)) for s in map(np.asarray, sample_vecs)]
        consistency = _scale(float(np.mean(cos)), 0.50, 0.95)
    else:
        consistency = 0.5  # unknown: neutral
    return ConfidenceFeatures(retrieval, coverage, consistency, _clip(support_ratio))


class ConfidenceScorer:
    """Weighted score by default; a logistic calibration fitted on labelled data replaces it when present."""

    def __init__(self, calibration_file: str, high: float, moderate: float):
        self.high, self.moderate = high, moderate
        self.calibration = None
        if calibration_file and os.path.exists(calibration_file):
            with open(calibration_file, encoding="utf-8") as f:
                self.calibration = json.load(f)

    @property
    def calibrated(self) -> bool:
        return self.calibration is not None

    def score(self, f: ConfidenceFeatures) -> float:
        x = f.as_list()
        if self.calibration:
            z = self.calibration["bias"] + sum(w * v for w, v in zip(self.calibration["weights"], x))
            return round(1.0 / (1.0 + math.exp(-z)), 3)
        return round(sum(w * v for w, v in zip(DEFAULT_WEIGHTS, x)), 3)

    def band(self, s: float) -> str:
        return "High" if s >= self.high else "Moderate" if s >= self.moderate else "Low"
