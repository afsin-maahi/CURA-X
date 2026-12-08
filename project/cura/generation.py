"""Evidence-grounded answer generation, self-consistency samples, and small-talk replies."""
import asyncio

from .language import LANGUAGES
from .llm import LLM
from .retrieval import Passage, evidence_block

ANSWER_PROMPT = (
    "You are CURA-X, a careful medical assistant. Answer in English, directly, in under 150 words. "
    "Base your answer on the numbered evidence below and put its number in brackets, e.g. [2], after "
    "each statement taken from it. If the evidence does not cover something essential, you may add "
    "brief general medical knowledge without a citation, but never invent sources. "
    "Use short plain bullet points where they help; no tables, dividers or long headers; no greetings. "
    "For symptoms or 'what should I do' questions use only the relevant groups among 'Home remedies:' and "
    "'OTC options:', then one line 'See a doctor if: ...'. For questions about a condition, medicine, dose "
    "or test, answer directly and add 'See a doctor if: ...' only when relevant. For follow-ups answer only "
    "the new question. Finish with: '*Consult a healthcare professional for personal advice.*'\n\n"
    "Evidence:\n{evidence}"
)


def _messages(question: str, history: list[dict], passages: list[Passage]) -> list[dict]:
    return ([{"role": "system", "content": ANSWER_PROMPT.format(evidence=evidence_block(passages))}]
            + history[-6:] + [{"role": "user", "content": question}])


async def generate(llm: LLM, question: str, history: list[dict], passages: list[Passage]) -> str:
    return await llm.chat(_messages(question, history, passages), purpose="answer",
                          temperature=0.3, max_tokens=600)


async def sample_answers(llm: LLM, question: str, history: list[dict], passages: list[Passage], n: int) -> list[str]:
    """Extra higher-temperature generations used only to measure answer consistency."""
    async def one() -> str:
        try:
            return await llm.chat(_messages(question, history, passages), purpose="consistency_sample",
                                  fast=True, temperature=0.9, max_tokens=350)
        except Exception:
            return ""
    outs = await asyncio.gather(*[one() for _ in range(max(n, 0))])
    return [o for o in outs if o]


async def smalltalk(llm: LLM, message: str, lang: str) -> str:
    return await llm.chat(
        [{"role": "system", "content": (
            f"You are CURA-X, a friendly medical assistant. Reply in {LANGUAGES[lang]} in one or two "
            "friendly sentences and invite the user to ask a health question. No bullet points.")},
         {"role": "user", "content": message}],
        purpose="smalltalk", temperature=0.5, max_tokens=120)
