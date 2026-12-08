"""Task parsing (after MGPRAG): split a query into core entities, sub-questions and manifestations."""
from dataclasses import dataclass, field

from .llm import LLM

PARSE_PROMPT = (
    "You analyse messages sent to a medical assistant. Using the conversation so far to resolve "
    "follow-ups (e.g. 'which mosquito causes it?' after a malaria question), return JSON with:\n"
    '  "is_health_query": true if the message asks about health, symptoms, conditions, medicines, '
    "tests or wellbeing; false for greetings, thanks or unrelated small talk,\n"
    '  "standalone_question": the message rewritten in English as a self-contained question,\n'
    '  "core_entities": list of medical entities (conditions, symptoms, drugs, body parts, tests),\n'
    '  "sub_questions": 1-3 short English sub-questions that together answer the message,\n'
    '  "clinical_manifestations": one English sentence summarising the patient\'s reported symptoms, '
    'duration and context, or "" if none.\n'
    "Return only the JSON object."
)


@dataclass
class ParsedQuery:
    is_health_query: bool
    standalone_question: str
    core_entities: list[str] = field(default_factory=list)
    sub_questions: list[str] = field(default_factory=list)
    clinical_manifestations: str = ""

    def retrieval_queries(self) -> list[str]:
        qs = [self.standalone_question, *self.sub_questions]
        if self.core_entities or self.clinical_manifestations:
            qs.append(" ".join([*self.core_entities, self.clinical_manifestations]).strip())
        seen, out = set(), []
        for q in qs:
            q = (q or "").strip()
            if q and q.lower() not in seen:
                seen.add(q.lower())
                out.append(q)
        return out[:5]


def _history_block(history: list[dict]) -> str:
    lines = [f"{t['role']}: {t['content'][:400]}" for t in history[-6:]]
    return "\n".join(lines) if lines else "(no earlier messages)"


async def parse_task(llm: LLM, english_message: str, history: list[dict]) -> ParsedQuery:
    data = await llm.chat_json(
        [{"role": "system", "content": PARSE_PROMPT},
         {"role": "user", "content": f"Conversation so far:\n{_history_block(history)}\n\nNew message:\n{english_message}"}],
        purpose="parse", fast=True, max_tokens=500, default=None)
    if not isinstance(data, dict):
        # Parser unavailable: treat as a health question and retrieve on the raw text
        return ParsedQuery(True, english_message, [], [english_message], "")
    return ParsedQuery(
        is_health_query=bool(data.get("is_health_query", True)),
        standalone_question=str(data.get("standalone_question") or english_message),
        core_entities=[str(e) for e in (data.get("core_entities") or [])][:10],
        sub_questions=[str(q) for q in (data.get("sub_questions") or [])][:3],
        clinical_manifestations=str(data.get("clinical_manifestations") or ""),
    )
