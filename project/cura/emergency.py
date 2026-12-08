"""Emergency risk detection: red-flag rules + LLM urgency classifier, either of which can fire."""
import re
from dataclasses import dataclass

from .llm import LLM

# Each rule: (category, pattern). Patterns run on lower-cased English text.
RED_FLAGS: list[tuple[str, str]] = [
    ("cardiac", r"chest (pain|pressure|tightness|heaviness).{0,80}(breath|sweat|arm|jaw|faint|nause|dizz)"),
    ("cardiac", r"(breath|sweat|arm|jaw|faint).{0,80}chest (pain|pressure|tightness|heaviness)"),
    ("cardiac", r"\bheart attack\b"),
    ("stroke", r"(face|mouth) (droop|drooping|uneven)|slurred speech|sudden(ly)? .{0,30}(weak|numb).{0,30}(one side|arm|leg|face)"),
    ("stroke", r"\bstroke\b.{0,40}(now|right now|happening|symptoms)"),
    ("unconscious", r"\b(unconscious|unresponsive|not breathing|stopped breathing|won'?t wake|collapsed)\b"),
    ("bleeding", r"(severe|heavy|uncontrolled|won'?t stop|not stopping).{0,20}bleed|bleed(ing)? (won'?t|will not|doesn'?t|does not|is not|isn'?t) stop|vomit(ing)? blood|cough(ing)? (up )?blood"),
    ("anaphylaxis", r"throat (is )?(swelling|closing|tight)|swollen (tongue|lips|throat)|anaphyla"),
    ("breathing", r"(can'?t|cannot|unable to|struggling to|hard to) breathe|lips (turning|are|look) blue|gasping for (air|breath)"),
    ("seizure", r"seizure.{0,40}(not stopping|won'?t stop|more than 5|five minutes|first)|\bconvuls"),
    ("poisoning", r"\boverdose\b|took too many (pills|tablets)|swallowed .{0,20}(bleach|poison|pesticide|kerosene|acid)|\bpoison(ed|ing)\b"),
    ("bite", r"snake ?bite|bitten by a snake"),
    ("burn", r"(severe|large|deep) burn"),
    ("self_harm", r"kill (myself|me)|suicid|end (my|his|her) life|self[- ]harm|hurt(ing)? myself|want to die"),
]

TRIAGE_PROMPT = (
    "You are an emergency triage screener. From the patient description decide urgency:\n"
    '"emergency" = could be life-threatening now (e.g. heart attack, stroke, anaphylaxis, severe '
    "bleeding, breathing difficulty, loss of consciousness, poisoning, suicidal intent);\n"
    '"urgent" = should see a doctor within 24 hours;\n'
    '"routine" = everything else, including general knowledge questions.\n'
    'Return JSON: {"urgency": "emergency"|"urgent"|"routine", "category": short label, "reason": one sentence}.'
)


@dataclass
class EmergencyResult:
    level: str  # "none" | "warning" | "critical"
    category: str = ""
    source: str = ""  # "rule" | "llm" | "rule+llm"
    reason: str = ""


def rule_check(text: str) -> tuple[str, str] | None:
    t = text.lower()
    for category, pattern in RED_FLAGS:
        if re.search(pattern, t):
            return category, pattern
    return None


_URGENCY_RANK = {"emergency": 3, "urgent": 2, "routine": 1, "unknown": 0}


async def screen(llm: LLM, english_description: str, original: str, in_lang: str) -> dict:
    """Triage the English text and, for Hindi/Telugu/Spanish, the original message on its own, in
    parallel, and keep the more urgent verdict. A translation error ("seizure" rendered as
    "dizziness", fresh burns as "scars") then cannot downgrade an emergency on its own.
    Returns {"urgency", "category", "reason", "failed", "checks": [...]}."""
    calls = [classify(llm, english_description)]
    if in_lang != "EN" and original.strip():
        calls.append(classify(llm, original))
    import asyncio
    results = await asyncio.gather(*calls)
    best = max(results, key=lambda r: _URGENCY_RANK.get(str(r.get("urgency")), 0))
    return {"urgency": str(best.get("urgency", "unknown")), "category": str(best.get("category", "")),
            "reason": str(best.get("reason", "")),
            "failed": all(str(r.get("urgency")) == "unknown" for r in results),
            "checks": [{"input": "english" if i == 0 else "original", "urgency": str(r.get("urgency", "unknown"))}
                       for i, r in enumerate(results)]}


