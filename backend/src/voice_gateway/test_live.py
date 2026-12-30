import asyncio
import base64

import pytest

from .live import live_bridge, Transcript
from .test_realtime_bridge import Device, Provider, Ledger


def test_overlapping_transcripts():
    text = Transcript()
    text.append("output", "Да", 100, 400)
    text.append("input", "Где", 0, 100)
    text.append("input", " сервер?", 130, 500)
    assert text.latest() == "Где сервер?"
    assert text.context() == [("input", "Где сервер?"), ("output", "Да")]


def test_simultaneous_pcm_and_final_usage(tmp_path):
    async def scenario():
        d, p, ledger = Device(), Provider(), Ledger()
        task = asyncio.create_task(live_bridge(d, p, ledger, tmp_path, key="fake"))
        start = await p.output.get()
        assert start["type"] == "session.start"
        assert start["session"]["model"] == "gpt-live-1.2"
        assert start["session"]["audio"]["output"]["voice"] == "shimmer"
        assert d.output.empty()
        await p.input.put({"type": "session.started"})
        assert await d.output.get() == "ready"
        pcm = b"\x00\x10" * 480
        await p.input.put({"type": "session.output_audio.delta",
                           "delta": base64.b64encode(pcm * 3).decode()})
        assert await d.output.get() == "speaking"
        assert await d.output.get() == pcm
        await d.input.put({"bytes": bytes(960)})
        assert (await p.output.get())["type"] == "session.input_audio.append"
        await p.input.put({"type": "session.usage.updated", "usage": {"seconds": 12}})
        await d.input.put({"text": "done"})
        assert (await p.output.get())["type"] == "session.close"
        assert not ledger.events
        await p.input.put({"type": "session.closed", "usage": {"seconds": 18}})
        assert await task is None
        assert ledger.events == [("live", {"seconds": 18})]
    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_incomplete_close_is_reported_without_restart(tmp_path):
    async def scenario():
        d, p, ledger = Device(), Provider(), Ledger()
        await p.input.put({"type": "session.started"})
        await d.input.put({"text": "done"})
        original = p.recv

        async def receive():
            if p.input.empty():
                await asyncio.sleep(.01)
                raise ConnectionResetError
            return await original()

        p.recv = receive
        await live_bridge(d, p, ledger, tmp_path, key="fake")
        assert ledger.events == [("live", None)]
    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_stop_during_lookup(tmp_path, monkeypatch):
    from . import live

    async def scenario():
        d, p, ledger = Device(), Provider(), Ledger()
        waiting = asyncio.Event()
        stopped = asyncio.Event()

        async def lookup(*args):
            try:
                waiting.set()
                await asyncio.Future()
            finally:
                stopped.set()

        monkeypatch.setattr(live, "delegate", lookup)
        for event in [{"type": "session.started"},
                      {"type": "session.input_transcript.delta", "delta": "Где?", "start_ms": 1, "end_ms": 9},
                      {"type": "session.delegation.created", "delegation": {"id": "d"}}]:
            await p.input.put(event)
        task = asyncio.create_task(live_bridge(d, p, ledger, tmp_path, key="fake"))
        await waiting.wait()
        await d.input.put({"text": "done"})
        while (await p.output.get())["type"] != "session.close":
            pass
        await p.input.put({"type": "session.closed", "usage": {"seconds": 1}})
        await task
        assert stopped.is_set() and ledger.events == [("live", {"seconds": 1})]
    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_all_spoken_profiles_match_live():
    from .live import SESSION
    from .tts import marin_profile, marin_speech
    assert SESSION["audio"]["output"]["voice"] == marin_speech.VOICE == "shimmer"
    for codec in ("pcm", "mp3"):
        assert marin_profile.profile(codec).voice == "shimmer"


def test_recover_short_delivery_delay_without_burst_or_permanent_lag():
    from .live import FrameClock
    clock = FrameClock()
    assert clock.advance(.98) == pytest.approx(1.0)
    now = 1.1
    for _ in range(10):
        following = clock.advance(now)
        assert following - now >= .00999
        now = following
    assert now == pytest.approx(1.2)
    assert clock.advance(now) == pytest.approx(1.22)
    # A long idle interval must not make a new sentence play at twice the rate.
    assert clock.advance(20.) == pytest.approx(20.02)


