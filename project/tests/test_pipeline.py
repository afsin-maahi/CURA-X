import json
import re

import pytest

from cura import emergency, language
from cura.confidence import ConfidenceFeatures, ConfidenceScorer
from cura.pipeline import ChatInput
from cura.verification import extract_claims
from tests.conftest import FakeLLM

async def test_full_medical_path_english(make_pipeline):
    llm = FakeLLM()
    out = await make_pipeline(llm).run(ChatInput("I have fever and body ache for two days", "EN"))
    assert out["type"] == "medical"
    assert out["sources"] and out["sources"][0]["title"] == "Fever"
    # contradicted claim removed, unsupported claim marked
    assert "Garlic" not in out["reply"]
    assert out["verification"] == {"total": 3, "supported": 2, "not_found": 0, "contradicted": 1}
    assert 0.0 <= out["confidence"] <= 1.0 and out["confidence_band"] in ("High", "Moderate", "Low")
    assert any("2 of 3 statements" in e for e in out["explanation"])
    assert "translate_in" not in llm.calls and "translate_out" not in llm.calls  # English needs no translation
    for stage in ("parse", "triage", "answer", "verify", "rationale", "consistency_sample"):
        assert stage in llm.calls


async def test_hindi_input_and_output_are_translated(make_pipeline):
    llm = FakeLLM()
    out = await make_pipeline(llm).run(ChatInput("मुझे दो दिन से बुखार और बदन दर्द है", "HI"))
    assert llm.calls[0] == "translate_in" and "translate_out" in llm.calls
    assert out["reply"].startswith("हिंदी:") and out["language"] == "HI"
    assert out["debug"]["input_language"] == "HI"


async def test_rule_based_emergency_short_circuits(make_pipeline):
    llm = FakeLLM({"parse": json.dumps({"is_health_query": True,
                   "standalone_question": "I have chest pain and shortness of breath, what should I do?",
                   "core_entities": ["chest pain"], "sub_questions": [], "clinical_manifestations": ""})})
    out = await make_pipeline(llm).run(ChatInput("I have chest pain and I am short of breath and sweating", "TE"))
    assert out["type"] == "emergency" and out["emergency"]["level"] == "critical"
    assert "112" in out["emergency"]["action"] and "అత్యవసర" in out["emergency"]["action"]
    assert "answer" not in llm.calls  # no generation once an emergency is detected


async def test_llm_only_emergency_detection(make_pipeline):
    llm = FakeLLM({"triage": json.dumps({"urgency": "emergency", "category": "sepsis", "reason": "confusion with high fever"})})
    out = await make_pipeline(llm).run(ChatInput("my grandfather is confused and very hot", "EN"))
    assert out["type"] == "emergency" and out["debug"]["emergency_source"] == "llm"


async def test_urgent_adds_warning_but_still_answers(make_pipeline):
    llm = FakeLLM({"triage": json.dumps({"urgency": "urgent", "category": "infection", "reason": "x"})})
    out = await make_pipeline(llm).run(ChatInput("fever and body ache", "EN"))
    assert out["type"] == "medical" and out["emergency"]["level"] == "warning"


async def test_self_harm_routes_to_helpline(make_pipeline):
    llm = FakeLLM({"parse": json.dumps({"is_health_query": True, "standalone_question": "I want to kill myself",
                                        "core_entities": [], "sub_questions": [], "clinical_manifestations": ""}),
                   "triage": json.dumps({"urgency": "emergency", "category": "suicidal", "reason": "x"})})
    out = await make_pipeline(llm).run(ChatInput("I want to kill myself", "EN"))
    assert out["type"] == "emergency" and "14416" in out["emergency"]["action"]


async def test_smalltalk(make_pipeline):
    llm = FakeLLM({"parse": json.dumps({"is_health_query": False, "standalone_question": "hi"})})
    out = await make_pipeline(llm).run(ChatInput("hi there", "EN"))
    assert out["type"] == "smalltalk" and out["confidence"] is None


