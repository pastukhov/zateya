import sqlite3

from .model_usage import ModelUsage


def test_usage_counts_tokens_seconds_and_missing_data(tmp_path):
    path = tmp_path / "model-usage.sqlite"
    stats = ModelUsage(path)
    stats.record("speech", "audio", dict(input_tokens=120, output_tokens=20,
                 input_token_details=dict(audio_tokens=20, cached_tokens=51),
                 output_token_details=dict(audio_tokens=15), text="private"))
    stats.record("speech", "audio", None)
    stats.record("live", "live", {"seconds": 2.5})
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT responses,unknown,input_tokens,cached_tokens,output_tokens,"
                          "input_audio_tokens,output_audio_tokens FROM usage WHERE source='speech'").fetchone() == (
                              2, 1, 120, 51, 20, 20, 15)
        assert db.execute("SELECT seconds FROM usage WHERE model='live'").fetchone() == (2.5,)
    assert b"private" not in path.read_bytes()


def test_statistics_are_optional_and_reject_symlinks(tmp_path):
    path = tmp_path / "stats"
    path.symlink_to(tmp_path / "other")
    ModelUsage(path).record("live", "live", {"seconds": 15})
    assert not (tmp_path / "other").exists()
    ModelUsage(tmp_path / "missing" / "stats").record("speech", "audio", {})


def test_report_is_read_only_and_groups_sources_per_model(tmp_path):
    path = tmp_path / "model-usage.sqlite"
    stats = ModelUsage(path)
    assert stats.rows() == [] and not path.exists()
    stats.record("knowledge", "mini", {"input_tokens": 40, "output_tokens": 8,
                                      "input_tokens_details": {"cached_tokens": 20}})
    stats.record("knowledge", "mini", {"input_tokens": 10, "output_tokens": 1})
    stats.record("embeddings", "embedding", {"prompt_tokens": 7})
    embed, audit = stats.rows()
    assert embed["input_tokens"] == 7 and embed["unknown"] == 0
    assert audit["responses"] == 2 and audit["input_tokens"] == 50
    assert audit["output_tokens"] == 9 and audit["cached_tokens"] == 20


def test_parallel_writers_share_daily_counters(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path / "model-usage.sqlite"

    def record(_):
        ModelUsage(path).record("knowledge", "mini", {"input_tokens": 2, "output_tokens": 1})

    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(record, range(50)))
    row, = ModelUsage(path).rows()
    assert row["responses"] == 50 and row["input_tokens"] == 100
