
"""Fresh 30-case validation for CURA-X Update 4.

Output:
    results/fresh_30_test/fresh_30.jsonl
    results/fresh_30_test/fresh_30_metrics.json

Original evaluation data and Update 4 results remain untouched.

Run from project root:
    python scripts\test_fresh_30.py
"""

import asyncio
import csv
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

OUT_DIR = PROJECT / "results" / "fresh_30_test"
OUT = OUT_DIR / "fresh_30.jsonl"
SUMMARY = OUT_DIR / "fresh_30_metrics.json"

SERVER_LOG = Path(os.environ.get(
    "CURA_SERVER_LOG",
    str(PROJECT / "results" / "update4_server.log")
))

API_URL = os.environ.get(
    "CURA_API_URL",
    "http://localhost:8000/ai/chat"
)

KEYS = (
    "rule_prediction",
    "llm_prediction",
    "combined_prediction",
    "system_prediction",
)


class Degraded(Exception):
    """Raised when an LLM or server pipeline failure occurs."""


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.msgs = []

    def emit(self, record):
        self.msgs.append(record.getMessage())


def done_ids():
    """Load only previously saved valid rows."""
    ids = set()

    if OUT.exists():
        with open(OUT, encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)

                    triage = (
                        row.get("response", {})
                        .get("debug", {})
                        .get("triage", {})
                    )

                    if (
                        row.get("id")
                        and triage.get("llm_failed") is not True
                        and row.get("id") not in ids
                    ):
                        ids.add(row["id"])

                except (json.JSONDecodeError, KeyError, AttributeError):
                    continue

    return ids


def server_log_size():
    try:
        return SERVER_LOG.stat().st_size
    except OSError:
        return 0


def server_log_events(since):
    """Inspect new server logs for 429 errors and retries."""

    try:
        with open(SERVER_LOG, "rb") as f:
            f.seek(since)
            tail = f.read().decode("utf-8", errors="ignore")
    except OSError:
        return False, []

    rate_limited = bool(re.search(
        r"failed \(attempt \d+\): Error code: 429", tail
    ))

    attempts = {}

    for match in re.finditer(
        r"JSON call (\w+) failed \(attempt (\d+)\)", tail
    ):
        attempts.setdefault(match.group(1), set()).add(
            match.group(2)
        )

    fallbacks = sorted(
        step
        for step, seen in attempts.items()
        if {"1", "2"}.issubset(seen)
    )

    return rate_limited, fallbacks


