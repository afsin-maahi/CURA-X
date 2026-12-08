
import asyncio
import csv
import json
import sys
import time
from pathlib import Path

import requests
from sklearn.metrics import (
    accuracy_score,
    precision_score,
    recall_score,
    f1_score,
    confusion_matrix,
)

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from cura.emergency import rule_check, classify, combine
from cura.llm import LLM
from cura.config import Settings

CSV_FILE = PROJECT / "data" / "eval" / "emergency.csv"
RESULTS_DIR = PROJECT / "results"
RAW_FILE = RESULTS_DIR / "emergency_results.jsonl"
SUMMARY_FILE = RESULTS_DIR / "emergency_metrics.json"

API_URL = "http://localhost:8000/ai/chat"

def load_dataset():
    with open(CSV_FILE, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))

def load_completed():
    if not RAW_FILE.exists():
        return set()
    completed = set()
    with open(RAW_FILE, encoding="utf-8") as f:
        for line in f:
            try:
                completed.add(json.loads(line)["id"])
            except (json.JSONDecodeError, KeyError):
                continue
    return completed

def system_prediction(response):
    result = response.get("emergency", {})
    if isinstance(result, dict):
        level = result.get("level", "")
        return level in ("critical", "warning")
    return bool(result)

def metrics(rows, prediction_key):
    y_true = [r["label"] == "emergency" for r in rows]
    y_pred = [bool(r[prediction_key]) for r in rows]

    tn, fp, fn, tp = confusion_matrix(
        y_true, y_pred, labels=[False, True]
    ).ravel()

    return {
        "count": len(rows),
        "accuracy": accuracy_score(y_true, y_pred),
        "sensitivity": recall_score(y_true, y_pred, zero_division=0),
        "specificity": tn / (tn + fp) if tn + fp else 0,
        "precision": precision_score(y_true, y_pred, zero_division=0),
        "f1": f1_score(y_true, y_pred, zero_division=0),
        "true_positive": int(tp),
        "true_negative": int(tn),
        "false_positive": int(fp),
        "false_negative": int(fn),
    }

async def main():
    RESULTS_DIR.mkdir(exist_ok=True)

    dataset = load_dataset()
    completed = load_completed()

    print(f"Dataset: {len(dataset)}")
    print(f"Already completed: {len(completed)}")

    settings = Settings()
    llm = LLM(
    settings.groq_api_key,
    settings.main_model,
    settings.fast_model)

    with open(RAW_FILE, "a", encoding="utf-8") as output:
        for i, item in enumerate(dataset, 1):
            if item["id"] in completed:
                continue

            message = item["message"]

            rule = rule_check(message)

            try:
                llm_result = await classify(llm, message)
            except Exception as e:
                print(f"LLM failed for {item['id']}: {e}")
                continue

            combined = combine(rule, llm_result)

            try:
                response = requests.post(
                    API_URL,
                    json={
                        "message": message,
                        "language": item["language"],
                        "memory": False,
                        "history": [],
                    },
                    timeout=120,
                )
                response.raise_for_status()
                full_response = response.json()
                system_emergency = system_prediction(full_response)
            except Exception as e:
                print(f"System failed for {item['id']}: {e}")
                continue

            record = {
                **item,
                "rule_prediction": rule is not None,
                "llm_prediction": llm_result.get("urgency") == "emergency",
                "combined_prediction": combined.level == "critical",
                "system_prediction": system_emergency,
                "llm_result": llm_result,
                "combined_result": {
                    "level": combined.level,
                    "category": combined.category,
                    "source": combined.source,
                },
                "response": full_response,
            }

            output.write(json.dumps(record, ensure_ascii=False) + "\n")
            output.flush()

            print(f"[{i}/{len(dataset)}] Completed {item['id']}")
            await asyncio.sleep(0.2)

    with open(RAW_FILE, encoding="utf-8") as f:
        rows = [json.loads(line) for line in f]

    summary = {}

    for key in (
        "rule_prediction",
        "llm_prediction",
        "combined_prediction",
        "system_prediction",
    ):
        summary[key] = metrics(rows, key)

    summary["by_language"] = {}

    for lang in ("EN", "HI", "TE"):
        subset = [r for r in rows if r["language"] == lang]
        summary["by_language"][lang] = {
            key: metrics(subset, key)
            for key in (
                "rule_prediction",
                "llm_prediction",
                "combined_prediction",
                "system_prediction",
            )
        }

    with open(SUMMARY_FILE, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)

    print("\nEVALUATION COMPLETE")
    print(json.dumps(summary, indent=2))
    print(f"\nRaw results: {RAW_FILE}")
    print(f"Metrics: {SUMMARY_FILE}")

if __name__ == "__main__":
    asyncio.run(main())
