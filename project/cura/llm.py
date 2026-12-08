"""Thin async wrapper around the Groq chat API with a JSON helper."""
import json
import logging
import re
from typing import Any

from groq import AsyncGroq

logger = logging.getLogger("cura.llm")


def parse_json(text: str) -> Any:
    """Parse a JSON object from model output, tolerating code fences or stray text."""
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if m:
            return json.loads(m.group(0))
        raise


class LLM:
    def __init__(self, api_key: str, main_model: str, fast_model: str, max_retries: int = 5):
        # max_retries: the Groq SDK retries 429 / 5xx with backoff. Safety checks such as emergency triage
        # must not silently fail because a rate limit was hit for a moment.
        self.client = AsyncGroq(api_key=api_key, max_retries=max_retries)
        self.main_model = main_model
        self.fast_model = fast_model

    async def chat(self, messages: list[dict], *, purpose: str, fast: bool = False,
                   temperature: float = 0.2, max_tokens: int = 800, json_mode: bool = False) -> str:
        model = self.fast_model if fast else self.main_model
        if model.startswith("openai/gpt-oss"):
            # Reasoning models: hidden reasoning tokens count toward max_tokens, so keep
            # reasoning short and add headroom, or the visible answer can come back empty.
            max_tokens += 1024
        kwargs: dict = dict(model=model, messages=messages, temperature=temperature, max_tokens=max_tokens)
        if model.startswith("openai/gpt-oss"):
            kwargs["extra_body"] = {"reasoning_effort": "low"}
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        logger.info("LLM call purpose=%s model=%s", purpose, model)
        resp = await self.client.chat.completions.create(**kwargs)
        return (resp.choices[0].message.content or "").strip()

    async def chat_json(self, messages: list[dict], *, purpose: str, fast: bool = False,
                        max_tokens: int = 800, default: Any = None) -> Any:
        for attempt in range(2):
            try:
                text = await self.chat(messages, purpose=purpose, fast=fast, temperature=0.0,
                                       max_tokens=max_tokens, json_mode=True)
                return parse_json(text)
            except Exception as e:  # malformed JSON or API error: retry once, then fall back
                logger.warning("JSON call %s failed (attempt %d): %s", purpose, attempt + 1, e)
        return default
