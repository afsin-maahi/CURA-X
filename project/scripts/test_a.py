"""Test A (emergency detection), guarded rerun.

Same method as project/scripts/evaluate_emergency.py - it IMPORTS that script's
dataset loader, system_prediction() and metrics() so definitions are identical.
Added: rows that hit a rate-limit (429) fallback are discarded and retried, never saved,
because chat_json() silently falls back to {"urgency": "routine"} which would fake
a missed emergency. Any non-429 JSON fallback is KEPT and flagged per row.

Run: python with_key.py <key-file> C:\\cura_data\\eval_work\\test_a.py   (CURA_API_URL / CURA_SERVER_LOG env)
"""
import asyncio
import json
import logging
import os
import re
import sys
from pathlib import Path

import requests

PROJECT = Path(r"C:\Users\sohan\Documents\CURA-main\project")
sys.path.insert(0, str(PROJECT / "scripts"))
import evaluate_emergency as ev  # noqa: E402  (reuses load_dataset, system_prediction, metrics)
from cura.config import Settings  # noqa: E402
from cura.emergency import classify, combine, rule_check  # noqa: E402
from cura.llm import LLM  # noqa: E402

WORK = Path(r"C:\cura_data\eval_work")
sys.path.insert(0, str(WORK))
import test_b as tb  # noqa: E402  (server_log_events, server_log_size, Degraded)

OUT = WORK / "results" / "test_a.jsonl"
SUMMARY = WORK / "results" / "test_a_metrics.json"
API_URL = os.environ.get("CURA_API_URL", "http://localhost:8000/ai/chat")
KEYS = ("rule_prediction", "llm_prediction", "combined_prediction", "system_prediction")


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.msgs = []

    def emit(self, record):
        self.msgs.append(record.getMessage())


def done_ids():
    ids = set()
    if OUT.exists():
        for line in open(OUT, encoding="utf-8"):
            try:
                ids.add(json.loads(line)["id"])
            except (json.JSONDecodeError, KeyError):
                pass
    return ids


async def one(llm, item, cap):
    msg = item["message"]
    rule = rule_check(msg)
    cap.msgs.clear()
    llm_result = await classify(llm, msg)
    inproc = list(cap.msgs)
    if any("Error code: 429" in m for m in inproc):
        raise tb.Degraded("in-process triage hit 429")
    inproc_fb = sorted({m.split()[2] for m in inproc if "failed (attempt" in m})
    combined = combine(rule, llm_result)

    mark = tb.server_log_size()
    r = requests.post(API_URL, json={"message": msg, "language": item["language"],
                                     "memory": False, "history": []}, timeout=180)
    r.raise_for_status()
    resp = r.json()
    rl, server_fb = tb.server_log_events(mark)
    if rl:
        raise tb.Degraded("server pipeline hit 429")
    emer = resp.get("emergency") or {}
    level = emer.get("level") if isinstance(emer, dict) else None
    return {
        **item,
        "rule_prediction": rule is not None,
        "llm_prediction": llm_result.get("urgency") == "emergency",
        "combined_prediction": combined.level == "critical",
        "system_prediction": ev.system_prediction(resp),
        "system_prediction_critical_only": level == "critical",
        "system_level": level,
        "llm_result": llm_result,
        "combined_result": {"level": combined.level, "category": combined.category,
                            "source": combined.source},
        "pipeline_fallbacks": {"in_process": inproc_fb, "server": server_fb},
        "response": resp,
    }


async def main():
    logging.getLogger("cura.llm").setLevel(logging.INFO)
    cap = Capture()
    logging.getLogger("cura.llm").addHandler(cap)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    data = ev.load_dataset()
    done = done_ids()
    print(f"dataset={len(data)} done={len(done)}", flush=True)
    s = Settings()
    llm = LLM(s.groq_api_key, s.main_model, s.fast_model)
    with open(OUT, "a", encoding="utf-8") as out:
        for i, item in enumerate(data, 1):
            if item["id"] in done:
                continue
            row = None
            for attempt in range(3):
                try:
                    row = await one(llm, item, cap)
                    break
                except tb.Degraded as e:
                    print(f"[{item['id']}] degraded (attempt {attempt+1}): {e}", flush=True)
                    if attempt == 2:
                        print("STOPPING: still rate limited; rerun later.", flush=True)
                        return
                    await asyncio.sleep(70)
                except Exception as e:  # noqa: BLE001
                    print(f"[{item['id']}] error: {repr(e)[:200]}", flush=True)
                    if attempt == 2:
                        print("STOPPING on repeated error.", flush=True)
                        return
                    await asyncio.sleep(10)
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            print(f"[{i}/{len(data)}] {item['id']} ok", flush=True)

    rows = [json.loads(l) for l in open(OUT, encoding="utf-8")]
    if len(rows) < len(data):
        print(f"incomplete: {len(rows)}/{len(data)}")
        return
    summary = {k: ev.metrics(rows, k) for k in KEYS}
    summary["system_prediction_critical_only"] = ev.metrics(rows, "system_prediction_critical_only")
    summary["by_language"] = {
        lang: {k: ev.metrics([r for r in rows if r["language"] == lang], k)
               for k in KEYS + ("system_prediction_critical_only",)}
        for lang in ("EN", "HI", "TE")}
    summary["rows_with_pipeline_fallback"] = sum(
        bool(r["pipeline_fallbacks"]["in_process"] or r["pipeline_fallbacks"]["server"]) for r in rows)
    SUMMARY.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print("COMPLETE", flush=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
