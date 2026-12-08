"""All tunable settings, read from environment variables (.env)."""
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv(override=True)


def _env(name: str, default: str) -> str:
    return os.getenv(name, default)


@dataclass(frozen=True)
class Settings:
    groq_api_key: str = field(default_factory=lambda: _env("GROQ_API_KEY", ""))
    # Main model: answers, verification, translation, rationale
    main_model: str = field(default_factory=lambda: _env("GROQ_MODEL", "openai/gpt-oss-120b"))
    # Fast model: task parsing, emergency triage, self-consistency samples
    fast_model: str = field(default_factory=lambda: _env("GROQ_FAST_MODEL", "openai/gpt-oss-20b"))
    whisper_model: str = field(default_factory=lambda: _env("GROQ_WHISPER_MODEL", "whisper-large-v3"))

    chroma_dir: str = field(default_factory=lambda: _env("CHROMA_DIR", "./data/chroma"))
    collection: str = field(default_factory=lambda: _env("CHROMA_COLLECTION", "cura_medical"))
    embed_model: str = field(default_factory=lambda: _env("EMBED_MODEL", "sentence-transformers/all-MiniLM-L6-v2"))

    top_k: int = field(default_factory=lambda: int(_env("RETRIEVAL_TOP_K", "5")))
    min_similarity: float = field(default_factory=lambda: float(_env("RETRIEVAL_MIN_SIM", "0.35")))
    # keep only passages within this similarity distance of the best match
    relative_margin: float = field(default_factory=lambda: float(_env("RETRIEVAL_REL_MARGIN", "0.12")))
    max_per_title: int = field(default_factory=lambda: int(_env("RETRIEVAL_MAX_PER_TITLE", "2")))
    llm_max_retries: int = field(default_factory=lambda: int(_env("LLM_MAX_RETRIES", "5")))
    consistency_samples: int = field(default_factory=lambda: int(_env("CONSISTENCY_SAMPLES", "2")))

    # Confidence bands (shared with the frontend badge)
    high_threshold: float = 0.85
    moderate_threshold: float = 0.65
    calibration_file: str = field(default_factory=lambda: _env("CALIBRATION_FILE", "./data/calibration.json"))
