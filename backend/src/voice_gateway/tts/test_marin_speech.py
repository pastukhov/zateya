import base64
from contextlib import contextmanager
import json

import pytest

from . import marin_speech as speech
from .marin_profile import MODEL, STYLE, VOICE


class Budget:
    def __init__(self, *, denied=False):
        self.denied = denied
        self.reserved = []
        self.settled = []

    def reserve(self, amount):
        self.reserved.append(amount)
        return (None, "budget_exhausted") if self.denied else (1, None)

    def settle(self, reservation, amount):
        self.settled.append((reservation, amount))

    @contextmanager
    def factory(self, path):
        assert path == speech.BUDGET_PATH
        yield self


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


def stream(provider, budget, text="Проверка звука."):
    return speech.speech_pcm(text, "synthetic", connect_fn=provider.connect,
                             budget_factory=budget.factory)


def test_speech_pcm_protocol_and_accounting():
    budget = Budget()
    provider = Provider(SESSION_EVENTS + [
        delta(b"\0\1\2"), delta(b"\3\4\5"),
        done({"input_tokens": 12, "output_tokens": 100,
              "output_token_details": {"text_tokens": 10, "audio_tokens": 90}}),
    ])
    assert list(stream(provider, budget)) == [b"\0\1", b"\2\3\4\5"]
    assert budget.reserved == [128000 * 4 + 4096 * 64]
    assert budget.settled == [(1, 12 * 4 + 90 * 64 + 10 * 24)]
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
def test_invalid_text_does_not_reserve_or_connect(text):
    budget = Budget()
    provider = Provider([])
    with pytest.raises(speech.SpeechSynthesisError, match="Invalid speech text"):
        list(stream(provider, budget, text))
    assert not budget.reserved
    assert not provider.connections


def test_budget_denial_prevents_provider_access():
    budget = Budget(denied=True)
    provider = Provider([])
    with pytest.raises(speech.SpeechSynthesisError, match="Speech budget unavailable"):
        list(stream(provider, budget))
    assert not provider.connections
    assert not budget.settled


def test_pre_inference_failure_releases_reservation():
    budget = Budget()
    provider = Provider([
        {"type": "session.created"},
        {"type": "error", "error": {"message": "private text"}},
    ])
    with pytest.raises(speech.SpeechSynthesisError, match="Speech provider rejected") as exc:
        list(stream(provider, budget))
    assert "private text" not in str(exc.value)
    assert budget.settled == [(1, 0)]
    assert provider.closed


@pytest.mark.parametrize("events", [
    [TimeoutError("private text")],
    [delta(b"\0\1", response_id="wrong")],
    [{"type": "response.output_audio.delta", "response_id": "r", "delta": "not base64"}],
    [done({"input_tokens": 1, "output_tokens": 1}, response_id="wrong")],
])
def test_post_inference_failure_keeps_reservation(events):
    budget = Budget()
    provider = Provider(SESSION_EVENTS + events)
    with pytest.raises(speech.SpeechSynthesisError) as exc:
        list(stream(provider, budget))
    assert "private text" not in str(exc.value)
    assert not budget.settled
    assert provider.closed


def test_cancelled_consumer_keeps_reservation():
    budget = Budget()
    provider = Provider(SESSION_EVENTS + [delta(b"\0\1")])
    generator = stream(provider, budget)
    assert next(generator) == b"\0\1"
    generator.close()
    assert provider.closed
    assert not budget.settled


def test_pcm_bound_keeps_reservation(monkeypatch):
    monkeypatch.setattr(speech, "MAX_PCM_BYTES", 2)
    budget = Budget()
    provider = Provider(SESSION_EVENTS + [delta(b"\0\1\2\3")])
    with pytest.raises(speech.SpeechSynthesisError, match="PCM limit"):
        list(stream(provider, budget))
    assert not budget.settled


@pytest.mark.parametrize("usage", [None, {}, {"input_tokens": True, "output_tokens": 1}])
def test_missing_usage_keeps_reservation(usage):
    budget = Budget()
    provider = Provider(SESSION_EVENTS + [delta(b"\0\1"), done(usage)])
    assert list(stream(provider, budget)) == [b"\0\1"]
    assert not budget.settled


def test_incomplete_response_settles_valid_usage_but_fails_speech():
    budget = Budget()
    provider = Provider(SESSION_EVENTS + [
        delta(b"\0\1"), done({"input_tokens": 2, "output_tokens": 3}, status="incomplete"),
    ])
    with pytest.raises(speech.SpeechSynthesisError, match="did not complete"):
        list(stream(provider, budget))
    assert budget.settled == [(1, 2 * 4 + 3 * 64)]


def test_ambiguous_output_classification_uses_high_rate():
    assert speech.usage_cost({"input_tokens": 2, "output_tokens": 3}) == 2 * 4 + 3 * 64
    assert speech.usage_cost({
        "input_tokens": 2, "output_tokens": 3,
        "output_token_details": {"audio_tokens": 2, "text_tokens": 2},
    }) == 2 * 4 + 3 * 64


@pytest.mark.parametrize("transcript", ["Отлично, я здесь. Слушаю.", "", None])
def test_cue_mismatch_never_yields_audio_and_settles(transcript):
    budget = Budget()
    events = SESSION_EVENTS + [delta(b"\0\1")]
    if transcript is not None:
        events += [{"type": "response.output_audio_transcript.done", "response_id": "r",
                    "transcript": transcript}]
    events += [done({"input_tokens": 2, "output_tokens": 3})]
    provider = Provider(events)
    with pytest.raises(speech.SpeechSynthesisError, match="Speech cue transcript mismatch"):
        next(stream(provider, budget, "Слушаю."))
    assert budget.settled == [(1, 2 * 4 + 3 * 64)]
    assert provider.closed


def test_cue_accepts_normalized_final_transcript_after_usage_settles():
    budget = Budget()
    provider = Provider(SESSION_EVENTS + [
        delta(b"\0\1"),
        {"type": "response.output_audio_transcript.done", "response_id": "r",
         "transcript": "НЕ ДОЖДАЛАСЬ ОТВЁТА!"},
        done({"input_tokens": 2, "output_tokens": 3}),
    ])
    generator = stream(provider, budget, "Не дождалась ответа.")
    assert next(generator) == b"\0\1"
    assert budget.settled == [(1, 2 * 4 + 3 * 64)]
    assert list(generator) == []
    assert provider.closed


def test_cue_accepts_transcript_in_final_response():
    budget = Budget()
    final = done({"input_tokens": 2, "output_tokens": 3})
    final["response"]["output"] = [{"type": "message", "content": [
        {"type": "output_audio", "transcript": "Слушаю!"},
    ]}]
    provider = Provider(SESSION_EVENTS + [delta(b"\0\1"), final])
    assert list(stream(provider, budget, "Слушаю.")) == [b"\0\1"]
    assert budget.settled == [(1, 2 * 4 + 3 * 64)]