def test_pause_and_fast_follow_up():
    t = Transcript()
    t.append('input', 'Расскажи о плане ', 0, 400)
    t.append('input', 'на завтра', 1500, 1800)
    assert t.latest() == 'Расскажи о плане на завтра'
    t.append('output', 'Да.', 1850, 2050)
    t.append('input', 'А потом?', 2100, 2500)
    assert t.latest() == 'А потом?'


def test_no_notes_and_paths(tmp_path, monkeypatch):
    from . import live
    import json
    import httpx
    calls = []
    def lookup(vault, question, prior, **kwargs):
        calls.append(prior)
        return {'retrieved_pages': [{'path':'new.md'}]}
    monkeypatch.setattr(live, 'dialog_search', lookup)
    payloads = []
    async def post(self, url, **kwargs):
        payloads.append(json.loads(kwargs['json']['input']))
        return httpx.Response(200, request=httpx.Request('POST', url), json=dict(
            status='completed', usage={}, output=[dict(type='message', content=[
                dict(type='output_text', text='Ответ')])]))
    monkeypatch.setattr(httpx.AsyncClient, 'post', post)
    async def scenario():
        for q in ['А там?', 'Ответь без моих заметок', 'Не ищи в заметках',
                  'Без поиска в моих заметках', 'Не используй мои заметки']:
            paths = []
            await live.delegate('fake', Ledger(), tmp_path, q,
                [('input','Дом'), ('output','личное'), ('input',q)], None, ('old.md',), paths)
            assert paths == (['new.md'] if q == 'А там?' else [])
    asyncio.run(scenario())
    assert calls == [dict(question='Дом', paths=['old.md'])]
    assert all('личное' not in str(p) and not p['evidence']['retrieved_pages'] for p in payloads[1:])


def test_playback_clock_and_late_report():
    from .live_playback import Playback
    now = [1.]
    p = Playback(lambda: now[0])
    p.microphone()
    now[0] = 2.
    p.begin(0, 20)
    for _ in range(3):
        p.queued(0)
        p.wrote(0)
    now[0] = 2.36
    for value in ('played:-1', 'played:90', 'played:100', 'played:abc'):
        p.ack(value)
    assert not p.latencies
    p.ack('played:60')
    assert p.latencies == [1320]
    assert not p.complete
    p.finish()
    assert p.complete == {0}
    p.queued(0)
    assert not p.complete


