"""Test C - confidence calibration from Test B results.

Usage: python test_c.py [--label correct|nohalluc] [--dev-frac 0.5]

Label (per CURA-X answer, from the independent judge in Test B):
  correct  : judge correctness >= 4 AND no incorrect claims   (default)
  nohalluc : no incorrect claims
Features are the four pipeline confidence features stored by Test B
(retrieval, coverage, consistency, support). Rows without features are skipped.

The logistic model is fitted on the DEVELOPMENT split only; every reported metric
for both the current weighted score and the calibrated score is on the held-out TEST split.
Outputs (in results/): calibration.json (pipeline format), test_c_metrics.json,
reliability.png
"""
import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.model_selection import train_test_split

WORK = Path(r"C:\cura_data\eval_work")
IN_FILE = WORK / "results" / "test_b.jsonl"
OUT_DIR = WORK / "results"
FEATURES = ["retrieval", "coverage", "consistency", "support"]
DEFAULT_WEIGHTS = [0.30, 0.10, 0.25, 0.35]  # copied from cura/confidence.py
SEED = 42


def label_of(row, kind):
    j = row["cura_x"]["judge"]
    if kind == "nohalluc":
        return int(j["n_incorrect"] == 0)
    return int(j["correctness"] >= 4 and j["n_incorrect"] == 0)


def ece(y, p, bins=10):
    y, p = np.asarray(y, float), np.asarray(p, float)
    edges = np.linspace(0, 1, bins + 1)
    total, out = len(y), 0.0
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (p >= lo) & ((p < hi) if hi < 1 else (p <= hi))
        if m.any():
            out += m.sum() / total * abs(y[m].mean() - p[m].mean())
    return float(out)


def boot(y, p, fn, n=2000):
    rng = np.random.default_rng(SEED)
    vals = []
    for _ in range(n):
        i = rng.integers(0, len(y), len(y))
        if len(set(y[i])) < 2 and fn is roc_auc_score:
            continue
        vals.append(fn(y[i], p[i]))
    return [float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))]


def metrics(y, p):
    y, p = np.asarray(y), np.asarray(p)
    out = {"n": int(len(y)), "positive_rate": float(y.mean()),
           "mean_confidence": float(p.mean()),
           "ece_10bin": ece(y, p), "ece_ci95": boot(y, p, ece),
           "brier": float(brier_score_loss(y, p)), "brier_ci95": boot(y, p, brier_score_loss)}
    if len(set(y)) == 2:
        out["auroc"] = float(roc_auc_score(y, p))
        out["auroc_ci95"] = boot(y, p, roc_auc_score)
    else:
        out["auroc"] = None
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="correct", choices=["correct", "nohalluc"])
    ap.add_argument("--dev-frac", type=float, default=0.5)
    args = ap.parse_args()

    rows = [json.loads(l) for l in open(IN_FILE, encoding="utf-8")]
    rows = [r for r in rows if r["cura_x"].get("features")]
    X = np.array([[r["cura_x"]["features"][k] for k in FEATURES] for r in rows])
    y = np.array([label_of(r, args.label) for r in rows])
    src = [r["source"] for r in rows]
    print(f"rows with features={len(rows)} positives={int(y.sum())} ({y.mean():.2%})")
    if len(set(y)) < 2:
        sys.exit("Label has a single class - cannot fit a calibration. Try --label nohalluc "
                 "or report this as a finding (judge scores are saturated).")

    idx = np.arange(len(rows))
    dev, test = train_test_split(idx, train_size=args.dev_frac, random_state=SEED, stratify=y)

    clf = LogisticRegression(C=1.0, max_iter=1000)
    clf.fit(X[dev], y[dev])
    weights, bias = clf.coef_[0].tolist(), float(clf.intercept_[0])

    p_default = X @ np.array(DEFAULT_WEIGHTS)
    p_cal = clf.predict_proba(X)[:, 1]
    # pipeline applies sigmoid(bias + w.x) rounded to 3 dp - mimic exactly
    p_cal_pipe = np.array([round(1 / (1 + math.exp(-(bias + sum(w * v for w, v in zip(weights, x))))), 3)
                           for x in X])
    assert np.allclose(p_cal, p_cal_pipe, atol=1e-3)

    res = {
        "label": args.label, "n_total": len(rows), "n_dev": len(dev), "n_test": len(test),
        "seed": SEED, "features": FEATURES,
        "calibration": {"weights": weights, "bias": bias},
        "test_split": {
            "default_weighted_score": metrics(y[test], p_default[test]),
            "calibrated_score": metrics(y[test], p_cal[test]),
        },
        "dev_split": {
            "default_weighted_score": metrics(y[dev], p_default[dev]),
            "calibrated_score_in_sample": metrics(y[dev], p_cal[dev]),
        },
        "caveat": "Labels come from an LLM judge scoring against MedQuAD reference answers, "
                  "not from clinicians. Calibrated on one question set; small n.",
    }
    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "calibration.json").write_text(
        json.dumps({"weights": weights, "bias": bias}, indent=2), encoding="utf-8")
    (OUT_DIR / "test_c_metrics.json").write_text(json.dumps(res, indent=2), encoding="utf-8")

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(5, 5))
        ax.plot([0, 1], [0, 1], "k--", lw=1, label="perfect")
        for name, p in (("default weighted", p_default), ("calibrated", p_cal)):
            pt, yt = p[test], y[test]
            edges = np.linspace(0, 1, 6)
            xs, ys = [], []
            for lo, hi in zip(edges[:-1], edges[1:]):
                m = (pt >= lo) & ((pt < hi) if hi < 1 else (pt <= hi))
                if m.sum() >= 2:
                    xs.append(pt[m].mean()); ys.append(yt[m].mean())
            ax.plot(xs, ys, "o-", label=name)
        ax.set_xlabel("Predicted confidence"); ax.set_ylabel("Observed accuracy")
        ax.set_title(f"Reliability (test split, n={len(test)})"); ax.legend()
        fig.tight_layout(); fig.savefig(OUT_DIR / "reliability.png", dpi=150)
    except Exception as e:  # noqa: BLE001
        print("plot skipped:", e)

    for name in ("default_weighted_score", "calibrated_score"):
        m = res["test_split"][name]
        print(f"TEST {name:24s} ECE={m['ece_10bin']:.3f} Brier={m['brier']:.3f} AUROC={m['auroc']}")
    print("weights", dict(zip(FEATURES, [round(w, 3) for w in weights])), "bias", round(bias, 3))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
