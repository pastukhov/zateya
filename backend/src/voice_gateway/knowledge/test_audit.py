import hashlib
import json
import os
import subprocess
import sys

import pytest

from . import audit as audit_module
from .audit import audit, main, verify_pair_hashes


def write(vault, path, text):
    target = vault / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding='utf-8')
    return target


def snapshot(vault):
    return {
        str(path.relative_to(vault)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in vault.rglob('*') if path.is_file()
    }


def pairs(report):
    return {frozenset(page['path'] for page in pair) for pair in report['candidates']}


def test_cli_finds_five_candidates_in_46_notes(tmp_path):
    vault = tmp_path / 'Хранилище'
    data = [
        ('n17.md', '---\ntitle: Ремонт редуктора\naliases: [Нептун]\n---\nСтоимость замены шестерён 15000 рублей.'),
        ('n04.md', '# Нептун\nЦена редуктора после согласования составила 18000 рублей.'),
        ('n23.md', '# Поездка в Инсбрук\nВылет в Австрию 11 января.'),
        ('n13.md', '# Билеты\nДень вылета в Инсбрук — 15 января. [[n23]]'),
        ('n31.md', '# Выставка керамики\nМесто проведения: Ростов.'),
        ('n07.md', '# Галерея\nВыставка керамики пройдёт в Суздале.'),
        ('n35.md', '# Резервный аккумулятор\nРешение о покупке литиевой батареи утверждено.'),
        ('n02.md', '# Литиевая батарея\nОтказались покупать резервный аккумулятор, решение окончательное.'),
        ('n29.md', '# Сервис Меркурий\nРазрешено публиковать фотографии пользователей.'),
        ('n10.md', '# Политика приватности\nВ сервисе Меркурий публикация фотографий пользователей запрещена.'),
        ('n45.md', '# Поездка в Инсбрук\n2024: вылет в Австрию 3 февраля.'),
        ('n16.md', '# Поездка в Инсбрук\n2025: вылет в Австрию 28 марта.'),
    ]
    fillers = [
        'тюльпаны', 'картофель', 'воробьи', 'стрекоза', 'хроматография', 'ипотека', 'самовар',
        'рефрактор', 'напёрсток', 'каламбур', 'уравнение', 'перепёлка', 'ископаемые',
        'кузнечик', 'урожай', 'кулинария', 'решето', 'желудь', 'мимоза', 'кабель',
        'шаль', 'речник', 'меридиан', 'чугун', 'вальс', 'термометр', 'катализатор',
        'графит', 'вокзал', 'оригами', 'цимбалы', 'орбита', 'блендер', 'эхолот',
    ]
    data += [(f'other-{i:02}.md', f'# {word}\n{word} в работе.') for i, word in enumerate(fillers)]
    assert len(data) == 46
    for name, body in reversed(data):
        write(vault, 'ideas/' + name, body)
    before = snapshot(vault)
    result = subprocess.run(
        [sys.executable, '-m', 'backend.src.voice_gateway.knowledge.audit',
         str(vault), '--scope', 'ideas', '--max-pairs', '20'],
        check=True, capture_output=True, text=True,
    )
    report = json.loads(result.stdout)
    expected_pairs = {
        frozenset('ideas/' + name for name, _ in data[i:i+2])
        for i in range(0, 10, 2)
    }
    assert expected_pairs <= pairs(report)
    assert 'confirmed' not in report and 'conflicts' not in report
    assert report['coverage']['read_files'] == 46
    assert report['coverage']['possible_pairs'] == 1035
    assert len(report['candidates']) <= 20
    assert len(pairs(report)) == len(report['candidates'])
    for pair in report['candidates']:
        assert len(pair) == 2
        for page in pair:
            raw = before[page['path']][0]
            assert page['content'] in raw.decode()
            assert page['sha256'] == hashlib.sha256(raw).hexdigest()
            assert page['title']
            assert page['link'].startswith('obsidian://open?vault=')
    assert snapshot(vault) == before
    assert report == audit(vault, 'ideas')


def test_scope_and_symlinks_are_excluded(tmp_path):
    vault = tmp_path / 'vault'
    write(vault, 'outside/secret.md', 'secrettopic')
    write(vault, 'allowed/a.md', '# testtopic\n[[outside/secret]]')
    write(vault, 'allowed/b.md', '# testtopic')
    write(vault, 'allowed/.hidden/secret.md', 'secrettopic testtopic')
    write(vault, 'allowed/attachments/secret.md', 'secrettopic testtopic')
    write(vault, 'allowed/.hidden.md', 'secrettopic testtopic')
    (vault / 'allowed/leak.md').symlink_to(vault / 'outside/secret.md')
    (vault / 'allowed/intermediate').symlink_to(vault / 'outside', target_is_directory=True)
    os.mkfifo(vault / 'allowed/pipe.md')
    report = audit(vault, 'allowed')
    assert pairs(report) == {frozenset(('allowed/a.md', 'allowed/b.md'))}
    assert report['coverage']['read_files'] == 2
    assert report['coverage']['skipped_files'] >= 3
    assert report['coverage']['truncated']
    assert 'secrettopic' not in json.dumps(report)
    for scope in ('', '.', '..', 'allowed/../outside', '/allowed', 'allowed/.hidden',
                  'allowed/attachments', 'allowed/intermediate', 'allowed/a.md'):
        with pytest.raises(ValueError):
            audit(vault, scope)
    (tmp_path / 'alias').symlink_to(vault, target_is_directory=True)
    with pytest.raises(ValueError):
        audit(tmp_path / 'alias', 'allowed')


def test_limits_and_incomplete_coverage_even_with_zero_pairs(tmp_path):
    write(tmp_path, 'ideas/a.md', 'unique')
    (tmp_path / 'ideas/bad.md').write_bytes(b'\xff')
    write(tmp_path, 'ideas/oversized.md', 'word ' * 100)
    write(tmp_path, 'ideas/sub/deep.md', 'unique')
    report = audit(tmp_path, 'ideas', max_file_bytes=20, max_depth=1)
    assert report['candidates'] == []
    coverage = report['coverage']
    assert coverage['read_files'] == 1
    assert coverage['skipped_files'] == 2
    assert coverage['truncated']
    assert coverage['returned_pairs'] == 0
    assert audit(tmp_path, 'ideas', max_files=1)['coverage']['truncated']
    assert audit(tmp_path, 'ideas', max_total_bytes=4)['coverage']['truncated']
    assert audit(tmp_path, 'ideas', max_entries=1)['coverage']['truncated']
    for parameter in ('max_files', 'max_file_bytes', 'max_total_bytes', 'max_depth',
                      'max_entries', 'max_pairs', 'max_excerpt_chars'):
        with pytest.raises(ValueError):
            audit(tmp_path, 'ideas', **{parameter: 0})


def test_repeatability_unique_pairs_excerpt_bounds_and_hash_revalidation(tmp_path):
    for name in ('z', 'a', 'm'):
        write(tmp_path, f'scope/{name}.md', '# Общая тема\n' + 'фон ' * 300 + 'пароль общий')
    report = audit(tmp_path, 'scope', max_pairs=2, max_excerpt_chars=80)
    assert report == audit(tmp_path, 'scope', max_pairs=2, max_excerpt_chars=80)
    assert report['coverage']['possible_pairs'] == 3
    assert report['coverage']['returned_pairs'] == 2
    assert report['coverage']['truncated']
    pair = report['candidates'][0]
    assert all(len(page['content']) <= 80 for page in pair)
    assert verify_pair_hashes(tmp_path, 'scope', pair)
    assert not verify_pair_hashes(tmp_path, 'other', pair)
    assert not verify_pair_hashes(tmp_path, 'scope', [pair[0], pair[0]])
    assert not verify_pair_hashes(tmp_path, 'scope', [pair[0], dict(pair[0], path=pair[0]['path'] + '/')])
    page = pair[0]
    source = tmp_path / page['path']
    old = source.read_bytes()
    source.write_bytes(b'new')
    assert not verify_pair_hashes(tmp_path, 'scope', pair)
    source.unlink()
    outside = tmp_path / 'outside.md'
    outside.write_bytes(old)
    source.symlink_to(outside)
    assert not verify_pair_hashes(tmp_path, 'scope', pair)
    source.unlink()
    assert not verify_pair_hashes(tmp_path, 'scope', pair)


def test_cli_errors(tmp_path, capsys):
    assert main([str(tmp_path), '--scope', '../outside']) != 0
    assert main([str(tmp_path), '--scope', 'scope', '--max-pairs', '0']) != 0
    write(tmp_path, 'scope/a.md', 'text')
    assert main([str(tmp_path), '--scope', 'scope', '--max-pairs', '101']) != 0
    assert not capsys.readouterr().out

def test_malformed_yaml_date_does_not_interrupt_scan(tmp_path):
    write(tmp_path, 'scope/a.md', '---\ncreated: 2026-02-31\n---\n# Общая тема\nПроверка общей темы')
    write(tmp_path, 'scope/b.md', '---\ncreated: 2026-02-28\n---\n# Общая тема')
    assert pairs(audit(tmp_path, 'scope')) == {frozenset(('scope/a.md', 'scope/b.md'))}


def test_byte_budget_accounts_for_changed_file(tmp_path, monkeypatch):
    first = write(tmp_path, 'scope/a.md', 'topic words')
    write(tmp_path, 'scope/b.md', 'topic words')
    real_stat = audit_module.os.stat
    calls = 0

    def replace_before_final_stat(name, *args, **kwargs):
        nonlocal calls
        if name == 'a.md':
            calls += 1
            if calls == 3:
                first.write_text('replacement content', encoding='utf-8')
        return real_stat(name, *args, **kwargs)

    monkeypatch.setattr(audit_module.os, 'stat', replace_before_final_stat)
    report = audit(tmp_path, 'scope', max_total_bytes=len('topic words'))
    assert report['coverage']['bytes_read'] == len('topic words')
    assert report['coverage']['read_files'] == 0
    assert report['coverage']['skip_reasons'] == {'changed_source': 1, 'byte_limit': 1}


def test_frontmatter_is_scoring_metadata_and_never_excerpt_content(tmp_path):
    write(tmp_path, 'scope/a.md', '\ufeff---\r\ntitle: Магнетрон\r\ninternal: secret-marker\r\n---\r\nСрок ремонта 5 дней.')
    write(tmp_path, 'scope/b.md', '---\naliases: [Магнетрон]\n---\nСрок ремонта 8 дней.')
    write(tmp_path, 'scope/metadata-only.md', '---\ntitle: Магнетрон\n---\n  \n')
    write(tmp_path, 'scope/unclosed.md', '---\ntitle: Магнетрон\nprivate: unclosed-secret')
    report = audit(tmp_path, 'scope')
    assert pairs(report) == {frozenset(('scope/a.md', 'scope/b.md'))}
    for page in report['candidates'][0]:
        assert '---' not in page['content']
        assert 'secret-marker' not in page['content']
        assert page['content'].strip()
        assert page['sha256'] == hashlib.sha256((tmp_path / page['path']).read_bytes()).hexdigest()
    assert report['coverage']['skipped_files'] == 2


def test_small_excerpt_is_nonempty_when_only_titles_match(tmp_path):
    for name in ('a.md', 'b.md'):
        write(tmp_path, f'scope/{name}', '---\ntitle: тема\n---\n' + ' ' * 133 + 'x' + ' ' * 133)
    report = audit(tmp_path, 'scope', max_excerpt_chars=1)
    assert len(report['candidates']) == 1
    assert all(page['content'] == 'x' for page in report['candidates'][0])


def test_yaml_surrogate_escapes_do_not_break_cli(tmp_path, capsys):
    write(tmp_path, 'scope/a.md', '---\ntitle: "\\uD800"\n---\nОбщая тема.')
    aliased = write(tmp_path, 'scope/b.md', '---\naliases: ["\\uD800", "Общая тема"]\n---\nОбщая тема.')
    _, aliases, _ = audit_module._metadata('scope/b.md', aliased.read_text(encoding='utf-8'))
    assert aliases == ['Общая тема']
    assert main([str(tmp_path), '--scope', 'scope']) == 0
    report_text = capsys.readouterr().out
    report_text.encode('utf-8')
    report = json.loads(report_text)
    assert pairs(report) == {frozenset(('scope/a.md', 'scope/b.md'))}
    page = next(page for page in report['candidates'][0] if page['path'] == 'scope/a.md')
    assert page['title'] == 'a'


def test_hardlinked_sources_are_excluded_from_scan(tmp_path):
    outside = write(tmp_path, 'outside/secret.md', 'Общая тема secret-marker')
    first = write(tmp_path, 'scope/a.md', 'Общая тема')
    write(tmp_path, 'scope/b.md', 'Общая тема')
    write(tmp_path, 'scope/c.md', 'Общая тема')
    os.link(outside, tmp_path / 'scope/leak.md')
    os.link(first, tmp_path / 'scope/duplicate.md')

    report = audit(tmp_path, 'scope')

    assert pairs(report) == {frozenset(('scope/b.md', 'scope/c.md'))}
    assert report['coverage']['read_files'] == 2
    assert report['coverage']['skip_reasons'] == {'hardlink': 3}
    assert report['coverage']['truncated']
    assert 'secret-marker' not in json.dumps(report)


def test_hardlinked_source_fails_hash_revalidation(tmp_path):
    first = write(tmp_path, 'scope/a.md', 'Общая тема')
    write(tmp_path, 'scope/b.md', 'Общая тема')
    pair = audit(tmp_path, 'scope')['candidates'][0]
    assert verify_pair_hashes(tmp_path, 'scope', pair)

    os.link(first, tmp_path / 'outside.md')

    assert not verify_pair_hashes(tmp_path, 'scope', pair)
