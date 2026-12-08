"""Relevance judging of retrieved passages (the value-driven filtering step, after MGPRAG).

Embedding similarity cannot tell a page ABOUT cough from a page that lists cough as one symptom of
an unrelated disease. A fast model reads the question and the candidates and keeps only passages
that directly help answer it."""
import logging

from .llm import LLM
from .retrieval import Passage

logger = logging.getLogger("cura.relevance")

JUDGE_PROMPT = (
    "You select evidence for a medical question. For each numbered passage decide whether it DIRECTLY "
    "helps answer the question. A passage about a different disease that only mentions a symptom from "
    "the question in passing (e.g. listing cough among the symptoms of a heart infection when the "
    "question is about an ordinary cough) is NOT relevant. "
    'Return JSON: {"relevant": [list of passage numbers that are relevant]}. The list may be empty.'
)


async def filter_relevant(llm: LLM, question: str, passages: list[Passage], k: int) -> tuple[list[Passage], dict]:
    """Return (kept passages, debug info). On any failure, fall back to the top-k by similarity."""
    if not passages:
        return [], {"judged": False}
    listing = "\n\n".join(f"[{i}] {p.title}: {p.text[:600]}" for i, p in enumerate(passages, 1))
    data = await llm.chat_json(
        [{"role": "system", "content": JUDGE_PROMPT},
         {"role": "user", "content": f"Question: {question}\n\nPassages:\n{listing}"}],
        purpose="relevance", fast=True, max_tokens=200, default=None)
    ids = (data or {}).get("relevant") if isinstance(data, dict) else None
    if not isinstance(ids, list):
        logger.warning("relevance judge unavailable; keeping top-%d by similarity", k)
        return passages[:k], {"judged": False}
    keep = {int(i) for i in ids if str(i).strip().isdigit()}
    kept = [p for i, p in enumerate(passages, 1) if i in keep][:k]
    dropped = [p.title for i, p in enumerate(passages, 1) if i not in keep]
    logger.info("relevance: kept %d of %d (dropped: %s)", len(kept), len(passages), ", ".join(dropped) or "none")
    return kept, {"judged": True, "dropped": dropped}
