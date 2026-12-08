"""Hallucination verification: split the answer into claims and check each against the evidence."""
import re
from dataclasses import dataclass, field

from .llm import LLM
from .retrieval import Passage, evidence_block

UNVERIFIED_MARK = " †"

VERIFY_PROMPT = (
    "You check a medical answer against evidence. For each numbered claim decide whether the evidence "
    "SUPPORTS it, CONTRADICTS it, or says nothing about it (NOT_FOUND). Judge meaning, not wording. "
    'Return JSON: {"labels": [{"id": 1, "label": "SUPPORTED"}, ...]} with one entry per claim.'
)

_SKIP = re.compile(r"consult a healthcare professional|^see a doctor if", re.IGNORECASE)


@dataclass
class Claim:
    id: int
    line_index: int
    text: str
    label: str = "NOT_FOUND"


@dataclass
class VerificationResult:
    answer: str
    total: int = 0
    supported: int = 0
    not_found: int = 0
    contradicted: int = 0
    removed: list[str] = field(default_factory=list)

    @property
    def support_ratio(self) -> float:
        return self.supported / self.total if self.total else 0.0


def extract_claims(answer: str) -> tuple[list[str], list[Claim]]:
    lines = answer.split("\n")
    claims: list[Claim] = []
    for i, line in enumerate(lines):
        text = re.sub(r"^\s*([-*•]|\d+[.)])\s*", "", line).strip().strip("*_").strip()
        if len(text.split()) < 4 or text.endswith(":") or _SKIP.search(text):
            continue
        claims.append(Claim(len(claims) + 1, i, re.sub(r"\s*\[\d+(,\s*\d+)*\]", "", text)))
    return lines, claims


async def verify(llm: LLM, answer: str, passages: list[Passage]) -> VerificationResult:
    lines, claims = extract_claims(answer)
    if not claims:
        return VerificationResult(answer)
    if passages:
        listing = "\n".join(f"{c.id}. {c.text}" for c in claims)
        data = await llm.chat_json(
            [{"role": "system", "content": VERIFY_PROMPT},
             {"role": "user", "content": f"Evidence:\n{evidence_block(passages)}\n\nClaims:\n{listing}"}],
            purpose="verify", max_tokens=600, default={"labels": []})
        labels = {int(x.get("id", -1)): str(x.get("label", "")).upper()
                  for x in (data or {}).get("labels", []) if isinstance(x, dict)}
        for c in claims:
            if labels.get(c.id) in ("SUPPORTED", "CONTRADICTED", "NOT_FOUND"):
                c.label = labels[c.id]

    result = VerificationResult(answer, total=len(claims))
    drop: set[int] = set()
    for c in claims:
        if c.label == "SUPPORTED":
            result.supported += 1
        elif c.label == "CONTRADICTED":
            result.contradicted += 1
            result.removed.append(c.text)
            drop.add(c.line_index)
        else:
            result.not_found += 1
            # The cited source does not back this line, so remove its citation markers
            unsupported = re.sub(r"\s*\[\d+(,\s*\d+)*\]", "", lines[c.line_index]).rstrip()
            lines[c.line_index] = unsupported + UNVERIFIED_MARK
    kept = [l for i, l in enumerate(lines) if i not in drop]
    # The † footnote is added by the pipeline after translation (see language.UNVERIFIED_FOOTNOTE)
    result.answer = "\n".join(kept).strip()
    return result
