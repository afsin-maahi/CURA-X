"""CURA-X query workflow (Algorithm 1 in the paper)."""
import asyncio
import re
import logging
import time
from dataclasses import dataclass, field

from . import emergency, explain, generation, language, relevance, verification
from .confidence import ConfidenceScorer, features
from .config import Settings
from .llm import LLM
from .parsing import parse_task
from .retrieval import KnowledgeBase


def normalize_citations(text: str) -> str:
    """GPT-OSS sometimes writes 【1】 or [1†L3]; turn every variant into [1]."""
    text = re.sub(r"【\s*(\d+)[^】]*】", r"[\1]", text)
    return re.sub(r"\[(\d+)†[^\]]*\]", r"[\1]", text)

logger = logging.getLogger("cura.pipeline")


@dataclass
class ChatInput:
    message: str
    language: str = "EN"
    memory: bool = True
    history: list[dict] = field(default_factory=list)


def clean_history(history: list[dict]) -> list[dict]:
    """Keep only strictly alternating user→assistant turns, ending with an assistant turn."""
    out, expected = [], "user"
    for turn in history[-10:]:
        role, content = turn.get("role"), (turn.get("content") or "").strip()
        if role == expected and content:
            out.append({"role": role, "content": content})
            expected = "assistant" if expected == "user" else "user"
    if out and out[-1]["role"] == "user":
        out = out[:-1]
    return out


