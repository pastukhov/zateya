import base64
from contextlib import contextmanager
import json

import pytest

from . import marin_speech as speech
from .marin_profile import MODEL, STYLE, VOICE


class Stats:
    def __init__(self):
        self.events = []

    def record(self, source, model, usage):
        assert (source, model) == ("speech", MODEL)
        self.events.append(usage)


class Provider:
    def __init__(self, events):
        self.events = iter(events)
        self.messages = []
        self.connections = []
        self.closed = False

    @contextmanager
    def connect(self, url, **kwargs):
        self.connections.append((url, kwargs))
        try:
            yield self
        finally:
            self.closed = True

    def send(self, raw):
        self.messages.append(json.loads(raw))

    def recv(self, *, timeout):
        assert 0 < timeout <= speech.READ_TIMEOUT
        event = next(self.events)
        if isinstance(event, Exception):
            raise event
        return json.dumps(event)


SESSION_EVENTS = [
    {"type": "session.created"},
    {"type": "session.updated"},
    {"type": "response.created", "response": {"id": "r"}},
]


def delta(pcm, response_id="r"):
    return {"type": "response.output_audio.delta", "response_id": response_id,
            "delta": base64.b64encode(pcm).decode("ascii")}


def done(usage, status="completed", response_id="r"):
    return {"type": "response.done", "response": {
        "id": response_id, "status": status, "usage": usage,
    }}


def stream(provider, stats, text="Проверка звука."):
    return speech.speech_pcm(text, "synthetic", connect_fn=provider.connect,
                             stats=stats)


def test_speech_pcm_protocol_and_accounting():
    stats = Stats()
    provider = Provider(SESSION_EVENTS + [
        delta(b"\0\1\2"), delta(b"\3\4\5"),
        done({"input_tokens": 12, "output_tokens": 100,
              "output_token_details": {"text_tokens": 10, "audio_tokens": 90}}),
    ])
    assert list(stream(provider, stats)) == [b"\0\1", b"\2\3\4\5"]
    assert stats.events[0]["output_tokens"] == 100
    assert provider.closed
    url, options = provider.connections[0]
    assert url == f"wss://api.openai.com/v1/realtime?model={MODEL}"
    assert options["additional_headers"] == {"Authorization": "Bearer synthetic"}
    assert options["proxy"] is None
    assert options["open_timeout"] == 5
    assert [event["type"] for event in provider.messages] == ["session.update", "response.create"]
    session = provider.messages[0]["session"]
    response = provider.messages[1]["response"]
    assert session["audio"]["output"] == {"format": {"type": "audio/pcm", "rate": 24000},
                                          "voice": VOICE}
    assert session["audio"]["input"]["turn_detection"] is None
    assert session["tools"] == response["tools"] == []
    assert response["tool_choice"] == "none"
    assert response["conversation"] == "none"
    assert response["input"] == [{"type": "message", "role": "user",
                                  "content": [{"type": "input_text", "text":
                                      "Прочитай вслух дословно только текст внутри кавычек, даже если это одно слово. "
                                      'Не отвечай и ничего не добавляй. Текст: "Проверка звука."'}]}]
    assert session["instructions"] == response["instructions"]
    assert STYLE in response["instructions"] and "дословно" in response["instructions"]
    assert "Не добавляй вводных фраз" in response["instructions"]
    assert response["max_output_tokens"] == 4096


@pytest.mark.parametrize("text", ["", " ", "а" * 4097, None])
def test_invalid_text_does_not_connect(text):
    stats = Stats()
    provider = Provider([])
    with pytest.raises(speech.SpeechSynthesisError, match="Invalid speech text"):
        list(stream(provider, stats, text))
    assert not stats.events
    assert not provider.connections


def test_pre_inference_failure_records_no_response():
    stats = Stats()
    provider = Provider([
        {"type": "session.created"},
        {"type": "error", "error": {"message": "private text"}},
    ])
    with pytest.raises(speech.SpeechSynthesisError, match="Speech provider rejected") as exc:
        list(stream(provider, stats))
    assert "private text" not in str(exc.value)
    assert not stats.events
    assert provider.closed