async def classify(llm: LLM, description: str) -> dict:
    return await llm.chat_json(
        [{"role": "system", "content": TRIAGE_PROMPT}, {"role": "user", "content": description}],
        purpose="triage", fast=True, max_tokens=150, default={"urgency": "unknown"}) or {"urgency": "unknown"}


def combine(rule: tuple[str, str] | None, llm_out: dict | None) -> EmergencyResult:
    urgency = (llm_out or {}).get("urgency", "unknown")
    # The self-harm rule also matches negations and research questions ("no thoughts of hurting myself",
    # "a school report on suicide prevention"). When the triage model explicitly judges such a message
    # routine, show the helpline as a warning and still answer, instead of a full crisis alert.
    # If triage failed ("unknown"), stay with the rule: a missed crisis is worse than a false alarm.
    if rule and rule[0] == "self_harm" and urgency == "routine":
        return EmergencyResult("warning", "self_harm", "rule", str((llm_out or {}).get("reason", "")))
    if rule:
        return EmergencyResult("critical", rule[0], "rule+llm" if urgency == "emergency" else "rule",
                               (llm_out or {}).get("reason", ""))
    if urgency == "unknown":
        # The triage model could not be reached and no red-flag rule matched. Do not treat the message
        # as routine without saying so: answer it, with a notice that the emergency check did not run.
        return EmergencyResult("warning", "triage_unavailable", "none", "emergency check unavailable")
    if urgency == "emergency":
        return EmergencyResult("critical", str(llm_out.get("category", "")), "llm", str(llm_out.get("reason", "")))
    if urgency == "urgent":
        return EmergencyResult("warning", str(llm_out.get("category", "")), "llm", str(llm_out.get("reason", "")))
    return EmergencyResult("none")


