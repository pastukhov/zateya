import asyncio

import pytest

from ..test_text_turns import make_request, NotingAgent, QueryAgent
from ..text_turns import TextTurnProcessor, TextTurnError
from .review_exchange import Exchange
from .review_voice import command
from .store import KnowledgeStore


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    vault = tmp_path / 'vault'
    vault.mkdir()
    folder = vault / 'Затея' / 'ideas'
    folder.mkdir(parents=True)
    (folder / 'a.md').write_text('Первое утверждение')
    (folder / 'b.md').write_text('Второе утверждение')
    review = tmp_path / 'review'
    review.mkdir()
    monkeypatch.setenv('ZATEYA_REVIEW_DIR', str(review))
    exchange = Exchange()
    question = {'id': 'a' * 64, 'question': 'Какой вариант выбрать?', 'citations': [
        {'path': 'Затея/ideas/a.md', 'quote': 'Первое утверждение'},
        {'path': 'Затея/ideas/b.md', 'quote': 'Второе утверждение'},
    ]}
    exchange.offer([question])
    knowledge = KnowledgeStore(vault, tmp_path / 'state')
    agent = QueryAgent()
    processor = TextTurnProcessor(agent, knowledge=knowledge)

    def req(n, text, **kwargs):
        return make_request(n, text=text, archive_dir=tmp_path / 'archive' / str(n), **kwargs)
    return vault, knowledge, processor, exchange, question, req


def test_query_resolve_context_and_replay(scenario):
    vault, knowledge, processor, exchange, question, req = scenario

    async def run():
        ask = req(1, 'Какие противоречия?')
        result = await processor.process(ask)
        assert result.reply == question['question']
        assert knowledge.completed_operation('mic', ask.request_id) == 'query'
        other = await processor.process(req(2, 'Решение по противоречию: альтернативы.', channel='alice'))
        assert 'Сначала спросите' in other.reply
        assert exchange.next()['id'] == question['id']
        different_client = await processor.process(req(5, 'Решение по противоречию: устарело.', client_id='another'))
        assert 'Сначала спросите' in different_client.reply
        different_context = await processor.process(req(6, 'Решение по противоречию: устарело.', context='another'))
        assert 'Сначала спросите' in different_context.reply
        answer = req(3, 'Решение по противоречию — альтернатива: оба варианта.')
        result = await processor.process(answer)
        assert 'Решение сохранено' in result.reply
        assert exchange.pending()[0]['status'] == 'alternative'
        assert await processor.process(answer) == result
        assert knowledge.completed_operation('mic', answer.request_id) == 'query'
        assert not processor.agent.requests and not processor.agent.recorded
        assert not list(vault.rglob('sources/*.md'))
        ordinary = await processor.process(req(4, 'Противоречия бывают у всех.'))
        assert ordinary.provider == 'codex'
        assert len(processor.agent.requests) == 1

    asyncio.run(run())


def test_changed_sources(scenario):
    vault, _, processor, exchange, question, req = scenario

    async def run():
        assert (await processor.process(req(1, 'Какие противоречия?'))).reply == question['question']
        (vault / 'Затея/ideas/a.md').write_text('Изменилось')
        replay = await processor.process(req(1, 'Какие противоречия?'))
        assert 'Вопрос изменился' in replay.reply
        result = await processor.process(req(2, 'Решение по противоречию: устарело.'))
        assert 'Вопрос изменился' in result.reply
        assert exchange.next()['id'] == question['id']
        assert 'Нет актуальных' in (await processor.process(req(3, 'Какие противоречия?'))).reply

    asyncio.run(run())


def test_ttl(scenario, monkeypatch):
    _, _, processor, exchange, _, req = scenario
    from backend.src.voice_gateway.knowledge import review_voice
    monkeypatch.setattr(review_voice, '_PROMPT_TTL', 0)

    async def run():
        await processor.process(req(1, 'Какие противоречия?'))
        result = await processor.process(req(2, 'Решение по противоречию: ложное срабатывание.'))
        assert 'Сначала спросите' in result.reply
        assert exchange.next()

    asyncio.run(run())


