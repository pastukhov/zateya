import asyncio
from datetime import date
import json

import pytest

from ..test_text_turns import make_request, QueryAgent
from ..text_turns import TextTurnProcessor
from . import feedback, cross_topics, voice_ratings
from .maintenance import _load, maintain
from .review_voice import parse_command
from .test_cross_topics import sample, item


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    store, _, spans = sample(tmp_path)
    monkeypatch.setenv('ZATEYA_REVIEW_DIR', str(tmp_path))
    key, payload, paths = cross_topics.inputs(_load(store), spans)
    reports = {key: dict(links=[item(1, 2)])}
    (tmp_path/'briefs.json').write_text(json.dumps(reports))
    (tmp_path/'topic-spans.json').write_text(json.dumps(spans))
    maintain(store, date.today(), pairs=[], spans=spans, reports=reports)
    processor = TextTurnProcessor(QueryAgent(), knowledge=store)
    async def speak(i, text, **kwargs):
        request = make_request(i, text=text, archive_dir=tmp_path/'archive'/str(i), **kwargs)
        return (await processor.process(request)).reply
    return store, speak, payload, paths


@pytest.mark.parametrize('label', ['полезно', 'очевидно', 'ошибка', 'проверить'])
def test_vote_and_replay(scenario, label):
    store, speak, payload, paths = scenario
    before = store._read(feedback.PATH)
    async def run():
        assert 'таймера' in await speak(1, 'Какие есть гипотезы?')
        assert 'Подтверждаю оценку' in await speak(2, 'Оценка гипотезы: '+label)
        assert not store._read(feedback.VOICE_PATH)
        assert 'Нет' in await speak(3, 'Подтверждаю оценку', context='other')
        reply = await speak(4, 'Подтверждаю оценку')
        assert 'сохранена' in reply
        assert await speak(4, 'Подтверждаю оценку') == reply
    asyncio.run(run())
    assert store._read(feedback.PATH) == before
    assert feedback.votes(feedback.read(store.vault), payload, paths)[0]['rating'] == label


def test_cancel_and_change(scenario):
    store, speak, *_ = scenario
    async def run():
        await speak(1, 'Прочитай первую гипотезу')
        await speak(2, 'Оценка гипотезы — ошибка')
        await speak(3, 'Отмена')
        assert 'Нет' in await speak(4, 'Подтверждаю оценку')
        await speak(5, 'Прочитай гипотезу номер один')
        await speak(6, 'Оценка гипотезы полезно')
        store._write('ideas/0.md', b'changed')
        assert 'изменил' in await speak(7, 'Подтверждаю оценку')
        assert not store._read(feedback.VOICE_PATH)
    asyncio.run(run())


def test_no_implicit_votes():
    for text in ['полезно', 'Не подтверждаю оценку', 'Ошибка', 'Гипотеза неверна', 'Я сказал оценка гипотезы полезно']:
        assert not parse_command(text)


def test_live_device_session_and_duplicate(scenario, tmp_path):
    import httpx
    from fastapi import FastAPI
    from ..live_knowledge import install_commands

    store, _, payload, paths = scenario
    app = FastAPI()
    processor = TextTurnProcessor(QueryAgent(), knowledge=store)
    install_commands(app, processor, {'mic': 'test'}, tmp_path)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            async def send(n, text, session='a'):
                return await client.post('/api/voice/live/command',
                                         json=dict(session=session*32, sequence=n, text=text))
            assert (await send(1, 'Какие есть гипотезы?')).status_code == 401
            client.headers.update({'Authorization': 'Bearer test', 'X-Device-Id': 'mic'})
            assert 'таймера' in (await send(1, 'Прочитай гипотезу')).json()['reply']
            assert 'Подтверждаю' in (await send(2, 'Оценка гипотезы, проверить.')).json()['reply']
            assert 'Нет' in (await send(3, 'Подтверждаю оценку', 'b')).json()['reply']
            assert 'Нет' in (await send(4, 'Подтверждаю оценку')).json()['reply']
            await send(5, 'Прочитай первую гипотезу')
            await send(6, 'Оценка гипотезы: ошибка')
            await send(7, 'Отмена')
            assert 'Нет' in (await send(8, 'Подтверждаю оценку')).json()['reply']
            assert store._read(feedback.VOICE_PATH) is None
            await send(9, 'Прочитай гипотезу')
            await send(10, 'Оценка гипотезы: полезно')
            res = (await send(11, 'Подтверждаю оценку')).json()
            assert 'сохранена' in res['reply']
            assert (await send(11, 'Подтверждаю оценку')).json() == res
            assert (await send(9, 'Прочитай гипотезу')).status_code == 409
    asyncio.run(run())
    assert feedback.votes(feedback.read(store.vault), payload, paths)[0]['rating'] == 'полезно'


def test_manual_priority_and_expiry(scenario):
    store, speak, *_ = scenario
    voice = voice_ratings.VoiceRatings()
    key = ('live', 'a', 'mic')
    voice.handle(store, key, ('hypothesis', '1'))
    voice.handle(store, key, ('rate', 'ошибка'))
    voice.sessions[key].expires = 0
    assert 'Нет' in voice.handle(store, key, ('vote', ''))
    raw = store._read(feedback.PATH).decode().replace(' без-оценки\n', ' проверить\n')
    store._write(feedback.PATH, raw.encode())
    async def run():
        await speak(1, 'Прочитай гипотезу')
        await speak(2, 'Оценка гипотезы: очевидно')
        assert 'ручная оценка' in await speak(3, 'Подтверждаю оценку')
    asyncio.run(run())
    assert store._read(feedback.PATH).decode() == raw
    assert not store._read(feedback.VOICE_PATH)


def test_spoken_forms():
    assert parse_command('Затея, прочитай вторую гипотезу.') == ('hypothesis', '2')
    assert parse_command('Следующая гипотеза.') == ('hypothesis', 'next')
    assert parse_command('Оцени гипотезу как полезную.') == ('rate', 'полезно')
    assert parse_command('Поставь гипотезе оценку «Ошибка».') == ('rate', 'ошибка')
    assert parse_command('Оценка гипотезы: «Проверить».') == ('rate', 'проверить')
    assert not parse_command('Не оцени гипотезу как полезную.')


def test_explicit_manual_reset_overrides_voice(scenario):
    store, speak, payload, paths = scenario
    async def run():
        await speak(1, 'Прочитай гипотезу')
        await speak(2, 'Оценка гипотезы: полезно')
        await speak(3, 'Подтверждаю оценку')
        raw = store._read(feedback.PATH).decode().replace(' без-оценки\n', ' снять\n')
        store._write(feedback.PATH, raw.encode())
        assert not feedback.votes(feedback.read(store.vault), payload, paths)
        await speak(4, 'Прочитай гипотезу')
        await speak(5, 'Оценка гипотезы: ошибка')
        assert 'ручная' in await speak(6, 'Подтверждаю оценку')
        assert store._read(feedback.PATH).decode() == raw
    asyncio.run(run())
