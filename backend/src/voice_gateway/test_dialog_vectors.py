from contextlib import nullcontext
import json
import httpx
from .dialog_vectors import DIM, DialogVectors


class Ledger:
    def __init__(self):
        self.charges = []

    def reserve(self, amount):
        self.charges.append([amount, None])
        return len(self.charges), None

    def settle(self, i, cost):
        self.charges[i-1][1] = cost


def test_cache_delete_edit_and_meter():
    seen = []
    ledger = Ledger()

    def embed(req):
        inputs = json.loads(req.content)["input"]
        seen.append(inputs)
        data = [{"index": i, "embedding": [1., *([0.]*(DIM-1))]} for i in range(len(inputs))]
        return httpx.Response(200, json=dict(data=data[::-1], usage={"prompt_tokens": 2}))

    rank = DialogVectors("synthetic", transport=httpx.MockTransport(embed), ledger=lambda _: nullcontext(ledger))
    assert rank("q", {"a": [(0, "one")], "b": [(0, "two")]})["a"] == (1, 0)
    assert list(rank("q2", {"a": [(0, "one")]})) == ["a"]
    assert rank("q3", {"a": [(30, "changed")]})["a"] == (1, 30)
    assert seen == [["q", "one", "two"], ["q2"], ["q3", "changed"]]
    assert all(0 < actual <= reserve for reserve, actual in ledger.charges)


def test_failed_connection_refunds_and_backs_off():
    ledger = Ledger()
    def offline(req):
        raise httpx.ConnectError("unavailable")
    rank = DialogVectors("fake", transport=httpx.MockTransport(offline), ledger=lambda _: nullcontext(ledger))
    for _ in range(2):
        assert rank("query", {"a": [(0, "data")]}) == {}
    assert ledger.charges == [[1, 0]]
