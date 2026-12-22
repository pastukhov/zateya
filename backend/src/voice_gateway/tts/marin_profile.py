"""One speech profile for conversation, narration and cached device cues."""
from .config import TTSConfig

MODEL = "gpt-realtime-2.1"
VOICE = "marin"
STYLE = (
    "Говори низким женским голосом в спокойном грудном регистре, "
    "с естественной русской интонацией и правильными ударениями. "
    "Произноси русские слова и названия по-русски, без английского акцента. "
    "Сохраняй один и тот же тембр на протяжении всей речи."
)
SOCKET = "/data/review/speech.sock"
ENDPOINT = "http://speech.local/audio/speech"


def profile(response_format: str) -> TTSConfig:
    return TTSConfig(base_url=ENDPOINT, model=MODEL, voice=VOICE,
                     instructions=STYLE, response_format=response_format)
