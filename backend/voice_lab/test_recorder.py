import asyncio
import io
import wave

import httpx
import pytest

from backend.src.voice_gateway.agents.base import AgentReply
from backend.src.voice_gateway.models import Transcript
from backend.src.voice_gateway.stt.fake import FakeSTT
from backend.src.voice_gateway.tts.fake import FakeTTS
from .recorder import RecorderLab


class Agent:
    def __init__(self):
        self.calls = 0

    async def complete(self, request):
        self.calls += 1
        return AgentReply("Сохранила.", {
            "create": True, "title": "Сад", "content": "Поливать вечером.",
            "knowledge": {"operation": "capture"},
        }, "lab", "fixture", "fake")

    async def record_turn(self, *args):
        return True

    async def cancel(self, request_id):
        pass


def test_record_receipt_audio_and_idempotent_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path / "must-not-use"))
    monkeypatch.setenv("VOICE_JOB_DATABASE", str(tmp_path / "must-not-create.sqlite"))
    prepared = tmp_path / "prepared.wav"
    with wave.open(str(prepared), "wb") as target:
        target.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        target.writeframes(b"\x00\x01" * 100)
    agent = Agent()
    pcm = b"\x01\x02" * 1600

    async def scenario():
        async with RecorderLab(tmp_path / "lab",
                               stt=FakeSTT(Transcript(text="Запиши: поливать вечером.", language="ru")),
                               agent=agent, tts=FakeTTS(prepared)) as lab:
            result = await lab.record(pcm)
            assert result.receipt["processed"] is True
            assert result.receipt["note_saved"] is True
            assert result.receipt["status"] == "ready"
            assert result.audio == prepared.read_bytes()
            assert result.timings["total_ms"] >= result.timings["upload_ms"] >= 0
            with wave.open(io.BytesIO(result.audio)) as audio:
                assert audio.getframerate() == 24000
            duplicate = await lab.record(pcm, request_id=result.request_id)
            assert duplicate.turn_id == result.turn_id
            assert duplicate.audio == result.audio
            assert agent.calls == 1
            with pytest.raises(httpx.HTTPStatusError) as error:
                await lab.record(b"\x00\x00", request_id=result.request_id)
            assert error.value.response.status_code == 409
            assert len(list((lab.knowledge.root / "ideas").glob("*.md"))) == 1
            assert (await lab.client.get("/api/voice/auth")).status_code == 401
    asyncio.run(scenario())
    assert not (tmp_path / "must-not-use").exists()
    assert not (tmp_path / "must-not-create.sqlite").exists()
