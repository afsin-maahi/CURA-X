"""Voice layer, speech-to-text side (Whisper via Groq). Text-to-speech runs in the browser."""
from .llm import LLM

WHISPER_LANG = {"EN": "en", "HI": "hi", "TE": "te", "ES": "es"}


async def transcribe(llm: LLM, audio: bytes, filename: str, language: str, model: str) -> str:
    resp = await llm.client.audio.transcriptions.create(
        file=(filename, audio), model=model, language=WHISPER_LANG.get(language, "en"), temperature=0.0)
    return (resp.text or "").strip()
