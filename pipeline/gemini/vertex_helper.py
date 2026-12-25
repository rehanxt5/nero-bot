"""Stateless helper behind delegate_task: DeepSeek v4.1 flash (MaaS) on Vertex.

OpenAI-compatible chat/completions on the project's Vertex endpoint,
authenticated with the shared service-account token (cached, auto-refreshed).
web_search = the user's local SearXNG instance (metasearch, ~1s, no API cost).
No session, no memory: the task text is the helper's entire world. Kept at
low settings (temp 0.2, small max_tokens, reasoning effort none) for speed.
"""
import json
import threading
import urllib.parse
import urllib.request

from ..config import (HELPER_MAX_TOKENS, HELPER_MODEL, SEARCH_ENGINES,
                      SEARCH_LANG, SEARXNG_URL, VERTEX_CHAT_COMPLETIONS_URL,
                      VERTEX_CREDENTIALS_PATH)

_lock = threading.Lock()
_creds = None


def _token() -> str:
    """Service-account OAuth token, minted only when expired."""
    global _creds
    with _lock:
        if _creds is None:
            from google.oauth2 import service_account
            _creds = service_account.Credentials.from_service_account_file(
                VERTEX_CREDENTIALS_PATH,
                scopes=["https://www.googleapis.com/auth/cloud-platform"])
        if not _creds.valid:
            from google.auth.transport.requests import Request
            _creds.refresh(Request())
        return _creds.token


def _post(url: str, payload: dict, auth: str | None, timeout: int) -> dict:
    headers = {"Content-Type": "application/json"}
    if auth:
        headers["Authorization"] = f"Bearer {auth}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


WEB_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Search the live web. Use for current or time-sensitive information. "
            "Formulate the query as a clear, specific search query."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "Specific web search query."},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}


def _search(query: str, engines: str) -> list:
    params = {"q": query, "format": "json", "language": SEARCH_LANG}
    if engines:
        params["engines"] = engines
    req = urllib.request.Request(f"{SEARXNG_URL}/search?{urllib.parse.urlencode(params)}",
                                 headers={"User-Agent": "Alphecca-pipeline"})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.load(r)
    return data.get("results", []) or []


def _searxng_search(query: str) -> str:
    """Local SearXNG metasearch (JSON API).

    Restricted to the fast engine on purpose: with every engine enabled one
    slow/blocked engine sets the pace and each search costs seconds. Yandex
    alone answers in ~0.6 s with relevant results; if it comes back empty,
    Bing is a cheap fallback (it is fast but matches stopwords).
    """
    results = _search(query, SEARCH_ENGINES)
    if not results and SEARCH_ENGINES != "bing":
        results = _search(query, "bing")
    lines = []
    for item in results[:5]:
        title = (item.get("title") or "").strip()
        url = item.get("url") or ""
        desc = (item.get("content") or "").strip()[:400]
        lines.append(f"- {title} ({url})\n  {desc}" if desc else f"- {title} ({url})")
    return ("\n".join(lines) or "No results found.")[:4000]


def _chat(messages: list, use_web: bool) -> dict:
    payload = {
        "model": HELPER_MODEL,
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": HELPER_MAX_TOKENS,
        "reasoning_effort": "none",  # no thinking tokens — fastest
    }
    if use_web:
        payload["tools"] = [WEB_SEARCH_TOOL]
        payload["tool_choice"] = "auto"
    try:
        return _post(VERTEX_CHAT_COMPLETIONS_URL, payload, auth=_token(), timeout=45)
    except Exception as exc:  # endpoint may reject reasoning_effort → retry bare
        if "reasoning_effort" not in payload:
            raise
        print(f"[vertex-helper] retrying without reasoning_effort ({exc!r})")
        payload.pop("reasoning_effort")
        return _post(VERTEX_CHAT_COMPLETIONS_URL, payload, auth=_token(), timeout=45)


def run_sync(task: str, use_web: bool) -> str:
    system = ("You are a stateless research helper. Answer the task directly, "
              "using web_search when needed for current information. Search at "
              "most twice, then answer. Be concise and factual; return only the "
              "answer in the requested format.")
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": task}]
    max_rounds = 5
    for round_no in range(max_rounds):
        final_round = round_no == max_rounds - 1
        resp = _chat(messages, use_web and not final_round)  # last round: no tools, must answer
        msg = resp["choices"][0]["message"]
        tool_calls = msg.get("tool_calls")
        if not tool_calls or final_round:
            return (msg.get("content") or "").strip() or "No answer."
        messages.append({"role": "assistant",
                         "content": msg.get("content") or "",
                         "tool_calls": tool_calls})
        for tc in tool_calls:
            fn = tc.get("function", {})
            raw = fn.get("arguments", "{}")
            try:
                q = json.loads(raw).get("query", "") if isinstance(raw, str) \
                    else (raw or {}).get("query", "")
            except Exception:
                q = str(raw)
            try:
                out = _searxng_search(str(q))
            except Exception as exc:
                out = f"web_search failed: {exc!r}"
            messages.append({"role": "tool", "tool_call_id": tc.get("id"),
                             "content": out[:4000]})
    return "Helper could not finish within its search budget."


async def run_task(task: str, use_web: bool = False) -> str:
    import asyncio
    return await asyncio.to_thread(run_sync, task, use_web)


def search_sync(query: str) -> str:
    """One search, then one model call with the results attached.

    No tool-calling round trip: the live model already wrote the query, so
    the helper only has to read the results and answer. This is the fast path
    behind the live model's search_web tool (~2-3 s instead of ~4.5 s).
    """
    results = _searxng_search(query)
    messages = [
        {"role": "system",
         "content": ("You are a stateless research helper. A web search for the "
                     "user's query has already been run and its results are below. "
                     "Answer the query directly and concisely in 2-3 sentences, "
                     "using the results when they cover it. If they do not cover "
                     "it, say the search was inconclusive and answer from your own "
                     "knowledge. No lists, no markdown, no URLs.")},
        {"role": "user", "content": f"Query: {query}\n\nWeb results:\n{results}"},
    ]
    resp = _chat(messages, use_web=False)
    return (resp["choices"][0]["message"].get("content") or "").strip() or "No answer."


async def search(query: str) -> str:
    import asyncio
    return await asyncio.to_thread(search_sync, query)