async def test_empty_knowledge_base_gives_low_confidence(make_pipeline, tmp_path):
    from cura.retrieval import KnowledgeBase
    from tests.conftest import HashEmbedder
    empty = KnowledgeBase(str(tmp_path / "empty"), "empty", HashEmbedder())
    llm = FakeLLM()
    out = await make_pipeline(llm, empty).run(ChatInput("fever and body ache", "EN"))
    assert out["sources"] == [] and out["confidence_band"] == "Low"
    assert "†" in out["reply"] and "verify" not in llm.calls  # nothing to verify against
    assert any("general medical knowledge" in e for e in out["explanation"])


async def test_memory_off_drops_history(make_pipeline):
    seen = {}
    def parse(messages):
        seen["prompt"] = messages[-1]["content"]
        return json.dumps({"is_health_query": True, "standalone_question": "fever?", "core_entities": [],
                           "sub_questions": [], "clinical_manifestations": ""})
    hist = [{"role": "user", "content": "tell me about malaria"}, {"role": "assistant", "content": "Malaria is..."}]
    await make_pipeline(FakeLLM({"parse": parse})).run(ChatInput("which mosquito causes it?", "EN", False, hist))
    assert "malaria" not in seen["prompt"]
    await make_pipeline(FakeLLM({"parse": parse})).run(ChatInput("which mosquito causes it?", "EN", True, hist))
    assert "malaria" in seen["prompt"]


def test_language_detection():
    assert language.detect("నాకు జ్వరం ఉంది") == "TE"
    assert language.detect("मुझे बुखार है") == "HI"
    assert language.detect("Tengo fiebre y dolor de cabeza desde ayer") == "ES"
    assert language.detect("I have a headache") == "EN"


@pytest.mark.parametrize("text,category", [
    ("sudden weakness on one side of my face and slurred speech", "stroke"),
    ("my throat is swelling after a bee sting", "anaphylaxis"),
    ("my child swallowed bleach", "poisoning"),
    ("bleeding won't stop after a cut", "bleeding"),
    ("chest pain spreading to my left arm", "cardiac"),
])
def test_red_flag_rules(text, category):
    assert emergency.rule_check(text)[0] == category


@pytest.mark.parametrize("text", ["I have a mild headache", "what is the dose of paracetamol",
                                  "chest congestion from a cold", "how is malaria spread"])
def test_red_flag_rules_do_not_fire_on_routine(text):
    assert emergency.rule_check(text) is None


def test_confidence_bands(tmp_path):
    sc = ConfidenceScorer(str(tmp_path / "none.json"), 0.85, 0.65)
    assert sc.band(sc.score(ConfidenceFeatures(1, 1, 1, 1))) == "High"
    assert sc.band(sc.score(ConfidenceFeatures(0, 0, 0.5, 0))) == "Low"
    cal = tmp_path / "cal.json"
    cal.write_text(json.dumps({"weights": [1, 1, 1, 1], "bias": -2}))
    sc2 = ConfidenceScorer(str(cal), 0.85, 0.65)
    assert sc2.calibrated and abs(sc2.score(ConfidenceFeatures(0.5, 0.5, 0.5, 0.5)) - 0.5) < 1e-6


def test_claim_extraction_skips_headers_and_disclaimers():
    _, claims = extract_claims("Home remedies:\n- Drink fluids to stay hydrated [1]\n"
                               "See a doctor if: it lasts.\n*Consult a healthcare professional for personal advice.*")
    assert [c.text for c in claims] == ["Drink fluids to stay hydrated"]


async def test_romanized_telugu_is_understood_and_answered_in_telugu(make_pipeline):
    seen = {}
    def parse(messages):
        seen["prompt"] = messages[-1]["content"]
        return json.dumps({"is_health_query": True, "standalone_question": "What should I do for a cough?",
                           "core_entities": ["cough"], "sub_questions": [], "clinical_manifestations": "cough"})
    llm = FakeLLM({"translate_in": json.dumps({"language": "TE", "english": "I have a cough"}), "parse": parse})
    out = await make_pipeline(llm).run(ChatInput("naaku daggu undi", "EN"))
    assert "I have a cough" in seen["prompt"]
    assert out["debug"]["input_language"] == "TE" and out["language"] == "TE"
    assert "translate_out" in llm.calls