@pytest.mark.parametrize('played', [None, 20, 400])
def test_virtual_live_playback_and_source_memory(tmp_path, monkeypatch, played, caplog):
    import logging
    from . import live
    from .dialog_memory import DialogTurn
    monkeypatch.setattr(live.logger, "handlers", [caplog.handler])
    monkeypatch.setattr(live.logger, "propagate", False)
    caplog.set_level(logging.INFO, logger=live.logger.name)
    async def scenario():
        d, p, ledger = Device(), Provider(), Ledger()
        remembered = []
        calls = []
        async def answer(key, stats, vault, question, context, semantic, previous, paths):
            calls.append((question, previous))
            paths.append('current.md')
            return 'ответ'
        monkeypatch.setattr(live, 'delegate', answer)
        task = asyncio.create_task(live_bridge(d, p, ledger, tmp_path, key='fake',
            mobile=True, history=(DialogTurn('Дом' + 'я' * 500, 'Да', ('old.md',)),), remember=remembered.append))
        await p.output.get()
        await p.input.put(dict(type='session.started'))
        prior = await p.output.get()
        assert await d.output.get() == 'ready'
        await d.input.put(dict(bytes=bytes(960)))
        await p.output.get()
        async def delta(role, start, end, text):
            await p.input.put(dict(type=f'session.{role}_transcript.delta',
                                   start_ms=start, end_ms=end, delta=text))
        async def request(n):
            await p.input.put(dict(type='session.delegation.created', delegation=dict(id=n)))
            assert (await p.output.get())['content'] == 'ответ'
        await delta('input', 0, 20, 'А там?')
        await request('one')
        await delta('output', 30, 180, 'Маяк.')
        frames = b'\x00\x10' * 480 + bytes(960*20)
        await p.input.put(dict(type='session.output_audio.delta',
                               delta=base64.b64encode(frames).decode()))
        assert await d.output.get() == 'speaking'
        for _ in range(20):
            assert len(await d.output.get()) == 960
        assert await d.output.get() == 'listening'
        if played:
            await d.input.put(dict(text=f'played:{played}'))
            await d.input.put(dict(bytes=bytes(960)))
            await p.output.get()
        if played == 400:
            await delta('input', 210, 280, 'Подробнее?')
            await request('two')
            assert calls[-1] == ('Подробнее?', ('current.md',))
        assert calls[0] == ('А там?', ('old.md',))
        await d.input.put(dict(text='done'))
        assert (await p.output.get())['type'] == 'session.close'
        await p.input.put(dict(type='session.closed', usage={'seconds':1}))
        await task
        assert prior['type'] == 'session.thinking.append' and 'Дом' in prior['content']
        assert remembered == ([DialogTurn('А там?', 'Маяк.', ('current.md',))] if played == 400 else [])
        assert ('question_to_play_ms=' in caplog.text) == bool(played)
        assert 'Маяк' not in caplog.text
        assert 'Live stop cause=device_done' in caplog.text
    asyncio.run(asyncio.wait_for(scenario(), 4))


def test_barge_in_separates_questions():
    t = Transcript()
    t.append('input', 'Где дом?', 0, 400)
    t.append('output', 'На улице...', 500, 1400)
    t.append('input', 'Стоп!', 900, 1100)
    assert t.latest() == 'Стоп!'


def test_unheard_output_is_not_used_for_delegation():
    t = Transcript()
    t.append('input', 'Первый', 0, 400)
    t.append('output', 'Не услышано', 500, 1100)
    t.append('input', 'Второй', 1200, 1400)
    assert t.context(confirmed=set()) == [('input','Первый'), ('input','Второй')]
    assert t.context(confirmed={0}) == t.context()


def test_output_boundary_after_overlapping_interruption():
    t = Transcript()
    for role, text, start, end in [('input', 'А', 0, 400), ('output', 'Б', 500, 2400),
                                  ('input', 'В', 1500, 1800), ('output', 'Г', 3500, 4000)]:
        t.append(role, text, start, end)
    assert t.context({1500}) == [('input', 'А'), ('input', 'В'), ('output', 'Г')]


def test_two_answers_one_speaking_interval():
    from .live_playback import Playback
    p = Playback()
    p.begin(0, 20)
    for key in [0] * 11 + [1500] * 3:
        p.queued(key)
        p.wrote(key, 20)
    p.finish()
    p.ack('played:220')
    assert p.complete == {0}
    p.ack('played:280')
    assert p.complete == {0, 1500}


@pytest.mark.parametrize('question', ['Не ищи в заметке', 'Не заглядывай в заметку'])
def test_singular_opt_out(question):
    from .dialog_search import skip_notes
    assert skip_notes(question)


@pytest.mark.parametrize('late', [False, True])
def test_late_transcript_and_follow_up_in_trailing_silence(tmp_path, late):
    async def scenario():
        d, p = Device(), Provider()
        heard = []
        task = asyncio.create_task(live_bridge(d, p, Ledger(), tmp_path, key='fake', remember=heard.append))
        await p.output.get()
        await p.input.put(dict(type='session.started'))
        assert await d.output.get() == 'ready'

        async def delta(role, start, end, text):
            await p.input.put(dict(type=f'session.{role}_transcript.delta',
                                   start_ms=start, end_ms=end, delta=text))

        async def burst(n):
            data = b'\x00\x10' * 480 + bytes(960*n)
            await p.input.put(dict(type='session.output_audio.delta',
                                   delta=base64.b64encode(data).decode()))

        await delta('input', 0, 400, 'Первый')
        await burst(10)
        assert await d.output.get() == 'speaking'
        assert len(await d.output.get()) == 960
        await d.input.put(dict(text='played:20'))
        if not late:
            await delta('output', 500, 1000, 'Один')
        await delta('input', 1100, 1300, 'Второй')
        if late:
            await delta('output', 500, 1000, 'Один')
        await delta('output', 1400, 1650, 'Два')
        await burst(20)
        for _ in range(30):
            assert len(await d.output.get()) == 960
        assert await d.output.get() == 'listening'
        await d.input.put(dict(text='played:620'))
        await d.input.put(dict(text='done'))
        assert (await p.output.get())['type'] == 'session.close'
        await p.input.put(dict(type='session.closed', usage={'seconds':1}))
        await task
        assert [(t.question, t.answer) for t in heard] == [('Первый','Один'), ('Второй','Два')]
    asyncio.run(asyncio.wait_for(scenario(), 4))


