"""Central config — loads Alphecca-Bot/.env (key: GOOGLE_AI_STUDIO_KEY)."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

API_KEY = os.environ.get("GOOGLE_AI_STUDIO_KEY", "")
MODEL_ID = os.environ.get("ALPHECCA_MODEL", "gemini-4-live")
DELEGATE_MODEL = os.environ.get("ALPHECCA_DELEGATE_MODEL", "gemini-3.8-flash")

IN_RATE = 16_000   # Gemini Live native input rate (mono int16)
OUT_RATE = 24_000  # Gemini Live output rate (mono int16)

FRAME_MS = 20
FRAME_SAMPLES = IN_RATE * FRAME_MS // 1000  # 320 samples
FRAME_BYTES = FRAME_SAMPLES * 2             # int16 mono

# delegate helper — DeepSeek v4.1 flash (MaaS) on Vertex, OpenAI-compatible surface
HELPER_MODEL = os.environ.get("ALPHECCA_HELPER_MODEL",
                              "deepseek-ai/deepseek-v4.1-flash-1017-maas")
VERTEX_CHAT_COMPLETIONS_URL = os.environ.get(
    "ALPHECCA_VERTEX_URL",
    "https://aiplatform.googleapis.com/v1/projects/alphecca-studios-514909"
    "/locations/global/endpoints/openapi/chat/completions")
VERTEX_CREDENTIALS_PATH = os.environ.get("ALPHECCA_VERTEX_CREDS", "")
SEARXNG_URL = os.environ.get("ALPHECCA_SEARXNG_URL", "http://127.0.0.1:34567")
# SearXNG engines for the helper's web_search. All engines ≈1.2-3 s because
# every request waits on the slowest one; Yandex alone is ~0.6 s with clean
# results (Bing alone is 0.3 s but matches stopwords). Comma-separate to add.
SEARCH_ENGINES = os.environ.get("ALPHECCA_SEARCH_ENGINES", "yandex").strip()
SEARCH_LANG = os.environ.get("ALPHECCA_SEARCH_LANG", "en").strip()
HELPER_MAX_TOKENS = int(os.environ.get("ALPHECCA_HELPER_MAX_TOKENS", "400"))

# AEC: "speex" (default, pyaec) | "webrtc" (needs webrtc-audio-processing) |
#      "gate" (fallback) | "off"
AEC_MODE = os.environ.get("ALPHECCA_AEC", "speex")
REF_DELAY_MS = int(os.environ.get("ALPHECCA_REF_DELAY", "150"))
# While the bot speaks, its own voice reaches the mic; the canceller leaves a
# little residual, and Gemini's VAD treats that as the user barging in and cuts
# the reply mid-word. Half-duplex keeps the mic out of Gemini while the bot
# talks — unless the mic is clearly a person talking over it (RMS above
# BARGE_RMS), which preserves barge-in for deliberate interruptions.
HALF_DUPLEX = os.environ.get("ALPHECCA_HALF_DUPLEX", "1").strip().lower() \
    not in ("0", "false", "off", "no")
BARGE_RMS = int(os.environ.get("ALPHECCA_BARGE_RMS", "1500"))

# Gemini Live's server-side turn detection. The Live API defaults to
# END_SENSITIVITY_HIGH with a short silence window, which closes the user's
# turn at the first short pause — the model then answers into the pause.
# These keep natural speech pauses inside one turn; raise the silence window
# for slower speakers, lower the sensitivities for a noisy room.
VAD_SILENCE_MS = int(os.environ.get("ALPHECCA_VAD_SILENCE_MS", "700"))
VAD_PREFIX_MS = int(os.environ.get("ALPHECCA_VAD_PREFIX_MS", "300"))
VAD_START = os.environ.get("ALPHECCA_VAD_START", "low").strip().lower()   # low | high
VAD_END = os.environ.get("ALPHECCA_VAD_END", "low").strip().lower()       # low | high

# Gemini 4 Live thinking level: minimal | low | medium | high | none (omit).
# MINIMAL is the Live API's fastest default; LOW and up buy reasoning before
# the reply, at the cost of latency before the first audio. Tested on the
# native-audio model: LOW makes it speak a filler ("let me think...") and can
# loop on it, so minimal is the default here.
THINKING_LEVEL = os.environ.get("ALPHECCA_THINKING_LEVEL", "minimal").strip().lower()

MIC_DEVICE = os.environ.get("ALPHECCA_MIC") or None  # device name/index
SPK_DEVICE = os.environ.get("ALPHECCA_SPK") or None

# Real-bot transport: "virtual" (laptop speakers) | "serial" (Glyph C3 speaker)
BOT_MODE = os.environ.get("ALPHECCA_BOT", "virtual")
SERIAL_PORT = os.environ.get("ALPHECCA_SERIAL_PORT") or None
BOT_VOLUME = float(os.environ.get("ALPHECCA_BOT_VOLUME", "0.9"))
