from pathlib import Path

from .memory import run_audit


def test_audit_measures_synthetic_corpus(tmp_path):
    result = run_audit(tmp_path)
    assert result["documents"] == 46
    assert result["conflicts"]["expected"] == 5
    assert result["conflicts"]["true_positive"] + result["conflicts"]["false_negative"] == 5
    assert result["conflicts"]["precision"] <= 1
    deeper = result["deeper_conflicts"]
    assert deeper["document_pairs"] == 1035
    assert deeper["fragment_pairs"] == 9315
    assert deeper["true_positive"] == 5
    assert deeper["false_negative"] == 0
    assert deeper["false_positive"] == 2
    assert deeper["precision"] == 5 / 7
    assert deeper["recall"] == 1
    assert len(deeper["initial_misses"]) == 2
    assert all(item["deep_signals"] == ["different_setting"] for item in deeper["initial_misses"])
    assert result["retrieval"]["probes"] >= 5
    assert result["citations"]["checked"] > 0
    assert result["citations"]["exact"] == result["citations"]["checked"]
    assert result["citations"]["fabricated_rejected"]
    assert result["stale"]["excluded_after_change"]
    assert result["review"]["manual_survives_sync"]
    assert result["metric_definitions"]
    assert len(list((tmp_path / "vault").rglob("*.md"))) == 46


def test_existing_vault_is_never_used(tmp_path):
    import pytest
    vault = tmp_path / "vault"
    vault.mkdir()
    with pytest.raises(FileExistsError):
        run_audit(tmp_path)
    assert not list(vault.iterdir())