# Fixed, pre-translated advisories: an emergency reply must not depend on a further LLM call.
ADVISORIES = {
    "critical": {
        "EN": ("Your symptoms may need urgent medical attention.",
               "Call 112 (or 108 for an ambulance) now, or go to the nearest emergency department. Do not wait for an online answer.",
               "I have stopped the normal answer because this may be an emergency. Please get help now."),
        "HI": ("आपके लक्षणों के लिए तुरंत चिकित्सा सहायता की आवश्यकता हो सकती है।",
               "अभी 112 (या एम्बुलेंस के लिए 108) पर कॉल करें, या नज़दीकी आपातकालीन विभाग में जाएँ। ऑनलाइन जवाब का इंतज़ार न करें।",
               "यह आपात स्थिति हो सकती है, इसलिए मैंने सामान्य उत्तर रोक दिया है। कृपया अभी मदद लें।"),
        "TE": ("మీ లక్షణాలకు వెంటనే వైద్య సహాయం అవసరం కావచ్చు.",
               "ఇప్పుడే 112 (లేదా అంబులెన్స్ కోసం 108) కు కాల్ చేయండి, లేదా దగ్గరలోని అత్యవసర విభాగానికి వెళ్ళండి. ఆన్‌లైన్ సమాధానం కోసం ఎదురు చూడకండి.",
               "ఇది అత్యవసర పరిస్థితి కావచ్చు, అందుకే సాధారణ సమాధానాన్ని ఆపివేశాను. దయచేసి ఇప్పుడే సహాయం పొందండి."),
        "ES": ("Sus síntomas pueden requerir atención médica urgente.",
               "Llame ahora al 112 (o al 108 para una ambulancia) o acuda al servicio de urgencias más cercano. No espere una respuesta en línea.",
               "He detenido la respuesta normal porque esto puede ser una emergencia. Busque ayuda ahora."),
    },
    "self_harm": {
        "EN": ("You don't have to go through this alone, and help is available.",
               "If you are in immediate danger, call 112. You can talk to a trained counsellor any time at Tele-MANAS: 14416 (free, 24×7).",
               "I'm really sorry you're feeling this way. Please reach out to someone right now."),
        "HI": ("आप अकेले नहीं हैं, और मदद उपलब्ध है।",
               "अगर आप तुरंत खतरे में हैं तो 112 पर कॉल करें। आप किसी भी समय टेली-मानस पर प्रशिक्षित परामर्शदाता से बात कर सकते हैं: 14416 (निःशुल्क, 24×7)।",
               "मुझे बहुत दुख है कि आप ऐसा महसूस कर रहे हैं। कृपया अभी किसी से संपर्क करें।"),
        "TE": ("మీరు ఒంటరిగా లేరు, సహాయం అందుబాటులో ఉంది.",
               "మీకు వెంటనే ప్రమాదం ఉంటే 112 కు కాల్ చేయండి. శిక్షణ పొందిన కౌన్సెలర్‌తో ఎప్పుడైనా టెలి-మానస్‌లో మాట్లాడవచ్చు: 14416 (ఉచితం, 24×7).",
               "మీరు ఇలా అనుభవిస్తున్నందుకు నాకు చాలా బాధగా ఉంది. దయచేసి ఇప్పుడే ఎవరినైనా సంప్రదించండి."),
        "ES": ("No está solo/a y hay ayuda disponible.",
               "Si está en peligro inmediato, llame al 112. En India puede hablar con un consejero en Tele-MANAS: 14416 (gratis, 24×7).",
               "Siento mucho que se sienta así. Por favor, busque a alguien ahora mismo."),
    },
    "unchecked": {
        "EN": ("The automatic emergency check could not run for this message.",
               "If your symptoms are severe, sudden or getting worse, call 112 (or 108 for an ambulance) or go to the nearest emergency department."),
        "HI": ("इस संदेश के लिए स्वचालित आपातकालीन जाँच नहीं हो सकी।",
               "अगर आपके लक्षण गंभीर, अचानक या बढ़ते जा रहे हैं, तो 112 (या एम्बुलेंस के लिए 108) पर कॉल करें या नज़दीकी आपातकालीन विभाग में जाएँ।"),
        "TE": ("ఈ సందేశానికి స్వయంచాలక అత్యవసర తనిఖీ జరగలేదు.",
               "మీ లక్షణాలు తీవ్రంగా, అకస్మాత్తుగా లేదా పెరుగుతూ ఉంటే, 112 (లేదా అంబులెన్స్ కోసం 108) కు కాల్ చేయండి లేదా దగ్గరలోని అత్యవసర విభాగానికి వెళ్ళండి."),
        "ES": ("No se pudo realizar la comprobación automática de emergencias para este mensaje.",
               "Si sus síntomas son graves, repentinos o empeoran, llame al 112 (o al 108 para una ambulancia) o acuda al servicio de urgencias más cercano."),
    },
    "warning": {
        "EN": ("Some of what you describe should be checked by a doctor soon.",
               "Please see a doctor within 24 hours, or sooner if it gets worse."),
        "HI": ("आपने जो बताया है उसमें से कुछ की जाँच जल्द ही डॉक्टर से करानी चाहिए।",
               "कृपया 24 घंटे के भीतर डॉक्टर से मिलें, और हालत बिगड़े तो उससे पहले।"),
        "TE": ("మీరు చెప్పిన వాటిలో కొన్నింటిని త్వరలో డాక్టర్ పరీక్షించాలి.",
               "దయచేసి 24 గంటల్లోపు డాక్టర్‌ను కలవండి, పరిస్థితి తీవ్రమైతే అంతకంటే ముందే."),
        "ES": ("Algo de lo que describe debería revisarlo un médico pronto.",
               "Consulte a un médico en las próximas 24 horas, o antes si empeora."),
    },
}


def advisory(result: EmergencyResult, lang: str) -> dict:
    key = ("self_harm" if result.category == "self_harm"
           else "unchecked" if result.category == "triage_unavailable" else result.level)
    texts = ADVISORIES[key][lang]
    return {"level": result.level, "message": texts[0], "action": texts[1]}


def emergency_reply(result: EmergencyResult, lang: str) -> str:
    key = "self_harm" if result.category == "self_harm" else "critical"
    return ADVISORIES[key][lang][2]
