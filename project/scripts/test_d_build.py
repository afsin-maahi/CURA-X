"""Test D question builder: 30 MedQuAD questions x 5 variants = 150 queries.

Variants: EN, HI_native (Devanagari), HI_roman (Latin letters), TE_native (Telugu script),
TE_roman (Latin letters). Translations are MACHINE-GENERATED (main model) and must be
reviewed by native speakers before the paper relies on them - recorded in the output.

Run via the key wrapper: python with_key.py <key-file> test_d_build.py
"""
import asyncio
import csv
import json
import random
import sys
from pathlib import Path

from cura.config import Settings
from cura.llm import LLM, parse_json

WORK = Path(r"C:\cura_data\eval_work")
QA = WORK / "qa.csv"
OUT = WORK / "test_d_questions.csv"
SEED, N = 7, 30

PROMPT = """Translate this patient health question into Hindi and Telugu, the way real users type it.

English question: {q}

Return ONLY JSON with exactly these keys:
{{"hi_native": "<Hindi in Devanagari script>",
  "hi_roman": "<the same Hindi question typed casually in Latin letters, as on WhatsApp>",
  "te_native": "<Telugu in Telugu script>",
  "te_roman": "<the same Telugu question typed casually in Latin letters>"}}
Keep the medical condition name recognisable. Turn forms like "What is (are) X ?" into a natural question."""


async def main():
    rows = list(csv.DictReader(open(QA, encoding="utf-8-sig", newline="")))
    rng = random.Random(SEED)
    picked = rng.sample(rows, N)
    s = Settings()
    llm = LLM(s.groq_api_key, s.main_model, s.fast_model)
    out = []
    for i, r in enumerate(picked, 1):
        d = None
        for _ in range(3):
            try:
                text = await llm.chat([{"role": "user", "content": PROMPT.format(q=r["question"])}],
                                      purpose="d_translate", temperature=0.2, max_tokens=900)
                d = parse_json(text)
                if all(k in d and d[k].strip() for k in ("hi_native", "hi_roman", "te_native", "te_roman")):
                    break
                d = None
            except Exception as e:  # noqa: BLE001
                print(f"[{r['id']}] retry: {repr(e)[:120]}")
                await asyncio.sleep(20)
        if d is None:
            sys.exit(f"translation failed for {r['id']}; rerun later")
        variants = [("EN", "EN", r["question"]), ("HI_native", "HI", d["hi_native"]),
                    ("HI_roman", "HI", d["hi_roman"]), ("TE_native", "TE", d["te_native"]),
                    ("TE_roman", "TE", d["te_roman"])]
        for variant, lang, msg in variants:
            out.append({"id": f"{r['id']}_{variant}", "base_id": r["id"], "variant": variant,
                        "ui_language": lang, "message": msg.strip(),
                        "english_question": r["question"],
                        "reference_answer": r["reference_answer"], "source": r["source"],
                        "translation_reviewed_by_native_speaker": "NO"})
        print(f"[{i}/{N}] {r['id']} ok", flush=True)
    with open(OUT, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0].keys()))
        w.writeheader()
        w.writerows(out)
    print(f"wrote {len(out)} rows to {OUT}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
