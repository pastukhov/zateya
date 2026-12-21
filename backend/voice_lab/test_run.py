import asyncio
import os
from pathlib import Path

import pytest

from .run import exercise, attempt


def test_error_report_is_sanitized():
    async def broken():
        raise ValueError("private content")
    result = asyncio.run(attempt(broken))
    assert result["error"] == "ValueError"
    assert "private" not in str(result)


@pytest.mark.skipif(not os.getenv("VOICE_LAB_MODELS"), reason="requires local speech models")
def test_spoken_round_trip(tmp_path):
    result, pcm = asyncio.run(exercise(tmp_path, Path(os.environ["VOICE_LAB_MODELS"])))
    assert result["citation_verified"] and result["retry_same_turn"]
    assert len(pcm) > 16000
