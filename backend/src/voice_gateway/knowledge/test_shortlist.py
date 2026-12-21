import json
from pathlib import Path

import pytest

from . import worker, worker_analysis
from .audit_fixtures import DATASETS


@pytest.mark.parametrize('name', ['workshop', 'fieldwork', 'control'])
def test_five_slot_comparison(tmp_path, name):
    vault, state = tmp_path / 'vault', tmp_path / 'state'
    folder = vault / 'Затея/ideas'
    folder.mkdir(parents=True)
    state.mkdir()
    dataset = DATASETS[name]
    for path, text in dataset['notes'].items():
        (folder / path).write_text(text)
    for _ in range(3):
        if not worker_analysis.process(vault, state)['pending']:
            break
    report = worker_analysis.shortlist(vault, state)
    assert report['pending'] == report['skipped'] == 0
    assert report['examined'] <= 100
    hits = set()
    for item in report['candidates']:
        assert item['signals']
        paths = []
        for side in ('left', 'right'):
            page = item[side]
            path = Path(page['path']).name
            assert page['quote'] in dataset['notes'][path]
            paths.append(path)
        hits.add(frozenset(paths))
    assert hits == {frozenset(pair) for pair in dataset['conflicts']}


def test_cli_counts_dedup_and_stale_sources(tmp_path, capsys):
    vault, state = tmp_path / 'vault', tmp_path / 'state'
    folder = vault / 'Затея/ideas'
    folder.mkdir(parents=True)
    state.mkdir()
    data = DATASETS['workshop']
    a, b = data['conflicts'][0]
    for name, key in [('first', a), ('copy', a), ('second', b)]:
        (folder / f'{name}.md').write_text(data['notes'][key])
    worker_analysis.process(vault, state)
    args = ['shortlist', '--vault', str(vault), '--state', str(state)]
    assert worker.main(args + ['--counts-only']) == 0
    counts = json.loads(capsys.readouterr().out)
    assert set(counts) == {'examined', 'eligible', 'returned', 'skipped', 'pending', 'truncated'}
    assert counts['returned'] == counts['eligible'] == 1
    assert all(type(v) in (bool, int) for v in counts.values())
    (folder / 'second.md').write_text('Новая редакция')
    assert worker.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['candidates'] == [] and report['skipped'] == 2 and report['truncated']


@pytest.mark.parametrize('left,right,expected', [
    ('таймаут: 5 с', 'таймаут: 15 секунд', True),
    ('таймаут: 5,0 с', 'таймаут: 5 секунд', False),
    ('таймаут: 5 с', 'таймаут: 5000 мс', False),
    ('порт: 7070', 'порт: 8080', True),
    ('порт: 7070', 'порт: 7070', False),
    ('тестовый порт: 7070', 'рабочий порт: 8080', False),
    ('VOICE_BIND_PORT=7070', 'VOICE_BIND_PORT=8080', True),
    ('частота: 44,1 кГц', 'частота: 48 кГц', True),
    ('частота: 44,1 кГц', 'частота: 44100 Гц', False),
    ('напряжение: 5 В', 'напряжение: 5–9 В', False),
])
def test_device_notes(left, right, expected):
    from .priority import signals
    prefix = 'Шлюз записи диктофона. '
    assert ('different_setting' in signals(prefix + left, prefix + right)) == expected


def test_settings_below_shared_heading(tmp_path):
    vault, state = tmp_path / 'vault', tmp_path / 'state'
    folder = vault / 'Затея/ideas'
    folder.mkdir(parents=True)
    state.mkdir()
    for port in (8080, 7070):
        (folder / f'{port}.md').write_text(f'# Настройки шлюза диктофона\n\nПорт: {port}.')
    worker_analysis.process(vault, state)
    pair, = worker_analysis.shortlist(vault, state)['candidates']
    assert pair['signals'] == ['different_setting']
    for side in ('left', 'right'):
        page = pair[side]
        assert page['quote'] in (vault / page['path']).read_text()
