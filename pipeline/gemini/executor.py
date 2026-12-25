"""Stateless task executor behind delegate_task.

Primary path: DeepSeek v4.1 flash on Vertex (OpenAI-compatible MaaS) with
Firecrawl web_search — see vertex_helper.py. If Vertex is unreachable or
errors, falls back to the Gemini text chain (Google Search grounding).
Either way: one prompt in, one result out — no session, no memory.
"""
import asyncio

from google import genai
from google.genai import types

from ..config import API_KEY, DELEGATE_MODEL
from . import vertex_helper

# Gemini chain kept as backup: tried in order when a model is overloaded;
# Lite variants have separate free-tier quota buckets
FALLBACK_MODELS = ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]

_client = None


def _get_client():
    global _client
    if _client is None:
        _client = genai.Client(api_key=API_KEY, http_options={"api_version": "v1beta"})
    return _client


def _google_chain(task: str, use_web: bool) -> str:
    client = _get_client()
    errors = []
    for model in [DELEGATE_MODEL] + FALLBACK_MODELS:
        config = types.GenerateContentConfig(
            tools=[types.Tool(google_search=types.GoogleSearch())] if use_web else None,
            max_output_tokens=512,
        )
        try:
            resp = client.models.generate_content(model=model, contents=task, config=config)
            text = (resp.text or "").strip()
            if not text:
                raise RuntimeError("empty result")
            return text
        except Exception as exc:
            errors.append(f"{model}: {exc!r}")
            continue
    raise RuntimeError("all helper models failed — " + "; ".join(errors))


async def run_task(task: str, use_web: bool = False) -> str:
    try:
        return await vertex_helper.run_task(task, use_web)
    except Exception as exc:
        print(f"[executor] vertex helper failed ({exc!r}); falling back to gemini chain")
    return await asyncio.to_thread(_google_chain, task, use_web)
