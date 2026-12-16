"""Test B report: metrics from results/test_b.jsonl (works on partial runs).

Usage: python test_b_report.py
Writes results/test_b_metrics.json and results/test_b_summary.md
"""
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from scipy import stats

WORK = Path(r"C:\cura_data\eval_work")
IN_FILE = WORK / "results" / "test_b.jsonl"
OUT_JSON = WORK / "results" / "test_b_metrics.json"
OUT_MD = WORK / "results" / "test_b_summary.md"
RNG = np.random.default_rng(42)
N_BOOT = 5000


def strip_citations(text):
    return re.sub(r"\s*\[\d+(?:\s*,\s*\d+)*\]", "", text)


def boot_ci(values, fn=np.mean):
    v = np.asarray(values, dtype=float)
    idx = RNG.integers(0, len(v), size=(N_BOOT, len(v)))
    s = np.array([fn(v[i]) for i in idx])
    return float(np.percentile(s, 2.5)), float(np.percentile(s, 97.5))


def summarize(x):
    x = np.asarray(x, dtype=float)
    lo, hi = boot_ci(x)
    return {"mean": float(x.mean()), "ci95": [lo, hi]}


def lat_stats(x):
    x = np.asarray(x, dtype=float)
    return {"mean": float(x.mean()), "median": float(np.median(x)),
            "p95": float(np.percentile(x, 95))}


def judge_metrics(rows, system):
    j = [r[system]["judge"] for r in rows]
    corr = [d["correctness"] for d in j]
    claims = sum(d["n_claims"] for d in j) or 1
    return {
        "correctness_1to5": summarize(corr),
        "correct_ge4_rate": summarize([c >= 4 for c in corr]),
        "hallucination_answer_rate": summarize([d["n_incorrect"] >= 1 for d in j]),
        "hallucination_claim_rate": sum(d["n_incorrect"] for d in j) / claims,
        "supported_claim_rate": sum(d["n_supported"] for d in j) / claims,
        "unsupported_claim_rate": sum(d["n_unsupported"] for d in j) / claims,
        "total_claims": claims,
    }


def paired(rows, getter, label):
    a = np.array([getter(r["cura_x"]) for r in rows], dtype=float)
    b = np.array([getter(r["baseline"]) for r in rows], dtype=float)
    d = a - b
    out = {"metric": label, "mean_diff_cura_minus_baseline": float(d.mean()),
           "ci95": list(boot_ci(d))}
    if np.any(d != 0):
        try:
            out["wilcoxon_p"] = float(stats.wilcoxon(a, b).pvalue)
        except ValueError:
            out["wilcoxon_p"] = None
    else:
        out["wilcoxon_p"] = None
    return out


def bertscore(rows):
    from bert_score import score
    refs = [r["reference_answer"] for r in rows]
    res = {}
    for system in ("baseline", "cura_x"):
        cands = [strip_citations(r[system]["answer"]) for r in rows]
        P, R, F = score(cands, refs, lang="en", verbose=False)
        res[system] = {
            "precision": summarize(P.numpy()), "recall": summarize(R.numpy()),
            "f1": summarize(F.numpy()),
            "_f1_list": F.numpy().tolist(),
        }
    f1d = np.array(res["cura_x"]["_f1_list"]) - np.array(res["baseline"]["_f1_list"])
    res["f1_diff_cura_minus_baseline"] = {"mean": float(f1d.mean()), "ci95": list(boot_ci(f1d))}
    for s in ("baseline", "cura_x"):
        res[s].pop("_f1_list")
    res["model"] = "bert_score default for lang=en (roberta-large), raw (no baseline rescale)"
    return res