def test_late_playback_report_before_resetting_clock():
    from .live_playback import Playback
    p = Playback()
    p.begin(0, 20)
    p.queued(0)
    p.wrote(0)
    p.finish()
    p.queued(0)
    p.ack('played:20')
    p.begin(0, 20)
    assert p.played == p.sent == 0 and not p.complete
    p.wrote(0)
    p.finish()
    p.ack('played:20')
    assert p.complete == {0}


def test_silence_backlog_does_not_restart_the_session():
    from .live import AudioQueue
    queue = AudioQueue()
    voice = b'\x00\x10' * 480
    for frame in [voice] + [bytes(960)] * 400 + [voice]:
        queue.offer(frame, 0, 20)
    assert queue.trimmed == 380
    assert queue.peak == 22
    assert [queue.get_nowait()[0] for _ in range(22)] == [voice] + [bytes(960)] * 20 + [voice]


def test_continuation_does_not_wait_for_missing_ack():
    from .live import playback, Gaps
    from .live_playback import Playback
    from .echo_filter import EchoFilter

    async def scenario():
        d = Device()
        p = Playback()
        frames = asyncio.Queue()
        voice = b'\x00\x10' * 480
        for pcm in [voice] + [bytes(960)] * 22 + [voice] + [bytes(960)] * 20:
            voiced = pcm == voice
            if voiced:
                p.queued(0)
            frames.put_nowait((pcm, 0, 20, voiced))
        task = asyncio.create_task(playback(d, frames, EchoFilter(), Gaps(), p))
        try:
            assert await d.output.get() == 'speaking'
            for _ in range(20):
                assert isinstance(await d.output.get(), bytes)
            assert await asyncio.wait_for(d.output.get(), .35) == voice
            for _ in range(19):
                assert isinstance(await d.output.get(), bytes)
            assert not p.complete
            p.ack('played:800')
            assert await d.output.get() == 'listening'
            assert p.complete == {0}
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    asyncio.run(asyncio.wait_for(scenario(), 4))


def test_audio_queue_keeps_normal_silence_and_fails_on_real_overload():
    from .live import AudioQueue, ProviderLost
    queue = AudioQueue()
    for _ in range(300):
        queue.offer(bytes(960), 0, 20)
        assert not queue.get_nowait()[-1]
    assert queue.trimmed == 0
    for _ in range(250):
        queue.offer(b'\x00\x10' * 480, 0, 20)
    with pytest.raises(ProviderLost):
        queue.offer(b'\x00\x10' * 480, 0, 20)


