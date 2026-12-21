import asyncio
import os
from pathlib import Path

import pytest

from .speech import convert, wav_pcm, LabAgent, Speech
from backend.src.voice_gateway.agents.base import AgentRequest


def test_convert_format_silence_rejected():
    raw = b"\x10\x20" * 8000
    data = convert(raw, 16000, 24000)
    assert len(wav_pcm(data, 24000)) == 24000
    with pytest.raises(ValueError):
        wav_pcm(data, 16000)
    with pytest.raises(ValueError):
        wav_pcm(convert(bytes(16000), 16000, 16000), 16000)


def test_answer_needs_actual_citation():
    request = AgentRequest('r', 'lab', 'Когда встреча?', {"retrieved_pages": []})
    with pytest.raises(ValueError):
        asyncio.run(LabAgent().complete(request))


@pytest.mark.skipif(not os.getenv("VOICE_LAB_MODELS"), reason="requires local speech models")
def test_real_speech(tmp_path):
    voice = Speech(Path(os.environ["VOICE_LAB_MODELS"]))
    path = tmp_path / "input.wav"
    path.write_bytes(voice.wav("Встреча в пятницу", 16000))
    assert "пятниц" in voice.transcribe(path).text
