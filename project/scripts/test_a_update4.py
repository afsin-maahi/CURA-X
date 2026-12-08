"""Guarded Test A rerun for CURA-X update3.
Creates separate output files under results/update4_test_a/.
Does not modify the original emergency_results.jsonl or evaluation scripts.
Run from the project root:
    python scripts\test_a_update3.py
"""
import asyncio
import json
import logging
import os
import re
import sys
from pathlib import Path

import requests

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))

import evaluate_emergency as ev
from cura.config import Settings
from cura.emergency import classify, combine, rule_check
from cura.llm import LLM

OUT_DIR = PROJECT / "results" / "update4_test_a"
OUT = OUT_DIR / "test_a_update4.jsonl"
SUMMARY = OUT_DIR / "test_a_update4_metrics.json"
SERVER_LOG = Path(os.environ.get(
    "CURA_SERVER_LOG", str(PROJECT / "results" / "update4_server.log")
))
API_URL = os.environ.get("CURA_API_URL", "http://localhost:8000/ai/chat")
KEYS = ("rule_prediction", "llm_prediction", "combined_prediction",
        "system_prediction")


class Degraded(Exception):
    """Raised when a 429 fallback means this row must not be saved."""


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.msgs = []

    def emit(self, record):
        self.msgs.append(record.getMessage())


def done_ids():
    ids = set()
    if OUT.exists():
        with open(OUT, encoding="utf-8") as f:
            for line in f:
                try:
                    ids.add(json.loads(line)["id"])
                except (json.JSONDecodeError, KeyError):
                    pass
    return ids


def server_log_size():
    try:
        return SERVER_LOG.stat().st_size
    except OSError:
        return 0


def server_log_events(since):
    """Return (confirmed_429_fallback, fallback_step_names) since byte offset."""
    try:
        with open(SERVER_LOG, "rb") as f:
            f.seek(since)
            tail = f.read().decode("utf-8", errors="ignore")
    except OSError:
        return False, []
    rate_limited = bool(re.search(
        r"failed \(attempt \d\): Error code: 429", tail
    ))
    attempts = {}
    for match in re.finditer(r"JSON call (\w+) failed \(attempt (\d)\)", tail):
        attempts.setdefault(match.group(1), set()).add(match.group(2))
    fallbacks = sorted(
        step for step, seen in attempts.items() if {"1", "2"} <= seen
    )
    return rate_limited, fallbacks


async def one(llm, item, cap):
    message = item["message"]
    rule = rule_check(message)

    cap.msgs.clear()
    llm_result = await classify(llm, message)
    inproc_messages = list(cap.msgs)

    if any("Error code: 429" in msg for msg in inproc_messages):
        raise Degraded("in-process triage hit 429")

    inproc_fallbacks = sorted({
        msg.split()[2] for msg in inproc_messages
        if "failed (attempt" in msg and len(msg.split()) > 2
    })
    combined = combine(rule, llm_result)

    mark = server_log_size()
    response = requests.post(
        API_URL,
        json={
            "message": message,
            "language": item["language"],
            "memory": False,
            "history": [],
        },
        timeout=180,
    )
    response.raise_for_status()
    full_response = response.json()

    server_429, server_fallbacks = server_log_events(mark)
    if server_429:
        raise Degraded("server pipeline hit 429")

    return {
        **item,
        "rule_prediction": rule is not None,
        "llm_prediction": llm_result.get("urgency") == "emergency",
        "combined_prediction": combined.level == "critical",
        "system_prediction": ev.system_prediction(full_response),
        "system_prediction_critical_only": (
            (full_response.get("emergency") or {}).get("level") == "critical"
            if isinstance(full_response.get("emergency"), dict) else False
        ),
        "system_level": (
            (full_response.get("emergency") or {}).get("level")
            if isinstance(full_response.get("emergency"), dict) else None
        ),
        "llm_result": llm_result,
        "combined_result": {
            "level": combined.level,
            "category": combined.category,
            "source": combined.source,
        },
        "pipeline_fallbacks": {
            "in_process": inproc_fallbacks,
            "server": server_fallbacks,
        },
        "response": full_response,
    }


async def main():
    logging.getLogger("cura.llm").setLevel(logging.INFO)
    capture = Capture()
    logger = logging.getLogger("cura.llm")
    logger.addHandler(capture)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    dataset = ev.load_dataset()
    completed = done_ids()
    print(f"Dataset: {len(dataset)} | Already saved: {len(completed)}")
    print(f"Output: {OUT}")
    print(f"Server log: {SERVER_LOG}")

    # Confirm the intended local server is reachable before spending API tokens.
    health = requests.get("http://localhost:8000/health", timeout=10)
    health.raise_for_status()
    print("Server health:", health.text, flush=True)

    settings = Settings()
    llm = LLM(settings.groq_api_key, settings.main_model, settings.fast_model)

    with open(OUT, "a", encoding="utf-8") as output:
        for index, item in enumerate(dataset, 1):
            if item["id"] in completed:
                continue

            row = None
            for attempt in range(3):
                try:
                    row = await one(llm, item, capture)
                    break
                except Degraded as error:
                    print(
                        f"[{item['id']}] RATE-LIMIT fallback "
                        f"(attempt {attempt + 1}/3): {error}",
                        flush=True,
                    )
                    if attempt == 2:
                        print("STOPPING: still rate limited. Rerun later.", flush=True)
                        return
                    await asyncio.sleep(70)
                except Exception as error:
                    print(
                        f"[{item['id']}] error (attempt {attempt + 1}/3): "
                        f"{repr(error)[:200]}",
                        flush=True,
                    )
                    if attempt == 2:
                        print("STOPPING after repeated error; failed row not saved.", flush=True)
                        return
                    await asyncio.sleep(10)

            if row is None:
                print("STOPPING: no valid row returned.", flush=True)
                return

            output.write(json.dumps(row, ensure_ascii=False) + "\n")
            output.flush()
            print(f"[{index}/{len(dataset)}] {item['id']} saved", flush=True)

    rows = []
    with open(OUT, encoding="utf-8") as f:
        for line in f:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    if len(rows) < len(dataset):
        print(f"INCOMPLETE: {len(rows)}/{len(dataset)} rows saved.")
        print("No final metrics written. Rerun this same script to resume.")
        return

    summary = {key: ev.metrics(rows, key) for key in KEYS}
    summary["system_prediction_critical_only"] = ev.metrics(
        rows, "system_prediction_critical_only"
    )
    summary["by_language"] = {
        language: {
            key: ev.metrics(
                [row for row in rows if row["language"] == language], key
            )
            for key in KEYS + ("system_prediction_critical_only",)
        }
        for language in ("EN", "HI", "TE")
    }
    summary["rows_with_pipeline_fallback"] = sum(
        bool(row["pipeline_fallbacks"]["in_process"]
             or row["pipeline_fallbacks"]["server"])
        for row in rows
    )
    SUMMARY.write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print("TEST A COMPLETE")
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
