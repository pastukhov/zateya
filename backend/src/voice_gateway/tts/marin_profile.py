"""One speech profile for conversation, narration and cached device cues."""
from .config import TTSConfig

MODEL = "gpt-realtime-2.1"
VOICE = "shimmer"
STYLE = (
    "Родной язык — русский. Говори низким женским голосом, как москвичка, спокойно, "
    "слитно, с естественной русской мелодикой и мягкими согласными, без английского акцента."
)
SOCKET = "/data/review/speech.sock"
ENDPOINT = "http://speech.local/audio/speech"


def profile(response_format: str) -> TTSConfig:
    return TTSConfig(base_url=ENDPOINT, model=MODEL, voice=VOICE,
                     instructions=STYLE, response_format=response_format)
