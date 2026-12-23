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
