"""Run offline, report only synthetic evidence and aggregate timings."""
import argparse
import asyncio
import json
import tempfile
import time
from pathlib import Path

from .memory import run_audit
from .recorder import RecorderLab
from .speech import LabAgent, Speech, convert, elapsed, wav_pcm


async def attempt(operation):
    started = time.monotonic()
    try:
        data = await operation()
    except Exception as exc:
        data = {"error": type(exc).__name__}
    return {**data, "ms": elapsed(started)}


async def exercise(root: Path, models: Path):
    voice = Speech(models)
    agent = LabAgent()
    turns = []
    async with RecorderLab(root, stt=voice, agent=agent, tts=voice) as lab:
        for index, phrase in enumerate(("Запиши. Встреча в пятницу.", "Когда встреча?")):
            started = time.monotonic()
            pcm = wav_pcm(voice.wav(phrase, 16000), 16000)
            synthesis_ms = elapsed(started)
            result = await lab.record(pcm)
            reply = wav_pcm(result.audio, 24000)
            if not result.receipt.get("processed"):
                raise RuntimeError("no processing receipt")
            turns.append(dict(input=phrase, synthesis_ms=synthesis_ms,
                              input_seconds=len(pcm)/32000, output_seconds=len(reply)/48000,
                              **result.timings))
            if index == 0:
                duplicate = await lab.record(pcm, request_id=result.request_id)
                if duplicate.turn_id != result.turn_id or not result.receipt.get("note_saved"):
                    raise RuntimeError("capture or replay failed")
                snapshot = {p: p.read_bytes() for p in lab.knowledge.vault.rglob("*.md")}
            else:
                citation = result.answer["citations"][0]
                source = lab.knowledge.vault / citation["path"]
                if (source not in snapshot or citation["quote"] not in snapshot[source].decode()
                        or "пятниц" not in citation["quote"].lower()
                        or snapshot != {p: p.read_bytes() for p in lab.knowledge.vault.rglob("*.md")}):
                    raise RuntimeError("ungrounded answer or query changed vault")
    return dict(turns=turns, speech=voice.events, policy=agent.events,
                citation_verified=True, retry_same_turn=True,
                citation=citation["quote"], markdown_files=len(snapshot)), wav_pcm(convert(pcm, 16000, 24000), 24000)


async def run(models):
    from .realtime import run_realtime

    with tempfile.TemporaryDirectory(prefix="voice-lab-") as directory:
        root = Path(directory)
        async def memory():
            return run_audit(root / "audit")

        report = {"mode": "local", "spent_micro_usd": 0, "memory": await attempt(memory)}
        audio = None

        async def spoken():
            nonlocal audio
            result, audio = await exercise(root / "recorder", models)
            return result

        report["recorder"] = await attempt(spoken)
        if audio:
            report["realtime"] = await attempt(lambda: run_realtime(audio, retrieval=True))
        else:
            report["realtime"] = {"error": "NoSyntheticAudio"}
        report["failed_stages"] = [k for k, v in report.items() if isinstance(v, dict) and "error" in v]
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", required=True, type=Path)
    report = asyncio.run(run(parser.parse_args().models))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(int(bool(report["failed_stages"])))