class CuraPipeline:
    def __init__(self, settings: Settings, llm: LLM, kb: KnowledgeBase):
        self.s, self.llm, self.kb = settings, llm, kb
        self.scorer = ConfidenceScorer(settings.calibration_file, settings.high_threshold, settings.moderate_threshold)

    @staticmethod
    def _triage_debug(rule, triage: dict, risk) -> dict:
        """What the emergency screen saw and decided, so evaluation can separate real decisions
        from rate-limit failures."""
        return {"rule": rule[0] if rule else None, "llm_urgency": triage.get("urgency"),
                "llm_failed": bool(triage.get("failed")), "checks": triage.get("checks", []),
                "level": risk.level, "category": risk.category, "source": risk.source}

    @staticmethod
    def _emergency_response(risk, out_lang: str, timings: dict, in_lang: str, triage_debug: dict | None = None) -> dict:
        return {"reply": emergency.emergency_reply(risk, out_lang), "type": "emergency",
                "language": out_lang, "confidence": None, "confidence_band": None,
                "emergency": emergency.advisory(risk, out_lang), "sources": [], "explanation": [],
                "debug": {"timings": timings, "input_language": in_lang, "emergency_source": risk.source,
                          "emergency_category": risk.category, "triage": triage_debug}}

    async def run(self, req: ChatInput) -> dict:
        timings: dict[str, float] = {}
        t = time.perf_counter()

        def mark(stage: str) -> None:
            nonlocal t
            now = time.perf_counter()
            timings[stage] = round(now - t, 3)
            t = now

        history = clean_history(req.history) if req.memory else []

        # Steps 1-2: language identification (incl. romanized Hindi/Telugu) and translation to English
        in_lang, english = await language.identify_and_translate(self.llm, req.message)
        # Reply in the selected language; with the default (English) selected, follow the user's language
        out_lang = language.normalize(req.language)
        if out_lang == "EN" and in_lang in ("HI", "TE", "ES"):
            out_lang = in_lang
        mark("translate_in")

        # Step 3: task parsing
        parsed = await parse_task(self.llm, english, history)
        mark("parse")
        # Step 4: emergency screening runs on EVERY message, before the small-talk branch, because the
        # parser can label a crisis message ("I have taken steps to end my life") as not a health query.
        # Triage also sees the original message, so a translation error cannot hide an emergency.
        english_description = " ".join(x for x in [english, parsed.standalone_question,
                                                    parsed.clinical_manifestations] if x)
        rule = emergency.rule_check(english_description)
        triage_task = asyncio.create_task(
            emergency.screen(self.llm, english_description, req.message, in_lang))

        if not parsed.is_health_query:
            triage = await triage_task
            risk = emergency.combine(rule, triage)
            if risk.level == "none":
                reply = await generation.smalltalk(self.llm, req.message, out_lang)
                return {"reply": reply, "type": "smalltalk", "language": out_lang, "confidence": None,
                        "debug": {"timings": timings, "input_language": in_lang,
                                  "triage": self._triage_debug(rule, triage, risk)}}
            if risk.level == "critical":
                mark("triage_and_retrieval")
                return self._emergency_response(risk, out_lang, timings, in_lang, self._triage_debug(rule, triage, risk))
            # warning level: treat it as a health question and answer it with the advisory attached

        # Steps 5-6 run in parallel with triage: precision retrieval + relevance judging
        async def retrieve():
            candidates = await asyncio.to_thread(
                self.kb.search, parsed.retrieval_queries(), self.s.top_k, self.s.min_similarity,
                self.s.relative_margin, self.s.max_per_title, self.s.top_k + 3)
            return await relevance.filter_relevant(self.llm, parsed.standalone_question, candidates, self.s.top_k)

        triage, (passages, relevance_debug) = await asyncio.gather(triage_task, retrieve())
        risk = emergency.combine(rule, triage)
        mark("triage_and_retrieval")

        triage_debug = self._triage_debug(rule, triage, risk)
        if risk.level == "critical":  # short-circuit to an urgent-care advisory
            return self._emergency_response(risk, out_lang, timings, in_lang, triage_debug)

        # Step 7: grounded generation, then verification + consistency samples + rationale in parallel
        draft = normalize_citations(await generation.generate(self.llm, parsed.standalone_question, history, passages))
        mark("generate")
        ver, samples, why = await asyncio.gather(
            verification.verify(self.llm, draft, passages),
            generation.sample_answers(self.llm, parsed.standalone_question, history, passages, self.s.consistency_samples),
            explain.rationale(self.llm, parsed.standalone_question, draft, passages),
        )
        mark("verify_sample_rationale")

        vecs = await asyncio.to_thread(self.kb.embedder.encode, [draft, *samples])
        feats = features([p.similarity for p in passages], self.s.top_k, vecs[0], vecs[1:], ver.support_ratio)
        score = self.scorer.score(feats)
        band = self.scorer.band(score)

        # Step 8: evidence trail and rationale; Step 9: translate back
        rationale = why + explain.check_summary(passages, ver)
        reply, rationale = await language.from_english(self.llm, ver.answer, rationale, out_lang)
        reply = normalize_citations(reply)
        rationale = [normalize_citations(r) for r in rationale]
        if ver.not_found:
            reply = reply.rstrip() + "\n\n" + language.UNVERIFIED_FOOTNOTE[out_lang]
        mark("translate_out")

        return {
            "reply": reply,
            "type": "medical",
            "language": out_lang,
            "confidence": score,
            "confidence_band": band,
            "sources": explain.sources(passages),
            "explanation": rationale,
            "emergency": emergency.advisory(risk, out_lang) if risk.level == "warning" else None,
            "verification": {"total": ver.total, "supported": ver.supported, "not_found": ver.not_found,
                             "contradicted": ver.contradicted},
            "debug": {"timings": timings, "input_language": in_lang, "english_query": english,
                      "standalone_question": parsed.standalone_question, "entities": parsed.core_entities,
                      "triage": triage_debug,
                      "retrieval": {"queries": parsed.retrieval_queries(),
                                    "sources": [{"title": p.title, "similarity": round(p.similarity, 3)} for p in passages],
                                    **relevance_debug},
                      "features": dict(zip(["retrieval", "coverage", "consistency", "support"], feats.as_list())),
                      "calibrated": self.scorer.calibrated},
        }
