"""Multilingual layer: language identification and translation to/from English."""
import json
import re

from langdetect import DetectorFactory, detect as _ld_detect, detect_langs

from .llm import LLM

DetectorFactory.seed = 0

LANGUAGES = {"EN": "English", "HI": "Hindi", "TE": "Telugu", "ES": "Spanish"}


def normalize(code: str | None) -> str:
    code = (code or "EN").strip().upper()
    return code if code in LANGUAGES else "EN"


def detect(text: str) -> str:
    """Script check first (reliable for Indic scripts), langdetect for Latin-script text."""
    letters = [c for c in text if c.isalpha()]
    if letters:
        telugu = sum("\u0C00" <= c <= "\u0C7F" for c in letters)
        deva = sum("\u0900" <= c <= "\u097F" for c in letters)
        if telugu / len(letters) > 0.3:
            return "TE"
        if deva / len(letters) > 0.3:
            return "HI"
    try:
        return "ES" if _ld_detect(text) == "es" else "EN"
    except Exception:
        return "EN"


def _script(text: str) -> str | None:
    """Return HI/TE when the text is written in Devanagari/Telugu script."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return None
    if sum("\u0C00" <= c <= "\u0C7F" for c in letters) / len(letters) > 0.3:
        return "TE"
    if sum("\u0900" <= c <= "\u097F" for c in letters) / len(letters) > 0.3:
        return "HI"
    return None


def _confidently_english(text: str) -> bool:
    if len(text.split()) < 3:
        return False
    try:
        top = detect_langs(text)[0]
        return top.lang == "en" and top.prob >= 0.90
    except Exception:
        return False


# Common words in romanized (Latin-letter) Telugu and Hindi. Models often confuse the two,
# so a clear word-level majority decides the language before the model is asked.
TELUGU_WORDS = {
    "naaku", "naku", "nenu", "naa", "undi", "unnadi", "unnai", "unnayi", "ledu", "kuda", "kooda",
    "inka", "chala", "noppi", "jwaram", "jvaram", "daggu", "dhaggu", "jalubu", "jelubu", "tala",
    "kadupu", "gonthu", "pannu", "vaanti", "vanti", "emi", "enti", "ela", "cheyali", "vachindi",
    "avutundi", "roju", "rojulu", "nunchi", "mandu", "mandulu", "ekkuva", "takkuva",
}
HINDI_WORDS = {
    "mujhe", "mujhko", "mera", "meri", "mere", "hai", "hain", "nahi", "nahin", "kya", "kaise",
    "bukhar", "bukhaar", "khansi", "khaansi", "khasi", "dard", "sardi", "zukam", "jukam", "ulti",
    "dast", "raha", "rahi", "gaya", "gayi", "kuch", "bahut", "dawai", "dawa", "sar", "gala",
}


def romanized_hint(text: str) -> str | None:
    words = re.findall(r"[a-z]+", text.lower())
    te = sum(w in TELUGU_WORDS for w in words)
    hi = sum(w in HINDI_WORDS for w in words)
    if te >= 2 and te > hi:
        return "TE"
    if hi >= 2 and hi > te:
        return "HI"
    return None


IDENTIFY_PROMPT = (
    "Identify the language of a message sent to a medical assistant and translate it into English. "
    "It may be English, Spanish, or Hindi or Telugu typed in Latin letters, sometimes mixed with English "
    "and often misspelled. Romanized Telugu symptom words: daggu = cough, jalubu/jelubu = cold, "
    "jwaram = fever, tala noppi = headache, kadupu noppi = stomach ache, gonthu noppi = sore throat, "
    "pannu noppi = toothache, vaanti = vomiting, undi = 'there is / I have', kuda = also, inka = and. "
    "Romanized Hindi symptom words: khansi = cough, sardi/zukam = cold, bukhar = fever, sar dard = "
    "headache, pet dard = stomach ache, gale mein kharash = sore throat, daant dard = toothache, "
    "ulti = vomiting. Preserve every symptom, duration, number, body part and medicine name. "
    'Return JSON: {"language": "EN"|"HI"|"TE"|"ES"|"OTHER", "english": "<English translation, or the '
    'original text if it is already English>"}'
)


async def identify_and_translate(llm: LLM, text: str) -> tuple[str, str]:
    """Return (language code, English text). Handles native scripts and romanized Hindi/Telugu."""
    script = _script(text)
    if script:
        return script, await to_english(llm, text, script)
    hint = romanized_hint(text)
    if not hint and _confidently_english(text):
        return "EN", text
    system = IDENTIFY_PROMPT
    if hint:
        system += f"\nThis message is romanized {LANGUAGES[hint]}."
    data = await llm.chat_json(
        [{"role": "system", "content": system}, {"role": "user", "content": text}],
        purpose="translate_in", max_tokens=400, default=None)
    if not isinstance(data, dict):
        return hint or "EN", text
    lang = str(data.get("language", "EN")).upper()
    lang = hint or (lang if lang in LANGUAGES else "EN")
    return lang, str(data.get("english") or text)


async def to_english(llm: LLM, text: str, src: str) -> str:
    if src == "EN":
        return text
    out = await llm.chat(
        [{"role": "system", "content": (
            f"Translate the user's {LANGUAGES[src]} message into English for a medical assistant. "
            "Preserve every symptom, duration, number, body part and medicine name exactly. "
            "Output only the English translation, nothing else.")},
         {"role": "user", "content": text}],
        purpose="translate_in", temperature=0.0, max_tokens=400)
    return out or text


# Scripts that should never appear in a reply in the given language
_FOREIGN = {
    "HI": r"[\u0590-\u05FF\u0600-\u06FF\u0400-\u04FF\u0C00-\u0C7F\u4E00-\u9FFF\u3040-\u30FF\u0E00-\u0E7F]",
    "TE": r"[\u0590-\u05FF\u0600-\u06FF\u0400-\u04FF\u0900-\u097F\u4E00-\u9FFF\u3040-\u30FF\u0E00-\u0E7F]",
    "ES": r"[\u0590-\u05FF\u0600-\u06FF\u0400-\u04FF\u0900-\u097F\u0C00-\u0C7F\u4E00-\u9FFF]",
}


def has_foreign_script(text: str, lang: str) -> bool:
    pattern = _FOREIGN.get(lang)
    return bool(pattern and re.search(pattern, text))


def strip_foreign(text: str, lang: str) -> str:
    pattern = _FOREIGN.get(lang)
    if not pattern:
        return text
    kept = [w for w in re.split(r"(\s+)", text) if not re.search(pattern, w)]
    return re.sub(r"[ \t]{2,}", " ", "".join(kept))


async def from_english(llm: LLM, answer: str, rationale: list[str], tgt: str) -> tuple[str, list[str]]:
    if tgt == "EN":
        return answer, rationale
    script = {"HI": " in Devanagari script", "TE": " in Telugu script"}.get(tgt, "")
    system = (
        f"Translate the JSON values from English into {LANGUAGES[tgt]}{script}. Keep the JSON keys, "
        "markdown, bullet structure, citation markers like [1] and the † symbol unchanged. Use only "
        f"{LANGUAGES[tgt]}{script}, plus Latin letters for medicine names and digits; never words from any "
        "other language. Keep common medicine names recognisable. Return JSON: "
        '{"answer": "...", "rationale": ["...", "..."]}')
    payload = json.dumps({"answer": answer, "rationale": rationale}, ensure_ascii=False)
    best = None
    for _ in range(2):  # retry once if a word from another script slips in
        data = await llm.chat_json([{"role": "system", "content": system}, {"role": "user", "content": payload}],
                                   purpose="translate_out", max_tokens=2500, default=None)
        if not data or not data.get("answer"):
            continue
        result = (str(data["answer"]), [str(r) for r in (data.get("rationale") or rationale)])
        best = result
        if not has_foreign_script(result[0] + " ".join(result[1]), tgt):
            return result
    if best is None:
        return answer, rationale  # translation failed: fall back to English rather than fail
    # Retry still had stray words from another script: drop just those words
    return strip_foreign(best[0], tgt), [strip_foreign(r, tgt) for r in best[1]]


# Footnote for statements the sources did not support; added after translation so it is always localized.
UNVERIFIED_FOOTNOTE = {
    "EN": "† Not found in the retrieved sources (general medical knowledge).",
    "HI": "† प्राप्त स्रोतों में नहीं मिला (सामान्य चिकित्सा ज्ञान)।",
    "TE": "† సేకరించిన మూలాల్లో కనుగొనబడలేదు (సాధారణ వైద్య జ్ఞానం).",
    "ES": "† No se encontró en las fuentes consultadas (conocimiento médico general).",
}
