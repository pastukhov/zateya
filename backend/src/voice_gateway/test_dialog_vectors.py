from unittest.mock import Mock
import json
import httpx
from .dialog_vectors import DIM, DialogVectors


def test_cache_delete_edit_and_meter():
    seen = []
    stats = Mock()

    def embed(req):
        inputs = json.loads(req.content)["input"]
        seen.append(inputs)
        data = [{"index": i, "embedding": [1., *([0.]*(DIM-1))]} for i in range(len(inputs))]
        return httpx.Response(200, json=dict(data=data[::-1], usage={"prompt_tokens": 2}))

    rank = DialogVectors("synthetic", transport=httpx.MockTransport(embed), stats=stats)
    assert rank("q", {"a": [(0, "one")], "b": [(0, "two")]})["a"] == (1, 0)
    assert list(rank("q2", {"a": [(0, "one")]})) == ["a"]
    assert rank("q3", {"a": [(30, "changed")]})["a"] == (1, 30)
    assert seen == [["q", "one", "two"], ["q2"], ["q3", "changed"]]
    assert stats.record.call_count == 3
    assert stats.record.call_args.args[-1] == {"prompt_tokens": 2}


def test_failed_connection_backs_off():
    stats = Mock()
    def offline(req):
        raise httpx.ConnectError("unavailable")
    rank = DialogVectors("fake", transport=httpx.MockTransport(offline), stats=stats)
    for _ in range(2):
        assert rank("query", {"a": [(0, "data")]}) == {}
    stats.record.assert_not_called()


def test_context_and_safe_selection(tmp_path):
    from .dialog_search import dialog_search
    for name in ('one', 'two', 'hidden'):
        (tmp_path / (name+'.md')).write_text(
            ('---\nai_review: false\n---\n' if name == 'hidden' else '') +
            'Маяк у моря. Как там включают фонарь? ' + name)
    class Ranker:
        indexed = True
        def rank(self, query, docs):
            self.query = query
            return {}, {}
        def choose(self, question, previous, pages):
            self.paths = [p['path'] for p in pages]
            assert 'hidden.md' not in self.paths
            return 2
    ranker = Ranker()
    prior = dict(question='Где маяк?', paths=[])
    result = dialog_search(tmp_path, 'Как там включают фонарь?', prior, semantic=ranker)
    assert 'маяк' in ranker.query
    assert result['retrieved_pages'][0]['path'] == ranker.paths[1]
    dialog_search(tmp_path, 'Как устроен Docker?', prior, semantic=ranker)
    assert 'маяк' not in ranker.query


def test_choose_accepts_only_existing_source_numbers():
    stats = Mock()
    pages = [dict(title=name, path=name, quotes=[], content='text') for name in ('a','b')]
    answers = iter([2, 0, -1, 3, True, '2'])
    def respond(request):
        assert json.loads(request.content)['store'] is False
        return httpx.Response(200, json=dict(status='completed', usage={'input_tokens':42},
            output=[dict(type='message', content=[dict(type='output_text',
                text=json.dumps({'id':next(answers)}))])]))
    service = DialogVectors('fake', transport=httpx.MockTransport(respond), stats=stats)
    assert [service.choose('q','',pages) for _ in range(6)] == [2,0,0,0,0,0]
    assert stats.record.call_count == 6
    def timeout(request):
        raise httpx.ReadTimeout('unavailable')
    offline = DialogVectors('fake', transport=httpx.MockTransport(timeout), stats=stats)
    assert offline.choose('q','',pages) == 0


def test_unavailable_ranking_preserves_all_original_evidence(tmp_path):
    from .dialog_search import dialog_search

    class Offline(DialogVectors):
        indexed = True
        def rank(self, query, docs):
            return {}, {}

    def unavailable(request):
        assert 'excluded' not in request.content.decode()
        return httpx.Response(503)

    for name in ('red', 'green', 'excluded'):
        prefix = '---\nai_review: false\n---\n' if name == 'excluded' else ''
        (tmp_path / (name+'.md')).write_text(prefix + 'Свет маяка ' + name)
    baseline = dialog_search(tmp_path, 'Какой свет у маяка?')
    assert len(baseline['retrieved_pages']) == 2
    provider = Mock(side_effect=unavailable)
    ranker = Offline('fake', transport=httpx.MockTransport(provider))
    assert dialog_search(tmp_path, 'Какой свет у маяка?', semantic=ranker) == baseline
    provider.assert_called_once()