def test_offer_after_save(scenario):
    _, knowledge, processor, exchange, question, req = scenario
    processor.agent = NotingAgent()

    async def run():
        capture = req(1, 'Хочу новую идею.')
        result = await processor.process(capture)
        assert result.reply.endswith(question['question'])
        assert knowledge.completed_operation('mic', capture.request_id) == 'capture'
        replay = await processor.process(capture)
        assert replay.reply == result.reply
        answer = await processor.process(req(2, 'Решение по противоречию: ложное срабатывание.'))
        assert 'Решение сохранено' in answer.reply
        assert exchange.pending()[0]['status'] == 'false_positive'

    asyncio.run(run())


def test_command_boundaries():
    assert command('Какие противоречия?') == ('query', '')
    assert command('Решение по противоречию, устарело.') == ('resolve', 'устарело.')
    assert command('Запиши идею: какие противоречия?') is None
    assert command('Обсудим решение по противоречию.') is None


def test_resolution_recovers_after_exchange_commit(scenario, monkeypatch):
    _, knowledge, processor, exchange, _, req = scenario
    original = knowledge.publish

    async def run():
        await processor.process(req(1, 'Какие противоречия?'))
        answer = req(2, 'Решение по противоречию: устарело.')
        def unavailable(*args, **kwargs):
            raise OSError()
        monkeypatch.setattr(knowledge, 'publish', unavailable)
        with pytest.raises(TextTurnError):
            await processor.process(answer)
        assert exchange.pending()[0]['status'] == 'obsolete'
        monkeypatch.setattr(knowledge, 'publish', original)
        result = await processor.process(answer)
        assert 'Решение сохранено' in result.reply
        assert knowledge.completed_operation('mic', answer.request_id) == 'query'
        assert len(exchange.pending()) == 1

    asyncio.run(run())


def test_recorder_pcm_to_decision_and_tts(tmp_path, scenario):
    import uuid
    import wave

    from ..models import Transcript
    from ..pipeline import VoicePipeline
    from ..test_pipeline import FakeTTS

    _, knowledge, processor, exchange, _, _ = scenario
    phrases = iter(['Какие есть противоречия?', 'Решение по противоречию, встреча в пять.'])

    class StubSTT:
        def transcribe(self, path):
            with wave.open(str(path)) as audio:
                assert audio.getframerate() == 16000
            return Transcript(text=next(phrases), language='ru')

    pipeline = VoicePipeline(StubSTT(), processor.agent, None, FakeTTS(), text_processor=processor)

    async def speak():
        for number, expected in enumerate(['Какой вариант выбрать?', 'Решение сохранено']):
            directory = tmp_path / f'recorder-{number}'
            directory.mkdir()
            audio = directory / 'input.pcm'
            audio.write_bytes(bytes(640))
            job = dict(turn_id=str(uuid.uuid4()), request_id=str(uuid.uuid4()), device_id='mic',
                       created_at='2026-12-21T12:00:00Z', audio_bytes=640, audio_path=str(audio))
            output = await pipeline.run(job)
            with wave.open(str(output)) as wav:
                assert wav.getframerate() == 24000
            assert expected in (directory / 'reply.txt').read_text()
            assert knowledge.completed_operation('mic', job['request_id']) == 'query'
        assert exchange.pending()[0]['reason'] == 'встреча в пять.'
    asyncio.run(speak())


def test_live_review_requires_confirmation_and_fresh_quotes(scenario, tmp_path):
    from ..live_knowledge import Conversation, execute, parse_command
    vault, _, processor, exchange, question, _ = scenario
    state = Conversation()

    def say(text):
        return execute(processor, tmp_path, "mic", "session", state, text, parse_command(text))

    assert say("Какие противоречия?") == question["question"]
    assert "Подтверждаю" in say("Решение по противоречию — оба варианта.")
    assert not exchange.pending()
    page = vault / "Затея/ideas/a.md"
    original = page.read_bytes()
    page.write_text("Изменено")
    assert "изменился" in say("Подтверждаю запись")
    assert not exchange.pending()
    page.write_bytes(original)
    assert say("Какие противоречия?") == question["question"]
    say("Решение по противоречию — оба варианта.")
    assert "Решение сохранено" in say("Подтверждаю запись")
    assert exchange.pending()[0]["status"] == "alternative"