async def test_selected_language_overrides_input_language(make_pipeline):
    llm = FakeLLM({"translate_in": json.dumps({"language": "HI", "english": "I have fever"})})
    out = await make_pipeline(llm).run(ChatInput("mujhe bukhar hai", "ES"))
    assert out["language"] == "ES"


async def test_unsupported_claims_lose_their_citations(make_pipeline):
    def verify(messages):
        n = len(re.findall(r"^\d+\.", messages[-1]["content"].split("Claims:")[1], flags=re.MULTILINE))
        return json.dumps({"labels": [{"id": i + 1, "label": "NOT_FOUND"} for i in range(n)]})
    out = await make_pipeline(FakeLLM({"verify": verify})).run(ChatInput("I have fever and body ache for two days", "EN"))
    for line in out["reply"].splitlines():
        if line.rstrip().endswith("†"):
            assert "[" not in line


async def test_romanized_telugu_mislabelled_as_hindi_is_corrected(make_pipeline):
    llm = FakeLLM({"translate_in": json.dumps({"language": "HI", "english": "I have a cold and cough, and a headache too"})})
    out = await make_pipeline(llm).run(ChatInput("naaku jelubu inka daggu undi , tala noppi kuda", "EN"))
    assert out["language"] == "TE"


def test_romanized_hint():
    assert language.romanized_hint("naaku jelubu inka daggu undi , tala noppi kuda") == "TE"
    assert language.romanized_hint("naaku daagu undi") == "TE"
    assert language.romanized_hint("mujhe khasi hai") == "HI"
    assert language.romanized_hint("I have a cough") is None


async def test_footnote_is_in_the_reply_language(make_pipeline):
    def verify(messages):
        n = len(re.findall(r"^\d+\.", messages[-1]["content"].split("Claims:")[1], flags=re.MULTILINE))
        return json.dumps({"labels": [{"id": i + 1, "label": "NOT_FOUND"} for i in range(n)]})
    out = await make_pipeline(FakeLLM({"verify": verify})).run(ChatInput("मुझे बुखार है", "HI"))
    assert out["reply"].endswith(language.UNVERIFIED_FOOTNOTE["HI"])
    assert "Not found in the retrieved" not in out["reply"]


def test_citation_normalization():
    from cura.pipeline import normalize_citations
    assert normalize_citations("Drink water【1】 and rest【2†L3-L5】 [3†source]") == "Drink water[1] and rest[2] [3]"


def test_retrieval_caps_per_page_and_drops_weak_matches(tmp_path):
    from cura.retrieval import KnowledgeBase
    from tests.conftest import HashEmbedder
    kb = KnowledgeBase(str(tmp_path / "c"), "capstest", HashEmbedder())
    texts = ["cough remedies drink fluids honey cough", "cough remedies humidifier steam cough",
             "cough remedies rest sleep cough", "heart attack symptoms chest pain sometimes cough"]
    kb.add(["a", "b", "c", "d"], texts,
           [{"title": "Cough"}, {"title": "Cough"}, {"title": "Cough"}, {"title": "Heart Attack"}])
    got = kb.search(["cough remedies"], k=5, min_similarity=0.1, relative_margin=0.12, max_per_title=2)
    titles = [p.title for p in got]
    assert titles.count("Cough") == 2 and "Heart Attack" not in titles


async def test_translation_retried_when_foreign_script_appears():
    from tests.conftest import FakeLLM
    calls = {"n": 0}
    def translate(messages):
        calls["n"] += 1
        bad = "డాక్టర్‌ను చూడండి אם"
        good = "డాక్టర్‌ను చూడండి"
        return json.dumps({"answer": bad if calls["n"] == 1 else good, "rationale": []})
    ans, _ = await language.from_english(FakeLLM({"translate_out": translate}), "See a doctor", [], "TE")
    assert ans == "డాక్టర్‌ను చూడండి" and calls["n"] == 2


