# Test B summary (n=200)

Generator: openai/gpt-oss-120b | Judge: qwen/qwen3.8-27b (different family) | Run: 2026-11-28 to 2026-11-28

| Metric | Baseline | CURA-X |
|---|---|---|
| Judge correctness (1-5) | 4.140 [3.975, 4.305] | 3.430 [3.280, 3.575] |
| Correct (score>=4) | 0.800 [0.740, 0.855] | 0.620 [0.550, 0.685] |
| Hallucination, answer-level | 0.160 [0.110, 0.215] | 0.055 [0.025, 0.090] |
| Hallucination, claim-level | 0.036 | 0.030 |
| Claims supported by reference | 0.394 | 0.427 |
| BERTScore F1 | 0.810 [0.807, 0.812] | 0.818 [0.815, 0.821] |
| Latency mean / median / p95 (s) | 2.4 / 2.2 / 3.9 | 8.5 / 5.7 / 18.7 |

CURA-X internal verifier (not independent): supported 0.278, not found 0.722, contradicted 0.000.
Confidence bands: {'Low': 140, 'Moderate': 42, 'High': 18}.
Pipeline fallbacks: {'answers_with_any_fallback': 9, 'by_step': {'parse': 9}}.

Paired differences (CURA-X minus baseline):
- judge correctness (1-5): -0.710 (95% CI -0.835 to -0.590, Wilcoxon p=1.2750081195520496e-19)
- answer-level hallucination: -0.105 (95% CI -0.155 to -0.060, Wilcoxon p=2.669149803181262e-05)
- latency (s): +6.076 (95% CI +5.365 to +6.878, Wilcoxon p=1.4361261857789638e-34)