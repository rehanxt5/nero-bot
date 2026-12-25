"""Gemini Live tools: set_emotion (eyes) + search_web (fast live lookup)
+ delegate_task (stateless helper).

set_emotion routes to the EMOTION transport frame (USB / virtual bot).
search_web runs one web search with the live model's own query, attaches the
results to a single helper call, and returns a short answer — no tool loop.
delegate_task runs a self-contained task prompt through a stateless text
model on the laptop — optionally with live web grounding — and returns the
result to the conversation.
"""
import asyncio

from google.genai import types

from .executor import run_task
from .vertex_helper import search as run_search

EMOTIONS = ["neutral", "happy", "sad", "surprised", "curious", "sleepy"]

EMOTION_TOOL = types.Tool(
    function_declarations=[
        types.FunctionDeclaration(
            name="set_emotion",
            description=(
                "Show an emotion on the robot's eyes. Call at the start of each reply "
                "when the feeling is not neutral; again mid-reply only if the "
                "feeling genuinely changes."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "emotion": types.Schema(
                        type=types.Type.STRING,
                        enum=EMOTIONS,
                        description="The expression to show.",
                    ),
                },
                required=["emotion"],
            ),
        )
    ]
)

SEARCH_TOOL = types.Tool(
    function_declarations=[
        types.FunctionDeclaration(
            name="search_web",
            description=(
                "Search the live web and get a short answer. Use it for ANY web search "
                "or question that needs current, up-to-date or date-dependent facts: "
                "news, prices, weather, sports results, release versions, or anything "
                "happening now or after your training. Pass the complete question — "
                "with names, places and dates — so the answer stands alone."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "query": types.Schema(
                        type=types.Type.STRING,
                        description=(
                            "The complete question to search for and answer, e.g. "
                            "'What is the latest macOS version as of December 2026?'"
                        ),
                    ),
                },
                required=["query"],
            ),
        )
    ]
)

DELEGATE_TOOL = types.Tool(
    function_declarations=[
        types.FunctionDeclaration(
            name="delegate_task",
            description=(
                "Delegate a task to your stateless helper agent running on the laptop. "
                "The helper can reason, calculate, and — when use_web is true — search "
                "and read the live web. It shares nothing with this conversation and "
                "has no memory, so `task` must be complete, self-contained instructions. "
                "For a quick live web lookup, use search_web instead."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "task": types.Schema(
                        type=types.Type.STRING,
                        description=(
                            "Complete instructions for the helper: the goal, every fact/"
                            "name/number it needs repeated inside, and the exact format "
                            "of the answer you want back."
                        ),
                    ),
                    "use_web": types.Schema(
                        type=types.Type.BOOLEAN,
                        description="Allow the helper to search and read the live web.",
                    ),
                },
                required=["task"],
            ),
        )
    ]
)

TOOLS = [EMOTION_TOOL, SEARCH_TOOL, DELEGATE_TOOL]

# model emotion -> firmware eye state (see firmware/eyes.h EyeState)
EMOTION_TO_EYE = {
    "neutral": "idle",
    "happy": "happy",
    "sad": "sad",
    "surprised": "surprised",   # tall startled O eyes
    "curious": "curious",       # wide-eyed rocking head tilt
    "sleepy": "sleepy",         # dozing slits with a little Z
}


def extract_tool_calls(msg):
    tc = getattr(msg, "tool_call", None) or getattr(msg, "toolCall", None)
    if tc is None:
        return []
    return list(getattr(tc, "function_calls", None) or [])


async def handle_tool_calls(session, msg, on_emotion=None, on_task=None,
                            verbose=True):
    """Route function calls from a receive() message and answer the model.

    Tools run to completion before the response is sent, so the live model
    answers once, from the real result. (Non-blocking tools let it answer from
    its own knowledge first and contradict itself when the result arrived.)

    on_emotion(emotion, eye_state)  — hook where the bridge sends the EMOTION frame.
    on_task(task, use_web)          — hook where the bridge flips eyes to 'working'.
    Returns the list of (name, args) handled.
    """
    calls = extract_tool_calls(msg)
    if not calls:
        return []
    responses = []
    routed = []
    for fc in calls:
        name = getattr(fc, "name", "") or ""
        args = dict(getattr(fc, "args", None) or {})
        call_id = getattr(fc, "id", None)
        if name == "set_emotion":
            emotion = str(args.get("emotion", "neutral")).lower()
            if emotion not in EMOTIONS:
                emotion = "neutral"
            eye_state = EMOTION_TO_EYE[emotion]
            if verbose:
                print(f"[tools] set_emotion({emotion}) -> eye state '{eye_state}'")
            if on_emotion:
                on_emotion(emotion, eye_state)
            result = {"ok": True, "emotion": emotion}
        elif name == "search_web":
            query = str(args.get("query", "")).strip()
            if verbose:
                print(f"[tools] search_web: {query[:110]}")
            if not query:
                result = {"ok": False, "error": "query was empty"}
            else:
                try:
                    answer = await asyncio.wait_for(run_search(query), timeout=12)
                    if verbose:
                        shown = answer if len(answer) <= 110 else answer[:107] + "..."
                        print(f"[tools] search_web answered: {shown}")
                    result = {"ok": True, "result": answer}
                except asyncio.TimeoutError:
                    result = {"ok": False,
                              "error": "web search timed out — answer from your own knowledge instead"}
                except Exception as exc:
                    if verbose:
                        print(f"[tools] search_web failed: {exc!r}")
                    result = {"ok": False, "error": f"web search failed: {exc}"}
        elif name == "delegate_task":
            task = str(args.get("task", "")).strip()
            use_web = bool(args.get("use_web", False))
            if verbose:
                shown = task if len(task) <= 110 else task[:107] + "..."
                print(f"[tools] delegate_task(web={use_web}): {shown}")
            if on_task:
                on_task(task, use_web)
            if not task:
                result = {"ok": False, "error": "task text was empty"}
            else:
                try:
                    result_text = await asyncio.wait_for(run_task(task, use_web), timeout=15)
                    if verbose:
                        r = result_text if len(result_text) <= 110 else result_text[:107] + "..."
                        print(f"[tools] helper replied: {r}")
                    result = {"ok": True, "result": result_text}
                except asyncio.TimeoutError:
                    result = {"ok": False,
                              "error": "helper is busy right now — answer from your own knowledge instead"}
                except Exception as exc:
                    if verbose:
                        print(f"[tools] helper failed: {exc!r}")
                    result = {"ok": False, "error": f"task failed: {exc}"}
        else:
            if verbose:
                print(f"[tools] no handler for '{name}' — declining")
            result = {"ok": False, "error": "tool not available yet"}
        fr_kwargs = {"name": name, "response": result}
        if call_id is not None:
            fr_kwargs["id"] = call_id
        responses.append(types.FunctionResponse(**fr_kwargs))
        routed.append((name, args))
    await session.send_tool_response(function_responses=responses)
    return routed