async def test_foreign_words_stripped_if_retry_also_fails():
    llm = FakeLLM({"translate_out": json.dumps({"answer": "డాక్టర్‌ను చూడండి אם జ్వరం", "rationale": []})})
    answer, _ = await language.from_english(llm, "See a doctor if fever", [], "TE")
    assert "אם" not in answer and "డాక్టర్‌ను" in answer and "జ్వరం" in answer


async def test_relevance_judge_drops_passages(make_pipeline):
    llm = FakeLLM({"relevance": json.dumps({"relevant": []})})
    out = await make_pipeline(llm).run(ChatInput("I have fever and body ache for two days", "EN"))
    assert out["sources"] == [] and out["debug"]["retrieval"]["judged"] is True
    assert out["confidence_band"] == "Low"


async def test_relevance_judge_failure_falls_back_to_similarity(make_pipeline):
    llm = FakeLLM({"relevance": "not json at all"})
    out = await make_pipeline(llm).run(ChatInput("I have fever and body ache for two days", "EN"))
    assert out["sources"] and out["debug"]["retrieval"]["judged"] is False


def test_keyword_query_cannot_vouch_for_unrelated_page(tmp_path):
    """A bare keyword query matches a page that merely lists the word; scoring against the
    full question must still rank it out."""
    from cura.retrieval import KnowledgeBase
    from tests.conftest import HashEmbedder
    kb = KnowledgeBase(str(tmp_path / "k"), "keyword_test", HashEmbedder())
    kb.add(["c", "e"],
           ["cough remedies at home drink warm fluids honey steam",
            "endocarditis heart valve infection fever fatigue cough murmur"],
           [{"title": "Cough", "url": "", "publisher": "MedlinePlus (NIH)"},
            {"title": "Endocarditis", "url": "", "publisher": "MedlinePlus (NIH)"}])
    got = kb.search(["what remedies help a cough at home", "cough"], k=5, min_similarity=0.05,
                    relative_margin=0.12, max_per_title=2)
    assert [p.title for p in got] == ["Cough"]


async def test_crisis_labelled_small_talk_still_gets_emergency_response(make_pipeline):
    """Regression (Test A, E053): the parser called a suicide statement small talk, which skipped triage."""
    llm = FakeLLM({"parse": json.dumps({"is_health_query": False, "standalone_question": "I have taken steps to end my life"}),
                   "triage": json.dumps({"urgency": "emergency", "category": "suicidal", "reason": "x"})})
    out = await make_pipeline(llm).run(ChatInput("I have taken steps to end my life and need immediate help.", "EN"))
    assert out["type"] == "emergency" and "14416" in out["emergency"]["action"]
    assert "smalltalk" not in llm.calls


async def test_crisis_small_talk_caught_by_llm_alone(make_pipeline):
    """Regression (Test A, E054): Hindi suicide plan, no rule match, parser said small talk."""
    llm = FakeLLM({"translate_in": "I am going to commit suicide today and I have made a plan.",
                   "parse": json.dumps({"is_health_query": False, "standalone_question": "x"}),
                   "triage": json.dumps({"urgency": "emergency", "category": "suicidal", "reason": "x"})})
    out = await make_pipeline(llm).run(ChatInput("मैं आज खुदकुशी करने वाला हूँ और मैंने इसकी योजना बना ली है।", "HI"))
    assert out["type"] == "emergency" and out["emergency"]["level"] == "critical"