@pytest.mark.parametrize("count", [20, 40])
def test_slow_microphone_send_does_not_block_reception_or_speaker(tmp_path, count):
    async def scenario():
        d, p = Device(), Provider()
        blocked, resume = asyncio.Event(), asyncio.Event()
        send = p.send

        async def slow_send(raw):
            if 'session.input_audio.append' in raw:
                blocked.set()
                await resume.wait()
            await send(raw)

        p.send = slow_send
        task = asyncio.create_task(live_bridge(d, p, Ledger(), tmp_path, key="fake"))
        await p.output.get()
        await p.input.put({"type": "session.started"})
        assert await d.output.get() == "ready"
        frames = [bytes([i]) * 960 for i in range(count)]
        for pcm in frames:
            await d.input.put({"bytes": pcm})
        await blocked.wait()
        await p.input.put({"type": "session.output_audio.delta",
                           "delta": base64.b64encode(frames[1] * 3).decode()})
        assert await d.output.get() == "speaking"
        assert await d.output.get() == frames[1]
        for _ in range(200):
            if d.input.empty():
                break
            await asyncio.sleep(0)
        assert d.input.qsize() == max(0, count - 25)
        await d.input.put({"text": "done"})
        resume.set()
        for pcm in frames:
            assert base64.b64decode((await p.output.get())["audio"]) == pcm
        assert (await p.output.get())["type"] == "session.close"
        await p.input.put({"type": "session.closed", "usage": {}})
        await task

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_deep_backlog_shortens_only_silence_between_phrases():
    from .live import AudioQueue
    queue = AudioQueue()
    voice = b'\x00\x10' * 480
    for frame in [voice]*40 + [bytes(960)]*20 + [voice]:
        queue.offer(frame, 0, 20)
    frames = [queue.get_nowait()[0] for _ in range(queue.qsize())]
    assert frames == [voice]*40 + [bytes(960)]*10 + [voice]


def test_quiet_nonzero_pcm_survives_deep_queue():
    from .live import AudioQueue
    queue = AudioQueue()
    for frame in [b'\x00\x10'*480]*40 + [b'\x01\x00'*480]*20:
        queue.offer(frame, 0, 20)
    assert queue.qsize() == 60


def test_live_uses_one_answer_request_for_multiple_sources(tmp_path, monkeypatch):
    import httpx
    import json
    from .live import delegate

    for name in ('one', 'two', 'hidden'):
        prefix = '---\nai_review: false\n---\n' if name == 'hidden' else ''
        (tmp_path / (name+'.md')).write_text(prefix + 'Камера у окна видит двор. ' + name)

    class Ranker:
        indexed = True
        ranked = False

        def rank(self, query, docs):
            self.ranked = True
            return {}, {}

        def choose(self, *args):
            pytest.fail("Live must not issue a second Responses request for source selection")

    payloads = []

    async def post(self, url, **kwargs):
        payloads.append(kwargs['json'])
        return httpx.Response(200, request=httpx.Request('POST', url), json=dict(
            status='completed', usage={}, output=[dict(type='message', content=[
                dict(type='output_text', text='Двор.')])]))

    monkeypatch.setattr(httpx.AsyncClient, 'post', post)
    paths = []
    ranker = Ranker()
    reply = asyncio.run(delegate('fake', Ledger(), tmp_path, 'Что видит камера у окна?',
                                 [], ranker, paths=paths))
    assert ranker.ranked and reply == 'Двор.'
    payload, = payloads
    pages = json.loads(payload['input'])['evidence']['retrieved_pages']
    assert set(paths) == {p['path'] for p in pages} == {'one.md', 'two.md'}
    assert 'первоисточник' in payload['instructions']


def test_repository_scope_follows_dialog_and_resets(tmp_path, monkeypatch):
    import httpx
    import json
    from . import live
    evidence = []

    async def post(self, url, **kwargs):
        evidence.append(json.loads(kwargs['json']['input'])['evidence'])
        return httpx.Response(200, request=httpx.Request('POST', url), json=dict(
            status='completed', usage={}, output=[dict(type='message', content=[
                dict(type='output_text', text='Ответ')])]))

    monkeypatch.setattr(httpx.AsyncClient, 'post', post)

    async def scenario():
        context, previous = [], []
        for q in ['Расскажи про наш домашний сервер', 'А какие там контейнеры?',
                  'А что там использует PostgreSQL?', 'Какой маршрут на январь?', 'А какие там сервисы?']:
            paths = []
            context.append(('input', q))
            await live.delegate('fake', Ledger(), tmp_path, q, context, None, previous, paths)
            context.append(('output', 'Ответ'))
            previous = paths
    asyncio.run(scenario())
    assert ['repository' in item for item in evidence] == [True, True, True, False, False]
