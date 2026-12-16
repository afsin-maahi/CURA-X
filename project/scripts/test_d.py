"""Test D - multilingual quality. 30 base questions x {EN, HI native/roman, TE native/roman}.

Run via the key wrapper (sets key + project imports):
  python with_key.py <key-file> C:\\cura_data\\eval_work\\test_d.py --limit 150

Per query (resumable JSONL, results/test_d.jsonl):
  - detected input language (pipeline debug.input_language) vs expected
  - script of the reply (Devanagari / Telugu / Latin share of letters) vs expected
  - independent judge (different model family) scores the reply vs the English MedQuAD
    reference. The judge is told the candidate's language. Judging Hindi/Telugu text is
    itself noisy - a native-speaker review of a subset is required for the paper.
Rows hit by a real 429 are discarded and retried, never saved.
"""
import argparse
import asyncio
import csv
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from groq import AsyncGroq

from cura.config import Settings

WORK = Path(r"C:\cura_data\eval_work")
sys.path.insert(0, str(WORK))
import test_b as tb  # noqa: E402  (reuses judge(), strip_citations(), log guard)

Q_FILE = WORK / "test_d_questions.csv"
OUT_FILE = WORK / "results" / "test_d.jsonl"
LANG_NAME = {"EN": "English", "HI": "Hindi", "TE": "Telugu"}
EXPECTED_DETECT = {"EN": "EN", "HI_native": "HI", "HI_roman": "HI", "TE_native": "TE", "TE_roman": "TE"}


def script_shares(text: str) -> dict:
    letters = [c for c in text if c.isalpha()]
    n = len(letters) or 1
    return {
        "devanagari": sum("\u0900" <= c <= "\u097F" for c in letters) / n,
        "telugu": sum("\u0C00" <= c <= "\u0C7F" for c in letters) / n,
        "latin": sum(c.isascii() for c in letters) / n,
    }


def script_ok(ui_lang: str, shares: dict) -> bool:
    if ui_lang == "HI":
        return shares["devanagari"] >= 0.5
    if ui_lang == "TE":
        return shares["telugu"] >= 0.5
    return shares["latin"] >= 0.9


async def run_one(jclient: AsyncGroq, item: dict) -> dict:
    mark = tb.server_log_size()
    t0 = time.perf_counter()
    r = requests.post(tb.API_URL, json={"message": item["message"], "language": item["ui_language"],
                                        "memory": False, "history": []}, timeout=180)
    r.raise_for_status()
    resp = r.json()
    latency = time.perf_counter() - t0
    rate_limited, fallbacks = tb.server_log_events(mark)
    if rate_limited:
        raise tb.Degraded("server hit a 429 rate limit during this query")
    reply = resp.get("reply") or ""
    if not reply:
        raise tb.Degraded(f"empty reply, type={resp.get('type')}")

    dbg = resp.get("debug") or {}
    detected = dbg.get("input_language")
    shares = script_shares(reply)
    cand = f"(The candidate answer is written in {LANG_NAME[item['ui_language']]}.)\n" + tb.strip_citations(reply)
    j = await tb.judge(jclient, item["english_question"], item["reference_answer"], cand)

    return {
        "id": item["id"], "base_id": item["base_id"], "variant": item["variant"],
        "ui_language": item["ui_language"], "message": item["message"],
        "english_question": item["english_question"], "reference_answer": item["reference_answer"],
        "response_type": resp.get("type"), "reply": reply, "latency_s": round(latency, 3),
        "detected_input_language": detected,
        "detection_correct": detected == EXPECTED_DETECT[item["variant"]],
        "english_query_used": dbg.get("english_query"),
        "reply_script_shares": shares, "reply_script_ok": script_ok(item["ui_language"], shares),
        "confidence": resp.get("confidence"), "confidence_band": resp.get("confidence_band"),
        "pipeline_fallbacks": fallbacks, "judge": j,
        "meta": {"judge_model": tb.JUDGE_MODEL,
                 "translation_reviewed_by_native_speaker": item["translation_reviewed_by_native_speaker"],
                 "timestamp_utc": datetime.now(timezone.utc).isoformat()},
    }


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=150)
    args = ap.parse_args()
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    items = list(csv.DictReader(open(Q_FILE, encoding="utf-8-sig", newline="")))
    done = set()
    if OUT_FILE.exists():
        for line in open(OUT_FILE, encoding="utf-8"):
            try:
                done.add(json.loads(line)["id"])
            except (json.JSONDecodeError, KeyError):
                pass
    todo = [i for i in items if i["id"] not in done]
    print(f"queries={len(items)} done={len(done)} todo={len(todo)} judge={tb.JUDGE_MODEL}", flush=True)
    s = Settings()
    jclient = AsyncGroq(api_key=s.groq_api_key)
    saved = 0
    with open(OUT_FILE, "a", encoding="utf-8") as out:
        for item in todo:
            if saved >= args.limit:
                break
            row = None
            for attempt in range(3):
                try:
                    row = await run_one(jclient, item)
                    break
                except tb.Degraded as e:
                    print(f"[{item['id']}] degraded (attempt {attempt+1}): {e}", flush=True)
                    if attempt == 2:
                        print(f"STOPPING: still rate limited. saved_this_run={saved}", flush=True)
                        return
                    await asyncio.sleep(70)
                except Exception as e:  # noqa: BLE001
                    print(f"[{item['id']}] error: {repr(e)[:200]} - skipped", flush=True)
                    break
            if row is None:
                continue
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            saved += 1
            print(f"[{item['id']}] {saved} detect_ok={row['detection_correct']} "
                  f"script_ok={row['reply_script_ok']} correctness={row['judge']['correctness']}", flush=True)
    print(f"DONE saved_this_run={saved}", flush=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
