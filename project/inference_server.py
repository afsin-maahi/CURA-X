# ============================================================
# CURA-X AI service — full pipeline.
# The previous single-call Groq server is preserved at
# legacy/inference_server.phase1.py (and the Apollo-2B code inside it).
# ============================================================
import base64
import logging

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from cura.config import Settings
from cura.llm import LLM
from cura.pipeline import ChatInput, CuraPipeline
from cura.retrieval import KnowledgeBase, SentenceTransformerEmbedder
from cura import voice

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger("cura.server")

settings = Settings()
if not settings.groq_api_key:
    raise RuntimeError("GROQ_API_KEY is not set. Add it to your .env file.")

llm = LLM(settings.groq_api_key, settings.main_model, settings.fast_model, settings.llm_max_retries)
kb = KnowledgeBase(settings.chroma_dir, settings.collection, SentenceTransformerEmbedder(settings.embed_model))
pipeline = CuraPipeline(settings, llm, kb)

app = FastAPI(title="CURA-X AI Service")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5000", "http://localhost:5173", "http://localhost:5174", "http://localhost:3000"],
    allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
)


@app.on_event("startup")
async def warm_up():
    # Load the embedding model now, so the first question isn't slowed by ~20 s of loading
    import asyncio
    await asyncio.to_thread(kb.embedder.encode, ["warm up"])
    logger.info("Embedding model loaded; knowledge base holds %d passages", kb.count())


class ChatRequest(BaseModel):
    message: str
    language: str = "EN"
    memory: bool = True
    history: list[dict] = []


class TranscribeRequest(BaseModel):
    audio_base64: str
    mime_type: str = "audio/webm"
    language: str = "EN"


@app.get("/")
@app.get("/health")
async def health():
    return {"status": "healthy", "model": settings.main_model, "fast_model": settings.fast_model,
            "knowledge_base_passages": kb.count(), "calibrated_confidence": pipeline.scorer.calibrated}


@app.post("/ai/chat")
async def chat(request: ChatRequest):
    if not request.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    try:
        return await pipeline.run(ChatInput(request.message, request.language, request.memory, request.history))
    except Exception as e:
        logger.exception("pipeline error")
        raise HTTPException(status_code=500, detail=f"Inference error: {e}")


@app.post("/ai/transcribe")
async def transcribe(request: TranscribeRequest):
    try:
        audio = base64.b64decode(request.audio_base64)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid audio data")
    if not audio or len(audio) > 20 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Audio missing or larger than 20 MB")
    ext = "mp4" if "mp4" in request.mime_type else "ogg" if "ogg" in request.mime_type else "webm"
    try:
        text = await voice.transcribe(llm, audio, f"speech.{ext}", request.language, settings.whisper_model)
    except Exception as e:
        logger.exception("transcription error")
        raise HTTPException(status_code=500, detail=f"Transcription error: {e}")
    return {"text": text}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
