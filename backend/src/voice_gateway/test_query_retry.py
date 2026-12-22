import asyncio
import json

import pytest

from backend.src.voice_gateway.agents.base import AgentReply
from backend.src.voice_gateway.knowledge.retrieval import VaultRetrieval
from backend.src.voice_gateway.knowledge.store import KnowledgeStore
from backend.src.voice_gateway.test_text_turns import FakeAgent, make_request
from backend.src.voice_gateway.text_turns import TextTurnProcessor


@pytest.mark.parametrize("outcome", ["found", "mutation", "error", "unchanged", "bad_citation"])
def test_query_retry_is_bounded_and_read_only(tmp_path, monkeypatch, outcome):
    calls = []
    quote = "Окончательно решили использовать локальный сервер."

    def search(self, question, prior=None, *, expanded=False):
        calls.append(expanded)
        pages = []
        if expanded and outcome != "unchanged":
            pages = [dict(path="decision.md", title="Решение", sha256="hash",
                          link="decision", content=quote, quotes=[dict(id="q1", quote=quote)])]
        return dict(retrieved_pages=pages, search=dict(coverage="bounded_local_scan"))

    monkeypatch.setattr(VaultRetrieval, "search", search)

    class Agent(FakeAgent):
        async def complete(self, request):
            self.requests.append(request)
            note = dict(create=False, knowledge=dict(operation="query"))
            if len(self.requests) == 1:
                return AgentReply("Не нашла", note, "thread", "model", "test",
                                  answer=dict(status="not_found", citations=[]))
            if outcome == "error":
                raise RuntimeError("offline")
            if outcome == "mutation":
                note = dict(create=True, knowledge=dict(operation="capture"))
            return AgentReply("Выбрали локальный сервер", note, "thread", "model", "test",
                              answer=dict(status="found", citations=[
                                  dict(ref="missing" if outcome == "bad_citation" else "q1")]))

    async def scenario():
        vault = tmp_path / "vault"
        vault.mkdir()
        agent = Agent()
        processor = TextTurnProcessor(agent, knowledge=KnowledgeStore(vault, tmp_path / "state"))
        archive = tmp_path / "archive"
        request = make_request(text="Что решили?", archive_dir=archive)
        result = await processor.process(request)
        assert result.answer["status"] == ("found" if outcome == "found" else "not_found")
        assert result.receipt["operation"] == "query"
        assert not list(vault.rglob("*.md"))
        assert calls == [False, True]
        assert len(agent.requests) == (1 if outcome == "unchanged" else 2)
        if outcome != "unchanged":
            assert agent.requests[1].request_id != request.request_id
            assert agent.requests[1].transcript == request.transcript
        assert len(agent.recorded) == 1
        context = json.loads((archive / "knowledge-context.json").read_text())
        assert bool(context["retrieved_pages"]) == (outcome == "found")
        repeated = await processor.process(request)
        assert repeated.answer == result.answer
        assert calls == [False, True]
        assert len(agent.requests) == (1 if outcome == "unchanged" else 2)

    asyncio.run(scenario())


def test_expanded_search_finds_ninth_source_through_session_cache(tmp_path):
    import httpx

    from backend.src.voice_gateway.agents.openai_client import OpenAICompatibleAgentClient
    from backend.src.voice_gateway.agents.sessions import AgentSessionStore
    from backend.src.voice_gateway.agents.test_openai_client import make_config, response

    vault = tmp_path / "vault"
    vault.mkdir()
    for i in range(9):
        detail = "Код маяка 714." if i == 8 else "Код маяка неизвестен."
        (vault / f"Маяк-{i}.md").write_text(detail)
    calls = []

    async def handler(request):
        message = json.loads(request.content)["messages"][-1]
        context = json.loads(message["content"])["knowledge_context"]
        pages = context["retrieved_pages"]
        calls.append([page["path"] for page in pages])
        refs = [{"ref": q["id"]} for page in pages for q in page["quotes"] if "714" in q["quote"]]
        payload = dict(reply="714" if refs else "Нет данных",
                       note=dict(create=False, knowledge=dict(operation="query", pages=[])),
                       answer=dict(status="found" if refs else "not_found", citations=refs))
        return httpx.Response(200, json=response(json.dumps(payload)))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            agent = OpenAICompatibleAgentClient(make_config(), "rules", client=http,
                                               sessions=AgentSessionStore(tmp_path / "llm.sqlite"))
            processor = TextTurnProcessor(agent, knowledge=KnowledgeStore(vault, tmp_path / "state"))
            request = make_request(text="Какой код маяка?", archive_dir=tmp_path / "archive")
            first = await processor.process(request)
            second = await processor.process(request)
            assert len(calls) == 2 and max(map(len, calls)) <= 8
            assert "Маяк-8.md" not in calls[0] and "Маяк-8.md" in calls[1]
            assert first.answer == second.answer
            assert first.answer["citations"][0]["quote"] == "Код маяка 714."
            assert first.reply == "714"

    asyncio.run(run())
