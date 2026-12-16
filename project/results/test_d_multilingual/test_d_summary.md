# Test D summary (150 queries, 30 base questions)

| Variant | n | Detected | Script ok | Correctness (1-5) | >=4 | Hallucinated answers |
|---|---|---|---|---|---|---|
| EN | 30 | 100% | 100% | 3.73 [3.27, 4.17] | 67% | 3% |
| HI_native | 30 | 97% | 100% | 3.47 [2.97, 3.93] | 67% | 13% |
| HI_roman | 30 | 100% | 100% | 3.37 [2.83, 3.90] | 60% | 13% |
| TE_native | 30 | 100% | 97% | 3.27 [2.77, 3.73] | 63% | 13% |
| TE_roman | 30 | 90% | 100% | 3.47 [2.97, 3.90] | 67% | 10% |

Paired vs English (same question):
- HI_native: -0.27 (95% CI -0.67 to +0.10), p=0.2251482577946342
- HI_roman: -0.37 (95% CI -0.83 to +0.03), p=0.15313472935629327
- TE_native: -0.47 (95% CI -0.87 to -0.13), p=0.018258261701421724
- TE_roman: -0.27 (95% CI -0.53 to +0.00), p=0.07260252961103253

Detection errors: [{'id': 'Q015_TE_roman', 'detected': 'EN'}, {'id': 'Q130_TE_roman', 'detected': 'EN'}, {'id': 'Q058_HI_native', 'detected': 'EN'}, {'id': 'Q058_TE_roman', 'detected': 'EN'}]
Fallbacks by step: {'parse': 11}