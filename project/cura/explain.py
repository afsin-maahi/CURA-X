"""Explainable-AI layer: evidence-only rationale plus a plain summary of what was checked."""
from .llm import LLM
from .retrieval import Passage, evidence_block
from .verification import VerificationResult

RATIONALE_PROMPT = (
    "Explain to a patient, in 2-3 short bullet sentences, why the answer below follows from the numbered "
    "evidence. Use only the evidence, cite it as [n], and do not add new medical facts. "
    'Return JSON: {"rationale": ["...", "..."]}.'
)


async def rationale(llm: LLM, question: str, answer: str, passages: list[Passage]) -> list[str]:
    if not passages:
        return []
    data = await llm.chat_json(
        [{"role": "system", "content": RATIONALE_PROMPT},
         {"role": "user", "content": f"Question: {question}\n\nAnswer:\n{answer}\n\nEvidence:\n{evidence_block(passages)}"}],
        purpose="rationale", max_tokens=350, default={"rationale": []})
    return [str(r) for r in (data or {}).get("rationale", [])][:3]


def check_summary(passages: list[Passage], v: VerificationResult) -> list[str]:
    out = []
    if passages:
        out.append(f"Searched the medical knowledge base and used {len(passages)} relevant source passage(s).")
    else:
        out.append("No sufficiently relevant source was found, so this answer relies on general medical knowledge.")
    if v.total:
        line = f"{v.supported} of {v.total} statements were confirmed by the sources"
        if v.not_found:
            line += f"; {v.not_found} not found in them are marked †"
        if v.contradicted:
            line += f"; {v.contradicted} contradicted by them were removed"
        out.append(line + ".")
    out.append("General information only — not a diagnosis or a personal medical plan.")
    return out


def sources(passages: list[Passage]) -> list[dict]:
    return [{"title": p.title, "publisher": p.publisher, "url": p.url,
             "snippet": (p.text[:220] + "…") if len(p.text) > 220 else p.text} for p in passages]
