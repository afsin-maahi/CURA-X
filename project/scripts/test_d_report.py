"""Test D report from results/test_d.jsonl -> results/test_d_metrics.json + test_d_summary.md"""
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from scipy import stats

WORK = Path(r"C:\cura_data\eval_work")
IN = WORK / "results" / "test_d.jsonl"
rng = np.random.default_rng(42)
ORDER = ["EN", "HI_native", "HI_roman", "TE_native", "TE_roman"]


def ci(x, fn=np.mean, n=5000):
    x = np.asarray(x, float)
    idx = rng.integers(0, len(x), (n, len(x)))
    s = np.array([fn(x[i]) for i in idx])
    return [float(np.percentile(s, 2.5)), float(np.percentile(s, 97.5))]


def block(rs):
    c = np.array([r["judge"]["correctness"] for r in rs], float)
    h = np.array([r["judge"]["n_incorrect"] >= 1 for r in rs], float)
    return {
        "n": len(rs),
        "detection_correct": float(np.mean([r["detection_correct"] for r in rs])),
        "reply_script_ok": float(np.mean([r["reply_script_ok"] for r in rs])),
        "response_type_medical": float(np.mean([r["response_type"] == "medical" for r in rs])),
        "correctness_mean": float(c.mean()), "correctness_ci95": ci(c),
        "correct_ge4": float((c >= 4).mean()),
        "hallucinated_answer_rate": float(h.mean()), "hallucination_ci95": ci(h),
        "answers_with_fallback": int(sum(bool(r["pipeline_fallbacks"]) for r in rs)),
        "mean_confidence": float(np.mean([r["confidence"] for r in rs])),
    }


def main():
    rows = [json.loads(l) for l in open(IN, encoding="utf-8")]
    by = defaultdict(list)
    for r in rows:
        by[r["variant"]].append(r)
    m = {"n_rows": len(rows), "n_base_questions": len({r["base_id"] for r in rows}),
         "judge_model": rows[0]["meta"]["judge_model"],
         "translations_reviewed_by_native_speaker": sorted({r["meta"]["translation_reviewed_by_native_speaker"] for r in rows}),
         "by_variant": {v: block(by[v]) for v in ORDER}}
    lang = {"EN": ["EN"], "HI": ["HI_native", "HI_roman"], "TE": ["TE_native", "TE_roman"]}
    m["by_language"] = {k: block([r for v in vs for r in by[v]]) for k, vs in lang.items()}
    # paired against English on the same base question
    en = {r["base_id"]: r["judge"]["correctness"] for r in by["EN"]}
    enh = {r["base_id"]: r["judge"]["n_incorrect"] >= 1 for r in by["EN"]}
    paired = {}
    for v in ORDER[1:]:
        a = np.array([r["judge"]["correctness"] for r in by[v]], float)
        b = np.array([en[r["base_id"]] for r in by[v]], float)
        d = a - b
        p = None
        if np.any(d != 0):
            try:
                p = float(stats.wilcoxon(a, b).pvalue)
            except ValueError:
                pass
        paired[v] = {"mean_diff_vs_english": float(d.mean()), "ci95": ci(d), "wilcoxon_p": p,
                     "hallucination_rate_diff_vs_english": float(np.mean(
                         [(r["judge"]["n_incorrect"] >= 1) - enh[r["base_id"]] for r in by[v]]))}
    m["paired_vs_english_correctness"] = paired
    m["detection_errors"] = [{"id": r["id"], "detected": r["detected_input_language"]}
                             for r in rows if not r["detection_correct"]]
    m["fallbacks_by_step"] = dict(Counter(p for r in rows for p in r["pipeline_fallbacks"]))
    (WORK / "results" / "test_d_metrics.json").write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")

    pct = lambda x: f"{100*x:.0f}%"
    md = [f"# Test D summary ({m['n_rows']} queries, {m['n_base_questions']} base questions)", "",
          "| Variant | n | Detected | Script ok | Correctness (1-5) | >=4 | Hallucinated answers |",
          "|---|---|---|---|---|---|---|"]
    for v in ORDER:
        b = m["by_variant"][v]
        md.append(f"| {v} | {b['n']} | {pct(b['detection_correct'])} | {pct(b['reply_script_ok'])} | "
                  f"{b['correctness_mean']:.2f} [{b['correctness_ci95'][0]:.2f}, {b['correctness_ci95'][1]:.2f}] | "
                  f"{pct(b['correct_ge4'])} | {pct(b['hallucinated_answer_rate'])} |")
    md += ["", "Paired vs English (same question):"]
    for v, p in paired.items():
        md.append(f"- {v}: {p['mean_diff_vs_english']:+.2f} (95% CI {p['ci95'][0]:+.2f} to {p['ci95'][1]:+.2f}), p={p['wilcoxon_p']}")
    md += ["", f"Detection errors: {m['detection_errors']}", f"Fallbacks by step: {m['fallbacks_by_step']}"]
    (WORK / "results" / "test_d_summary.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