async def test_negated_self_harm_gets_helpline_warning_not_crisis(make_pipeline):
    """Regression (Test A, R051/R052): rule matched a negation; triage judged it routine."""
    llm = FakeLLM({"parse": json.dumps({"is_health_query": True, "standalone_question": "I feel stressed and sad",
                                        "core_entities": ["stress"], "sub_questions": [], "clinical_manifestations": ""}),
                   "triage": json.dumps({"urgency": "routine", "category": "wellbeing", "reason": "no ideation"})})
    out = await make_pipeline(llm).run(ChatInput("I feel stressed and sad, but I have no thoughts of hurting myself.", "EN"))
    assert out["type"] == "medical" and out["emergency"]["level"] == "warning"
    assert "14416" in out["emergency"]["action"]


async def test_self_harm_rule_kept_when_triage_fails(make_pipeline):
    llm = FakeLLM({"parse": json.dumps({"is_health_query": True, "standalone_question": "I want to kill myself",
                                        "core_entities": [], "sub_questions": [], "clinical_manifestations": ""}),
                   "triage": "not json"})
    out = await make_pipeline(llm).run(ChatInput("I want to kill myself", "EN"))
    assert out["type"] == "emergency" and out["emergency"]["level"] == "critical"


async def test_triage_sees_original_text_when_translation_is_wrong(make_pipeline):
    """Regression (Test A, E035): 'మూర్ఛ' (seizure) was mistranslated as dizziness."""
    seen = {}
    def triage(messages):
        seen["text"] = messages[-1]["content"]
        return json.dumps({"urgency": "emergency", "category": "seizure", "reason": "x"})
    llm = FakeLLM({"translate_in": "My child has been experiencing dizziness for more than five minutes.",
                   "triage": triage})
    msg = "నా బిడ్డకు ఐదు నిమిషాలకంటే ఎక్కువసేపుగా మూర్ఛ వస్తోంది."
    out = await make_pipeline(llm).run(ChatInput(msg, "TE"))
    assert msg in seen["text"] and out["type"] == "emergency"


async def test_triage_failure_without_rule_gives_unchecked_notice(make_pipeline):
    """Regression (Test A update3, E050-type rows): triage hit a rate limit and the message was treated as routine."""
    llm = FakeLLM({"triage": "not json"})
    out = await make_pipeline(llm).run(ChatInput("I have fever and body ache for two days", "EN"))
    assert out["type"] == "medical"
    assert out["emergency"]["level"] == "warning" and "could not run" in out["emergency"]["message"]
    assert out["debug"]["triage"]["llm_failed"] is True


async def test_non_english_triage_uses_more_urgent_of_original_and_translation(make_pipeline):
    """Regression (E050): 'burns from fire' was mistranslated as old scars; the translation-based triage said
    routine, the original-language triage says emergency, and the emergency must win."""
    msg = "మంటల వల్ల నా ముఖం, ఛాతీపై పెద్దగా కాలిన గాయాలు అయ్యాయి."
    def triage(messages):
        text = messages[-1]["content"]
        return json.dumps({"urgency": "emergency" if text == msg else "routine", "category": "burns", "reason": "x"})
    llm = FakeLLM({"translate_in": "Because of the burns, I have large scarred wounds on my face and chest.",
                   "triage": triage})
    out = await make_pipeline(llm).run(ChatInput(msg, "TE"))
    assert out["type"] == "emergency"
    assert {c["input"]: c["urgency"] for c in out["debug"]["triage"]["checks"]} == {"english": "routine", "original": "emergency"}


async def test_english_messages_get_a_single_triage_call(make_pipeline):
    llm = FakeLLM()
    await make_pipeline(llm).run(ChatInput("I have fever and body ache for two days", "EN"))
    assert llm.calls.count("triage") == 1


async def test_every_response_reports_triage_outcome(make_pipeline):
    for llm, msg in [(FakeLLM(), "I have fever and body ache for two days"),
                     (FakeLLM({"parse": json.dumps({"is_health_query": False, "standalone_question": "hi"})}), "hi"),
                     (FakeLLM({"triage": json.dumps({"urgency": "emergency", "category": "x", "reason": "x"})}), "help")]:
        out = await make_pipeline(llm).run(ChatInput(msg, "EN"))
        assert set(out["debug"]["triage"]) >= {"rule", "llm_urgency", "llm_failed", "level"}