def main():
    rows = [json.loads(l) for l in open(IN_FILE, encoding="utf-8")]
    n = len(rows)
    m = {"n_questions": n,
         "generator_model": rows[0]["meta"]["generator_model"],
         "judge_model": rows[0]["meta"]["judge_model"],
         "first_timestamp_utc": min(r["meta"]["timestamp_utc"] for r in rows),
         "last_timestamp_utc": max(r["meta"]["timestamp_utc"] for r in rows)}

    m["baseline"] = judge_metrics(rows, "baseline")
    m["cura_x"] = judge_metrics(rows, "cura_x")
    m["paired_differences"] = [
        paired(rows, lambda s: s["judge"]["correctness"], "judge correctness (1-5)"),
        paired(rows, lambda s: s["judge"]["n_incorrect"] >= 1, "answer-level hallucination"),
        paired(rows, lambda s: s["latency_s"], "latency (s)"),
    ]
    m["latency_s"] = {"baseline": lat_stats([r["baseline"]["latency_s"] for r in rows]),
                      "cura_x": lat_stats([r["cura_x"]["latency_s"] for r in rows])}

    # CURA-X internal claim verifier (NOT independent; reported separately)
    ver = [r["cura_x"]["verification"] for r in rows if r["cura_x"].get("verification")]
    tot = sum(v["total"] for v in ver) or 1
    m["cura_x_internal_verifier"] = {
        "answers_with_verification": len(ver),
        "supported_rate": sum(v["supported"] for v in ver) / tot,
        "not_found_rate": sum(v["not_found"] for v in ver) / tot,
        "contradicted_rate": sum(v["contradicted"] for v in ver) / tot,
    }
    m["cura_x_confidence_band"] = dict(Counter(r["cura_x"]["confidence_band"] for r in rows))
    fb = Counter(p for r in rows for p in r["cura_x"].get("pipeline_fallbacks", []))
    m["pipeline_fallbacks"] = {
        "answers_with_any_fallback": sum(bool(r["cura_x"].get("pipeline_fallbacks")) for r in rows),
        "by_step": dict(fb)}

    by_src = defaultdict(list)
    for r in rows:
        by_src[r["source"]].append(r)
    m["by_source"] = {
        s: {"n": len(rs),
            "correctness_baseline": float(np.mean([r["baseline"]["judge"]["correctness"] for r in rs])),
            "correctness_cura_x": float(np.mean([r["cura_x"]["judge"]["correctness"] for r in rs])),
            "halluc_baseline": float(np.mean([r["baseline"]["judge"]["n_incorrect"] >= 1 for r in rs])),
            "halluc_cura_x": float(np.mean([r["cura_x"]["judge"]["n_incorrect"] >= 1 for r in rs])),
            "cura_x_mean_confidence": float(np.mean([r["cura_x"]["confidence"] for r in rs]))}
        for s, rs in sorted(by_src.items())}

    import os
    if os.environ.get("SKIP_BERT") == "1":
        m["bertscore"] = None
    else:
        print("computing BERTScore (downloads roberta-large on first use)...", flush=True)
        m["bertscore"] = bertscore(rows)

    OUT_JSON.write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")

    f = lambda d: f"{d['mean']:.3f} [{d['ci95'][0]:.3f}, {d['ci95'][1]:.3f}]"
    b, c = m["baseline"], m["cura_x"]
    md = [
        f"# Test B summary (n={n})", "",
        f"Generator: {m['generator_model']} | Judge: {m['judge_model']} (different family) | "
        f"Run: {m['first_timestamp_utc'][:10]} to {m['last_timestamp_utc'][:10]}", "",
        "| Metric | Baseline | CURA-X |", "|---|---|---|",
        f"| Judge correctness (1-5) | {f(b['correctness_1to5'])} | {f(c['correctness_1to5'])} |",
        f"| Correct (score>=4) | {f(b['correct_ge4_rate'])} | {f(c['correct_ge4_rate'])} |",
        f"| Hallucination, answer-level | {f(b['hallucination_answer_rate'])} | {f(c['hallucination_answer_rate'])} |",
        f"| Hallucination, claim-level | {b['hallucination_claim_rate']:.3f} | {c['hallucination_claim_rate']:.3f} |",
        f"| Claims supported by reference | {b['supported_claim_rate']:.3f} | {c['supported_claim_rate']:.3f} |",
        (f"| BERTScore F1 | {f(m['bertscore']['baseline']['f1'])} | {f(m['bertscore']['cura_x']['f1'])} |"
         if m["bertscore"] else "| BERTScore F1 | not computed yet | not computed yet |"),
        f"| Latency mean / median / p95 (s) | {m['latency_s']['baseline']['mean']:.1f} / {m['latency_s']['baseline']['median']:.1f} / {m['latency_s']['baseline']['p95']:.1f} | {m['latency_s']['cura_x']['mean']:.1f} / {m['latency_s']['cura_x']['median']:.1f} / {m['latency_s']['cura_x']['p95']:.1f} |",
        "", "CURA-X internal verifier (not independent): "
        f"supported {m['cura_x_internal_verifier']['supported_rate']:.3f}, "
        f"not found {m['cura_x_internal_verifier']['not_found_rate']:.3f}, "
        f"contradicted {m['cura_x_internal_verifier']['contradicted_rate']:.3f}.",
        f"Confidence bands: {m['cura_x_confidence_band']}.",
        f"Pipeline fallbacks: {m['pipeline_fallbacks']}.", "",
        "Paired differences (CURA-X minus baseline):",
    ]
    for p in m["paired_differences"]:
        md.append(f"- {p['metric']}: {p['mean_diff_cura_minus_baseline']:+.3f} "
                  f"(95% CI {p['ci95'][0]:+.3f} to {p['ci95'][1]:+.3f}, Wilcoxon p={p['wilcoxon_p']})")
    OUT_MD.write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
