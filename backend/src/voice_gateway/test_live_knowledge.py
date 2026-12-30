import asyncio

import httpx
from .app import create_app
from .config import SecurityConfig

from .knowledge.store import KnowledgeStore, metadata
from .knowledge.review_voice import parse_command


def test_only_explicit_commands():
    for text in ("Не запомни это", "Он сказал запомни текст", "Да", "Подтверждаю",
                 "Что ты запомнила?", "Отмени запись", "Запомни?"):
        assert not parse_command(text)
    assert parse_command("Запомни, зелёный чай.")
    assert parse_command("Какие есть противоречия?")


def test_confirmed_device_commands(tmp_path, monkeypatch):
    store = KnowledgeStore(tmp_path, tmp_path / "state")
    topic = store.root / "wiki/concepts/tea.md"
    topic.parent.mkdir(parents=True)
    original = "---\ntype: concepts\ntitle: Зелёный чай\n---\nАвторский текст"
    topic.write_text(original)
    monkeypatch.setenv("VOICE_KNOWLEDGE_ENABLED", "true")
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    monkeypatch.setenv("ZATEYA_REVIEW_DIR", str(tmp_path / "absent"))
    monkeypatch.setenv("VOICE_DEVICE_TOKENS", '{"mic":"test"}')
    app = create_app(tmp_path, agent=object(), security=SecurityConfig(api_key="different", auth_enabled=True))

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            async def send(n, text, session="a"):
                return await client.post("/api/voice/live/command",
                                         json=dict(session=session * 32, sequence=n, text=text))
            assert (await send(1, "Запомни чай")).status_code == 401
            client.headers.update({"Authorization": "Bearer test", "X-Device-Id": "mic"})
            assert (await send(1, "Как дела?")).status_code == 400
            assert "Подтверждаю" in (await send(2, "Запомни, зелёный чай.")).json()["reply"]
            assert "Нет" in (await send(3, "Подтверждаю запись", "b")).json()["reply"]
            assert "Нет" in (await send(1, "Подтверждаю запись")).json()["reply"]
            await send(3, "Запомни, зелёный чай.")
            assert not (store.root / "ideas").exists()
            reply = await send(4, "Подтверждаю запись.")
            assert "Сохранила" in reply.json()["reply"]
            assert (await send(4, "Подтверждаю запись.")).json() == reply.json()
            first, = (store.root / "ideas").glob("*.md")
            before = first.read_bytes()
            assert metadata(before)["topics"] == ["[[Затея/wiki/concepts/tea]]"]
            assert topic.read_text() == original
            await send(5, "Дополни предыдущую мысль, завтра.")
            await send(6, "Подтверждаю запись")
            second, = set(first.parent.glob("*.md")) - {first}
            assert f"[[Затея/ideas/{first.stem}]]" in second.read_text()
            assert first.read_bytes() == before
            await send(7, "Запомни отменённое")
            await send(8, "Отмена")
            assert "Нет" in (await send(9, "Подтверждаю запись")).json()["reply"]
            assert len(list(first.parent.glob("*.md"))) == 2
            assert "недоступен" in (await send(10, "Какие противоречия?")).json()["reply"]

    asyncio.run(scenario())


def test_live_dispatches_only_input(tmp_path):
    from .live import live_bridge
    from .test_realtime_bridge import Device, Provider, Ledger

    async def scenario():
        sent = []

        async def submit(sequence, text):
            sent.append((sequence, text))
            return "Жду подтверждения."

        d, p = Device(), Provider()
        task = asyncio.create_task(live_bridge(d, p, Ledger(), tmp_path, key="fake", submit=submit))
        await p.output.get()
        await p.input.put({"type": "session.started"})
        for role, delta in [("input", "Запомни чай"), ("output", "Подтверждаю запись")]:
            await p.input.put({"type": f"session.{role}_transcript.delta", "delta": delta,
                               "start_ms": 1, "end_ms": 500})
        await p.input.put({"type": "session.delegation.created", "delegation": {"id": "d"}})
        assert "Жду подтверждения" in (await p.output.get())["content"]
        assert sent == [(500, "Запомни чай")]
        await d.input.put({"text": "done"})
        await p.output.get()
        await p.input.put({"type": "session.closed", "usage": {"seconds": 1}})
        await task
    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_only_heard_topic_can_supply_idea():
    from .live import Transcript
    t = Transcript()
    t.append('input', 'Есть гипотезы про ИИ-камеру?', 10, 100)
    t.append('output', 'Гипотеза: камера увидит дверь.', 110, 200)
    t.append('input', 'Полезная гипотеза', 210, 300)
    assert not t.discussion(set())
    assert t.discussion({10}) == 'камера увидит дверь.'
    t.append('input', 'Есть гипотезы про спорт?', 5310, 5400)
    assert not t.discussion({10})


def test_topic_without_notes_does_not_read_cards():
    from .knowledge.voice_ratings import dialog
    assert not dialog("Какие гипотезы про камеру без моих заметок?")


def test_live_discussion_fallback(tmp_path, monkeypatch):
    from . import live
    from .test_realtime_bridge import Device, Provider, Ledger

    async def lookup(*args):
        return "Есть данные о камере."

    async def submit(sequence, text):
        assert sequence == 500 and text == "Какие гипотезы про камеру?"
        return live.voice_ratings.DISCUSS

    async def scenario():
        d, p = Device(), Provider()
        task = asyncio.create_task(live.live_bridge(d, p, Ledger(), tmp_path, key="fake", submit=submit))
        await p.output.get()
        await p.input.put({"type": "session.started"})
        await p.input.put({"type": "session.input_transcript.delta", "delta": "Какие гипотезы про камеру?",
                           "start_ms": 1, "end_ms": 500})
        await p.input.put({"type": "session.delegation.created", "delegation": {"id": "d"}})
        content = (await p.output.get())["content"]
        assert "данные о камере" in content and "Гипотеза:" in content
        await d.input.put({"text": "done"})
        await p.output.get()
        await p.input.put({"type": "session.closed", "usage": {"seconds": 1}})
        await task

    monkeypatch.setattr(live, "delegate", lookup)
    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_discussion_follows_revision_without_reusing_old_reply():
    from .live import Transcript
    t = Transcript()
    t.append('input', 'Есть гипотезы про камеру?', 10, 100)
    t.append('output', 'Гипотеза: камера увидит дверь.', 110, 200)
    t.append('input', 'А если у окна?', 210, 300)
    t.append('output', 'Гипотеза: камера увидит двор.', 310, 400)
    t.append('input', 'Полезная гипотеза', 410, 500)
    assert t.discussion({10, 210}) == 'камера увидит двор.'
    assert not t.discussion({10})
