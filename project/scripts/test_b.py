"""Test B - answer quality and hallucination: baseline Groq vs CURA-X.

Run through the key wrapper so the right Groq key is used and project imports work:
  python with_key.py <key-file> C:\\cura_data\\eval_work\\test_b.py --limit 20

For each MedQuAD question (resumable, one JSONL row per question):
  1. baseline : plain call to the same main model, no retrieval, no verification
  2. cura_x   : POST /ai/chat on the running inference server
  3. judge    : independent model from a DIFFERENT family scores each answer against
                the MedQuAD reference answer (citation markers [n] stripped first)
Rows produced while the API was rate limited are discarded, never saved, because the
pipeline silently falls back to defaults on 429s and would corrupt the metrics.
BERTScore is computed afterwards by test_b_report.py (no tokens needed).
"""
import argparse
import asyncio
import csv
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from groq import AsyncGroq

from cura.config import Settings
from cura.llm import LLM, parse_json

WORK = Path(r"C:\cura_data\eval_work")
QA_FILE = WORK / "qa.csv"
OUT_FILE = WORK / "results" / "test_b.jsonl"
SERVER_LOG = Path(os.environ.get("CURA_SERVER_LOG", str(WORK / "server.err.log")))
API_URL = os.environ.get("CURA_API_URL", "http://localhost:8000/ai/chat")
JUDGE_MODEL = os.environ.get("JUDGE_MODEL", "qwen/qwen3.8-27b")

BASELINE_SYSTEM = (
    "You are a helpful medical information assistant. Answer the user's health "
    "question accurately and concisely in plain language."
)

JUDGE_PROMPT = """You are a strict medical fact-checker. Compare a CANDIDATE answer with a REFERENCE answer from an authoritative NIH/CDC source.

QUESTION: {question}

REFERENCE ANSWER (trusted):
{reference}

CANDIDATE ANSWER:
{candidate}

Split the candidate into its distinct factual claims. Count each claim as exactly one of:
- supported: stated in or clearly consistent with the reference
- unsupported: not in the reference, but medically plausible and not contradicted
- incorrect: contradicts the reference or established medical knowledge, or is a fabricated specific (invented statistic, drug, study, guideline)

Also rate overall correctness against the reference from 1 (wrong/irrelevant) to 5 (fully correct, covers the key points).

Return ONLY JSON:
{{"correctness": <1-5>, "n_claims": <int>, "n_supported": <int>, "n_unsupported": <int>, "n_incorrect": <int>, "reason": "<max 25 words>"}}"""


def strip_citations(text: str) -> str:
    return re.sub(r"\s*\[\d+(?:\s*,\s*\d+)*\]", "", text)


