from .knowledge.audit_budget import Budget
from .realtime_bridge import response_cost


def test_cache_audio_text_and_rounding():
    usage = dict(input_tokens=120, output_tokens=20,
                 input_token_details=dict(text_tokens=100, audio_tokens=20, cached_tokens=51,
                                          cached_tokens_details=dict(text_tokens=50, audio_tokens=1)),
                 output_token_details=dict(text_tokens=5, audio_tokens=15))
    assert response_cost(usage) == 50*4 + 19*32 + 21 + 5*24 + 15*64
    usage['input_token_details']['cached_tokens_details']['audio_tokens'] = 300
    assert response_cost(usage) == 100*4 + 20*32 + 5*24 + 15*64


def test_unknown_charges_do_not_create_spending_room(tmp_path):
    vault = tmp_path / 'vault'
    vault.mkdir()
    with Budget(vault, tmp_path / 'ledger', 100, None) as b:
        b.db.execute('INSERT INTO charges(reserved) VALUES(30)')
        rid, _ = b.reserve(60)
        snap = b.snapshot()
        assert snap['active_micro_usd'] == 60 and snap['unconfirmed_micro_usd'] == 30
        assert snap['remaining_micro_usd'] == 10
    with Budget(vault, tmp_path / 'ledger', 100, None) as b:
        assert b.snapshot()['unconfirmed_micro_usd'] == 90
        assert b.reserve(11)[0] is None
        b.settle(rid, 5)
        assert b.snapshot()['unconfirmed_micro_usd'] == 30
        assert b.snapshot()['remaining_micro_usd'] == 65


def test_reconciliation_record_survives_close_without_content(tmp_path):
    vault = tmp_path / 'vault'
    vault.mkdir()
    with Budget(vault, tmp_path / 'ledger', 100, None) as b:
        b.source = "realtime_answer"
        rid, _ = b.reserve(30)
        b.settle(rid, 12)
    with Budget(vault, tmp_path / 'ledger', 100, None) as b:
        assert b.db.execute("SELECT source,started>0,owner IS NULL FROM charge_activity WHERE id=?",
                            (rid,)).fetchone() == ("realtime_answer", 1, 1)
