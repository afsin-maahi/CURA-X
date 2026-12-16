"""Build qa.csv: 200 MedQuAD questions for Test B.

Reproducible: fixed seed, stratified 25 per source across 8 sources.
Excluded on purpose:
  - 10_MPlus_ADAM_QA, 11_MPlusDrugs_QA, 12_MPlusHerbsSupplements_QA:
    MedQuAD removed the reference answers (MedlinePlus copyright).
  - 4_MPlus_Health_Topics_QA: same source as CURA's own knowledge base
    (MedlinePlus), so using it would leak the evidence into the test.

Usage: python build_qa.py <MedQuAD-clone> <out.csv>
"""
import csv
import random
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SEED = 42
PER_SOURCE = 25
MIN_ANSWER_CHARS = 80
SOURCES = [
    "1_CancerGov_QA", "2_GARD_QA", "3_GHR_QA", "5_NIDDK_QA",
    "6_NINDS_QA", "7_SeniorHealth_QA", "8_NHLBI_QA_XML", "9_CDC_QA",
]


def collect(folder: Path):
    items = []
    for xml_file in sorted(folder.glob("*.xml")):
        try:
            root = ET.parse(xml_file).getroot()
        except ET.ParseError:
            continue
        url = root.get("url", "")
        for pair in root.iter("QAPair"):
            q = pair.find("Question")
            a = pair.find("Answer")
            if q is None or a is None:
                continue
            question = " ".join((q.text or "").split())
            answer = " ".join((a.text or "").split())
            if not question or len(answer) < MIN_ANSWER_CHARS:
                continue
            items.append({
                "qid": q.get("qid", ""),
                "qtype": q.get("qtype", ""),
                "question": question,
                "reference_answer": answer,
                "url": url,
            })
    return items


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    base, out = Path(sys.argv[1]), Path(sys.argv[2])
    rng = random.Random(SEED)
    rows = []
    for src in SOURCES:
        pool = collect(base / src)
        if len(pool) < PER_SOURCE:
            sys.exit(f"{src}: only {len(pool)} usable questions")
        for item in rng.sample(pool, PER_SOURCE):
            rows.append({"source": src, **item})
    rng.shuffle(rows)
    for i, r in enumerate(rows, 1):
        r["id"] = f"Q{i:03d}"
    out.parent.mkdir(parents=True, exist_ok=True)
    cols = ["id", "source", "qid", "qtype", "question", "reference_answer", "url"]
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    print(f"Wrote {len(rows)} questions to {out}")


if __name__ == "__main__":
    main()