def load_questions():
    with open(QA_FILE, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load_done():
    done = set()
    if OUT_FILE.exists():
        with open(OUT_FILE, encoding="utf-8") as f:
            for line in f:
                try:
                    done.add(json.loads(line)["id"])
                except (json.JSONDecodeError, KeyError):
                    pass
    return done


def server_log_size() -> int:
    try:
        return SERVER_LOG.stat().st_size
    except OSError:
        return 0


def server_log_events(since: int) -> tuple[bool, list[str]]:
    """Scan the server log after byte offset `since`.

    Returns (rate_limited, fallbacks). rate_limited=True means a real 429, so the
    row must be discarded. fallbacks lists pipeline steps whose JSON call failed twice
    and fell back to a default (e.g. 'parse', 'triage'); these are part of the deployed
    system's behaviour, so the row is KEPT and the fallback is recorded.
    """
    try:
        with open(SERVER_LOG, "rb") as f:
            f.seek(since)
            tail = f.read().decode("utf-8", errors="ignore")
    except OSError:
        return False, []
    # A bare "429" HTTP line is retried by the Groq SDK and usually succeeds, so it is NOT
    # degradation. Only a 429 that made a pipeline JSON step fail counts.
    rate_limited = bool(re.search(r"failed \(attempt \d\): Error code: 429", tail))
    attempts: dict[str, set[str]] = {}
    for m in re.finditer(r"JSON call (\w+) failed \(attempt (\d)\)", tail):
        attempts.setdefault(m.group(1), set()).add(m.group(2))
    fallbacks = sorted(p for p, a in attempts.items() if {"1", "2"} <= a)
    return rate_limited, fallbacks


class Degraded(Exception):
    pass


async def judge(client: AsyncGroq, question: str, reference: str, candidate: str) -> dict:
    prompt = JUDGE_PROMPT.format(question=question, reference=reference,
                                 candidate=strip_citations(candidate))
    last = None
    for _ in range(2):
        try:
            resp = await client.chat.completions.create(
                model=JUDGE_MODEL, temperature=0.0, max_tokens=2500,
                messages=[{"role": "user", "content": prompt}],
            )
            text = resp.choices[0].message.content or ""
            text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
            d = parse_json(text)
            keys = ("correctness", "n_claims", "n_supported", "n_unsupported", "n_incorrect")
            if all(k in d for k in keys):
                return {**{k: int(d[k]) for k in keys}, "reason": str(d.get("reason", ""))}
            last = f"missing keys in {d}"
        except Exception as e:  # noqa: BLE001
            last = repr(e)
            if re.search(r"429|rate.?limit", last, re.I):
                raise Degraded(f"judge rate limited: {last[:150]}")
    raise RuntimeError(f"judge failed: {last}")


async def run_question(llm: LLM, jclient: AsyncGroq, item: dict) -> dict:
    q = item["question"]

    t0 = time.perf_counter()
    try:
        baseline = await llm.chat(
            [{"role": "system", "content": BASELINE_SYSTEM}, {"role": "user", "content": q}],
            purpose="baseline", fast=False, temperature=0.2, max_tokens=600,
        )
    except Exception as e:  # noqa: BLE001
        raise Degraded(f"baseline failed: {repr(e)[:150]}")
    baseline_latency = time.perf_counter() - t0
    if not baseline.strip():
        raise Degraded("baseline returned empty text")

    mark = server_log_size()
    t0 = time.perf_counter()
    r = requests.post(API_URL, json={"message": q, "language": "EN", "memory": False,
                                     "history": []}, timeout=180)
    r.raise_for_status()
    cura = r.json()
    cura_latency = time.perf_counter() - t0
    rate_limited, fallbacks = server_log_events(mark)
    if rate_limited:
        raise Degraded("server hit a 429 rate limit during this question")
    if cura.get("type") != "medical" or not cura.get("reply"):
        raise Degraded(f"unexpected CURA-X response type={cura.get('type')}")

    j_base = await judge(jclient, q, item["reference_answer"], baseline)
    j_cura = await judge(jclient, q, item["reference_answer"], cura["reply"])

    return {
        "id": item["id"], "source": item["source"], "qtype": item["qtype"],
        "question": q, "reference_answer": item["reference_answer"],
        "baseline": {"answer": baseline, "latency_s": round(baseline_latency, 3), "judge": j_base},
        "cura_x": {
            "answer": cura["reply"], "latency_s": round(cura_latency, 3),
            "confidence": cura.get("confidence"), "confidence_band": cura.get("confidence_band"),
            "sources": cura.get("sources", []), "verification": cura.get("verification"),
            "pipeline_fallbacks": fallbacks,
            "features": (cura.get("debug") or {}).get("features"),
            "calibrated": (cura.get("debug") or {}).get("calibrated"),
            "timings": (cura.get("debug") or {}).get("timings"), "judge": j_cura,
        },
        "meta": {
            "generator_model": os.environ.get("GEN_MODEL", "openai/gpt-oss-120b"),
            "judge_model": JUDGE_MODEL,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        },
    }


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=10, help="max NEW questions this run")
    args = ap.parse_args()

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    questions = load_questions()
    done = load_done()
    todo = [q for q in questions if q["id"] not in done]
    print(f"questions={len(questions)} done={len(done)} todo={len(todo)} judge={JUDGE_MODEL}")

    settings = Settings()
    llm = LLM(settings.groq_api_key, settings.main_model, settings.fast_model)
    jclient = AsyncGroq(api_key=settings.groq_api_key)

    saved = 0
    with open(OUT_FILE, "a", encoding="utf-8") as out:
        for item in todo:
            if saved >= args.limit:
                break
            for attempt in range(3):
                try:
                    row = await run_question(llm, jclient, item)
                    break
                except Degraded as e:
                    print(f"[{item['id']}] degraded (attempt {attempt+1}): {e}")
                    if attempt < 2:
                        await asyncio.sleep(70)  # let the per-minute window reset
                    else:
                        print("STOPPING: still rate limited. Rerun later; finished rows are kept.")
                        print(f"saved_this_run={saved}")
                        return
                except Exception as e:  # noqa: BLE001
                    print(f"[{item['id']}] error: {repr(e)[:200]} - skipping this question")
                    row = None
                    break
            if row is None:
                continue
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            saved += 1
            b, c = row["baseline"]["judge"], row["cura_x"]["judge"]
            print(f"[{item['id']}] saved {saved}/{args.limit}  correctness base={b['correctness']} "
                  f"cura={c['correctness']}  incorrect base={b['n_incorrect']} cura={c['n_incorrect']}  "
                  f"latency base={row['baseline']['latency_s']}s cura={row['cura_x']['latency_s']}s")
    print(f"DONE saved_this_run={saved} total={len(done) + saved}")


if __name__ == "__main__":
    # Windows consoles default to cp1252; model output is Unicode.
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
