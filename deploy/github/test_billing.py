import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("billing", Path(__file__).with_name("billing.py"))
billing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(billing)


def test_scoped_report_and_paging():
    def read(path, query):
        if path.endswith("api_keys"):
            return {"data": [{"redacted_value": "sk-test...1234", "id": "key"}]}
        assert query["project_ids"] == ["proj"]
        if "page" not in query:
            return {"data": [], "has_more": True, "next_page": "two"}
        assert query["page"] == "two"
        rows = [dict(project_id=p, api_key_id="key", num_model_requests=3,
                     amount={"value": 2, "currency": "usd"}, secret="never") for p in ["proj", "other"]]
        return {"data": [{"start_time": 10, "results": rows}]}

    report = billing.collect(read, "proj", "sk-testabc1234", 1, 100)
    assert report["matched"]
    assert len(report["costs"]) == 1 and report["costs"][0]["ours"]
    assert report["usage"][0]["num_model_requests"] == 3
    assert "never" not in str(report) and "1234" not in str(report)


def test_no_guessing_or_silent_zero():
    def read(path, query):
        if path.endswith("api_keys"):
            return {"data": [{"redacted_value": "sk-test...1234", "id": i} for i in ("a", "b")]}
        raise billing.Unavailable(403)

    report = billing.collect(read, "proj", "sk-testabc1234", 1, 100)
    assert not report["matched"]
    assert report["errors"]["costs"] == 403
    assert "costs" not in report


def test_usage_tier_preserves_key_scope_and_falls_back():
    def read(path, query):
        if path.endswith("api_keys"):
            return {"data": []}
        if path.endswith("costs"):
            assert "service_tier" not in query["group_by"]
            return {"data": []}
        assert query["group_by"][:3] == ["project_id", "api_key_id", "model"]
        item = {"project_id": "proj"}
        if "service_tier" in query["group_by"]:
            if reject:
                raise billing.Unavailable(400)
            item["service_tier"] = "example"
        return {"data": [{"start_time": 10, "results": [item]}]}

    for reject in (False, True):
        report = billing.collect(read, "proj", "unused", 1, 100)
        assert ("service_tier" in report["usage_groups"]) == (not reject)
        assert report["usage"][0].get("service_tier") == (None if reject else "example")