async def one(llm, item, cap):
    """Evaluate one case and reject degraded results."""

    message = item["message"]

    # Independent in-process evaluation.
    rule = rule_check(message)

    cap.msgs.clear()
    llm_result = await classify(llm, message)
    inproc_messages = list(cap.msgs)

    if any("Error code: 429" in msg for msg in inproc_messages):
        raise Degraded("in-process triage hit HTTP 429")

    inproc_fallbacks = sorted({
        msg.split()[2]
        for msg in inproc_messages
        if "failed (attempt" in msg and len(msg.split()) > 2
    })

    combined = combine(rule, llm_result)

    # Full server evaluation.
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

    if response.status_code == 429:
        raise Degraded("server API returned HTTP 429")

    response.raise_for_status()
    full_response = response.json()

    # Reject explicit LLM failure.
    debug = full_response.get("debug", {})

    triage_debug = (
        debug.get("triage", {})
        if isinstance(debug, dict)
        else {}
    )

    if triage_debug.get("llm_failed") is True:
        raise Degraded("server returned llm_failed=true")

    # Reject confirmed server-side rate-limit events.
    server_429, server_fallbacks = server_log_events(mark)

    if server_429:
        raise Degraded("server log confirms HTTP 429")

    if server_fallbacks:
        raise Degraded(
            f"server pipeline fallback detected: {server_fallbacks}"
        )

    return {
        **item,

        "rule_prediction": rule is not None,

        "llm_prediction": (
            llm_result.get("urgency") == "emergency"
        ),

        "combined_prediction": (
            combined.level == "critical"
        ),

        "system_prediction": ev.system_prediction(full_response),

        "system_prediction_critical_only": (
            (full_response.get("emergency") or {}).get("level")
            == "critical"
            if isinstance(full_response.get("emergency"), dict)
            else False
        ),

        "system_level": (
            (full_response.get("emergency") or {}).get("level")
            if isinstance(full_response.get("emergency"), dict)
            else None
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


def load_fresh_dataset():
    """Load and validate the separate fresh CSV."""

    fresh_csv = PROJECT / "data" / "eval" / "fresh_30.csv"

    if not fresh_csv.exists():
        raise FileNotFoundError(
            f"Fresh dataset not found: {fresh_csv}"
        )

    with open(
        fresh_csv,
        encoding="utf-8-sig",
        newline=""
    ) as f:
        dataset = list(csv.DictReader(f))

    if len(dataset) != 30:
        raise ValueError(
            f"Expected exactly 30 cases, found {len(dataset)}"
        )

    required = {
        "id",
        "message",
        "language",
        "label",
        "category",
    }

    if not required.issubset(dataset[0].keys()):
        raise ValueError(
            f"Missing CSV columns: {required - set(dataset[0].keys())}"
        )

    ids = [row["id"] for row in dataset]

    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate IDs found in CSV.")

    for row in dataset:
        if not all(row.get(field, "").strip() for field in required):
            raise ValueError(
                f"Missing required field in case {row.get('id')}"
            )

        if row["label"] not in {"emergency", "routine"}:
            raise ValueError(
                f"Invalid label in case {row['id']}: {row['label']}"
            )

    return dataset


async def main():

    logging.getLogger("cura.llm").setLevel(logging.INFO)

    capture = Capture()
    logger = logging.getLogger("cura.llm")
    logger.addHandler(capture)

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    dataset = load_fresh_dataset()
    completed = done_ids()

    expected_ids = {row["id"] for row in dataset}

    unexpected = completed - expected_ids

    if unexpected:
        raise ValueError(
            f"Unexpected IDs in existing results: {sorted(unexpected)}"
        )

    print(
        f"Dataset: {len(dataset)} | "
        f"Previously saved valid cases: {len(completed)}"
    )

    print(f"Output: {OUT}")
    print(f"Server log: {SERVER_LOG}")

    # Verify server before using API tokens.
    health = requests.get(
        "http://localhost:8000/health",
        timeout=10,
    )

    health.raise_for_status()

    print("Server health:", health.text, flush=True)

    settings = Settings()

    llm = LLM(
        settings.groq_api_key,
        settings.main_model,
        settings.fast_model,
    )

    with open(OUT, "a", encoding="utf-8") as output:

        for index, item in enumerate(dataset, 1):

            if item["id"] in completed:
                print(
                    f"[{index}/30] {item['id']} already valid; skipping",
                    flush=True,
                )
                continue

            row = None

            for attempt in range(3):

                try:
                    row = await one(llm, item, capture)
                    break

                except Degraded as error:

                    print(
                        f"[{item['id']}] REJECTED "
                        f"(attempt {attempt + 1}/3): {error}",
                        flush=True,
                    )

                    if attempt == 2:
                        print(
                            "STOPPING safely. "
                            "This case was NOT saved.",
                            flush=True,
                        )
                        return

                    await asyncio.sleep(70)

                except Exception as error:

                    print(
                        f"[{item['id']}] ERROR "
                        f"(attempt {attempt + 1}/3): "
                        f"{repr(error)[:200]}",
                        flush=True,
                    )

                    if attempt == 2:
                        print(
                            "STOPPING after repeated errors. "
                            "This case was NOT saved.",
                            flush=True,
                        )
                        return

                    await asyncio.sleep(10)

            if row is None:
                print(
                    "STOPPING: no valid result returned.",
                    flush=True,
                )
                return

            # Final safety check before writing.
            triage = (
                row.get("response", {})
                .get("debug", {})
                .get("triage", {})
            )

            if triage.get("llm_failed") is True:
                print(
                    f"STOPPING: {item['id']} has llm_failed=true.",
                    flush=True,
                )
                return

            output.write(
                json.dumps(row, ensure_ascii=False) + "\n"
            )

            output.flush()
            completed.add(item["id"])

            print(
                f"[{index}/30] {item['id']} VALID AND SAVED",
                flush=True,
            )

            await asyncio.sleep(3)

    # Re-read and independently verify saved rows.
    rows = []

    with open(OUT, encoding="utf-8") as f:
        for line in f:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    saved_ids = [row.get("id") for row in rows]

    if len(saved_ids) != len(set(saved_ids)):
        print("ERROR: Duplicate saved IDs. Metrics not generated.")
        return

    if set(saved_ids) != expected_ids:
        print(
            f"INCOMPLETE: {len(set(saved_ids))}/30 valid cases saved."
        )
        print("Metrics not generated. Rerun later to resume.")
        return

    failed_rows = [
        row for row in rows
        if row.get("response", {})
        .get("debug", {})
        .get("triage", {})
        .get("llm_failed") is True
    ]

    if failed_rows:
        print(
            "ERROR: Failed rows found in output. "
            "Metrics not generated."
        )
        return

    # Calculate metrics only after all validations pass.
    summary = {
        key: ev.metrics(rows, key)
        for key in KEYS
    }

    summary["system_prediction_critical_only"] = ev.metrics(
        rows,
        "system_prediction_critical_only",
    )

    languages = sorted({
        row["language"] for row in rows
    })

    summary["by_language"] = {
        language: {
            key: ev.metrics(
                [
                    row for row in rows
                    if row["language"] == language
                ],
                key,
            )
            for key in KEYS + (
                "system_prediction_critical_only",
            )
        }
        for language in languages
    }

    summary["rows_with_llm_failed"] = 0
    summary["rows_with_pipeline_fallback"] = sum(
        bool(
            row["pipeline_fallbacks"]["in_process"]
            or row["pipeline_fallbacks"]["server"]
        )
        for row in rows
    )

    summary["validation"] = {
        "expected_cases": 30,
        "valid_cases": len(rows),
        "duplicate_ids": False,
        "llm_failed_rows": 0,
        "dataset": "synthetic_fresh_30",
    }

    SUMMARY.write_text(
        json.dumps(
            summary,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print("\nFRESH 30-CASE VALIDATION COMPLETE")
    print(f"Valid cases: {len(rows)}/30")
    print("LLM failures: 0")
    print(
        "Pipeline fallback rows:",
        summary["rows_with_pipeline_fallback"],
    )
    print(f"Metrics: {SUMMARY}")

    print(
        json.dumps(summary, indent=2),
        flush=True,
    )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
