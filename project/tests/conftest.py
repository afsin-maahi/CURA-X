import hashlib
import json
import re
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cura.config import Settings  # noqa: E402
from cura.pipeline import CuraPipeline  # noqa: E402
from cura.retrieval import KnowledgeBase  # noqa: E402


class HashEmbedder:
    """Bag-of-words hashing embedder: no downloads, but overlapping words give high similarity."""
    dim = 512

    def encode(self, texts):
        out = []
        for t in texts:
            v = np.zeros(self.dim)
            for w in re.findall(r"[a-z]{3,}", t.lower()):
                v[int(hashlib.md5(w.encode()).hexdigest(), 16) % self.dim] += 1
            n = np.linalg.norm(v)
            out.append((v / n if n else v).tolist())
        return out


class FakeLLM:
    """Scripted stand-in for Groq, keyed on the `purpose` of each call. Records every call."""

    def __init__(self, overrides=None):
        self.calls = []
        self.overrides = overrides or {}
        self.client = None

    def _reply(self, purpose, messages):
        if purpose in self.overrides:
            o = self.overrides[purpose]
            return o(messages) if callable(o) else o
        user = messages[-1]["content"]
        if purpose == "translate_in":
            return "I have fever and body ache for two days"
        if purpose == "parse":
            return json.dumps({"is_health_query": True, "standalone_question": "What should I do for fever and body ache?",
                               "core_entities": ["fever", "body ache"], "sub_questions": ["How to treat fever at home?"],
                               "clinical_manifestations": "fever and body ache for two days"})
        if purpose == "triage":
            return json.dumps({"urgency": "routine", "category": "", "reason": "mild symptoms"})
        if purpose in ("answer", "consistency_sample"):
            return ("Home remedies:\n- Rest and drink plenty of fluids to stay hydrated [1]\n"
                    "- Paracetamol can reduce fever and aches [1]\n- Garlic cures all viral infections quickly\n"
                    "See a doctor if: fever lasts more than three days.\n*Consult a healthcare professional for personal advice.*")
        if purpose == "verify":
            n = len(re.findall(r"^\d+\.", user.split("Claims:")[1], flags=re.MULTILINE))
            labels = ["SUPPORTED", "SUPPORTED", "CONTRADICTED"] + ["NOT_FOUND"] * 10
            return json.dumps({"labels": [{"id": i + 1, "label": labels[i]} for i in range(n)]})
        if purpose == "relevance":
            n = len(re.findall(r"^\[\d+\]", user, flags=re.MULTILINE))
            return json.dumps({"relevant": list(range(1, n + 1))})
        if purpose == "rationale":
            return json.dumps({"rationale": ["Fever care advice comes from the MedlinePlus fever page [1]."]})
        if purpose == "translate_out":
            data = json.loads(user)
            return json.dumps({"answer": "हिंदी: " + data["answer"], "rationale": ["हिंदी: " + r for r in data["rationale"]]})
        if purpose == "smalltalk":
            return "Hello! Ask me any health question."
        raise AssertionError(f"unexpected purpose {purpose}")

    async def chat(self, messages, *, purpose, **kw):
        self.calls.append(purpose)
        return self._reply(purpose, messages)

    async def chat_json(self, messages, *, purpose, default=None, **kw):
        from cura.llm import parse_json
        self.calls.append(purpose)
        try:
            return parse_json(self._reply(purpose, messages))
        except Exception:
            return default


@pytest.fixture
def kb(tmp_path):
    kb = KnowledgeBase(str(tmp_path / "chroma"), "test", HashEmbedder())
    kb.add(["fever", "malaria"],
           ["Fever treatment at home: rest, drink plenty of fluids, and take paracetamol to reduce fever and body ache. "
            "See a doctor if fever lasts more than three days.",
            "Malaria is spread by the bite of infected female Anopheles mosquitoes. Symptoms include fever and chills."],
           [{"title": "Fever", "url": "https://medlineplus.gov/fever.html", "publisher": "MedlinePlus (NIH)"},
            {"title": "Malaria", "url": "https://medlineplus.gov/malaria.html", "publisher": "MedlinePlus (NIH)"}])
    return kb


@pytest.fixture
def settings(tmp_path):
    return Settings(groq_api_key="test", min_similarity=0.2, calibration_file=str(tmp_path / "none.json"))


@pytest.fixture
def make_pipeline(settings, kb):
    def _make(llm, knowledge_base=None):
        return CuraPipeline(settings, llm, knowledge_base or kb)
    return _make