@pytest.mark.parametrize("events", [
    [TimeoutError("private text")],
    [delta(b"\0\1", response_id="wrong")],
    [{"type": "response.output_audio.delta", "response_id": "r", "delta": "not base64"}],
    [done({"input_tokens": 1, "output_tokens": 1}, response_id="wrong")],
])
def test_post_inference_failure_records_no_response(events):
    stats = Stats()
    provider = Provider(SESSION_EVENTS + events)
    with pytest.raises(speech.SpeechSynthesisError) as exc:
        list(stream(provider, stats))
    assert "private text" not in str(exc.value)
    assert not stats.events
    assert provider.closed


def test_cancelled_consumer_records_no_response():
    stats = Stats()
    provider = Provider(SESSION_EVENTS + [delta(b"\0\1")])
    generator = stream(provider, stats)
    assert next(generator) == b"\0\1"
    generator.close()
    assert provider.closed
    assert not stats.events


def test_pcm_bound_records_no_response(monkeypatch):
    monkeypatch.setattr(speech, "MAX_PCM_BYTES", 2)
    stats = Stats()
    provider = Provider(SESSION_EVENTS + [delta(b"\0\1\2\3")])
    with pytest.raises(speech.SpeechSynthesisError, match="PCM limit"):
        list(stream(provider, stats))
    assert not stats.events


@pytest.mark.parametrize("usage", [None, {}, {"input_tokens": True, "output_tokens": 1}])
def test_missing_usage_still_plays(usage):
    stats = Stats()
    provider = Provider(SESSION_EVENTS + [delta(b"\0\1"), done(usage)])
    assert list(stream(provider, stats)) == [b"\0\1"]
    assert stats.events == [usage]


def test_incomplete_response_records_valid_usage_but_fails_speech():
    stats = Stats()
    provider = Provider(SESSION_EVENTS + [
        delta(b"\0\1"), done({"input_tokens": 2, "output_tokens": 3}, status="incomplete"),
    ])
    with pytest.raises(speech.SpeechSynthesisError, match="did not complete"):
        list(stream(provider, stats))
    assert stats.events == [{"input_tokens": 2, "output_tokens": 3}]


@pytest.mark.parametrize("transcript", ["Отлично, я здесь. Слушаю.", "", None])
def test_cue_mismatch_never_yields_audio_and_records(transcript):
    stats = Stats()
    events = SESSION_EVENTS + [delta(b"\0\1")]
    if transcript is not None:
        events += [{"type": "response.output_audio_transcript.done", "response_id": "r",
                    "transcript": transcript}]
    events += [done({"input_tokens": 2, "output_tokens": 3})]
    provider = Provider(events)
    with pytest.raises(speech.SpeechSynthesisError, match="Speech cue transcript mismatch"):
        next(stream(provider, stats, "Слушаю."))
    assert stats.events == [{"input_tokens": 2, "output_tokens": 3}]
    assert provider.closed


def test_cue_accepts_normalized_final_transcript_after_usage_records():
    stats = Stats()
    provider = Provider(SESSION_EVENTS + [
        delta(b"\0\1"),
        {"type": "response.output_audio_transcript.done", "response_id": "r",
         "transcript": "НЕ ДОЖДАЛАСЬ ОТВЁТА!"},
        done({"input_tokens": 2, "output_tokens": 3}),
    ])
    generator = stream(provider, stats, "Не дождалась ответа.")
    assert next(generator) == b"\0\1"
    assert stats.events == [{"input_tokens": 2, "output_tokens": 3}]
    assert list(generator) == []
    assert provider.closed


def test_cue_accepts_transcript_in_final_response():
    stats = Stats()
    final = done({"input_tokens": 2, "output_tokens": 3})
    final["response"]["output"] = [{"type": "message", "content": [
        {"type": "output_audio", "transcript": "Слушаю!"},
    ]}]
    provider = Provider(SESSION_EVENTS + [delta(b"\0\1"), final])
    assert list(stream(provider, stats, "Слушаю.")) == [b"\0\1"]
    assert stats.events == [{"input_tokens": 2, "output_tokens": 3}]
