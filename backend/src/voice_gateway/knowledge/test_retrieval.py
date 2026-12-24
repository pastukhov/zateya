from pathlib import Path

from .retrieval import VaultRetrieval


def write(root, path, text):
    target=root/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_text(text);return target


def test_manual_alias_russian_forms_and_long_note_passage(tmp_path):
    write(tmp_path,'Личное/Отпуск.md','---\ntitle: Январская поездка\naliases: [Раджа-Ампат, Raja Ampat]\n---\n'+
          'Нерелевантный вводный текст.\n'*600+'\nДайвинг на Раджа-Ампате: дорогие лодки, состояние моря не выяснено.\n')
    result=VaultRetrieval(tmp_path).search('Что известно о дайвинге на Раджа Ампате?')
    assert result['retrieved_pages'][0]['path']=='Личное/Отпуск.md'
    assert 'дорогие лодки' in result['retrieved_pages'][0]['content']
    assert result['search']['coverage'] == 'bounded_local_scan'
    assert 'pages' not in result


def test_comparison_followup_and_topic_switch(tmp_path):
    write(tmp_path,'Раджа.md','# Раджа Ампат\nДайвинг: лодка ещё не выбрана.')
    write(tmp_path,'Юньнань.md','# Юньнань\nПоездка в январе; дайвинг не планируется.')
    write(tmp_path,'Прошивка.md','# Прошивка\nИсправление микрофона.')
    reader=VaultRetrieval(tmp_path)
    initial=reader.search('Сравни Раджа Ампат и Юньнань в январе')
    assert {p['path'] for p in initial['retrieved_pages']} >= {'Раджа.md','Юньнань.md'}
    prior={'question':'Сравни Раджа Ампат и Юньнань в январе','paths':['Раджа.md','Юньнань.md']}
    follow=reader.search('А какой из них лучше для дайвинга?',prior)
    assert {'Раджа.md','Юньнань.md'} <= {p['path'] for p in follow['retrieved_pages']}
    switched=reader.search('Что с прошивкой микрофона?',prior)
    assert switched['retrieved_pages'][0]['path']=='Прошивка.md'
    assert not reader.search('Галактические ксеноморфы')['retrieved_pages']
    (tmp_path/'Раджа.md').unlink()
    assert 'Раджа.md' not in {p['path'] for p in reader.search('Что там с лодкой?',prior)['retrieved_pages']}


def test_safe_traversal_and_bounds(tmp_path):
    outside=tmp_path.parent/'external-note.md';outside.write_text('Секретные поездки')
    (tmp_path/'link.md').symlink_to(outside)
    (tmp_path/'dirlink').symlink_to(tmp_path.parent,target_is_directory=True)
    for path in ('.obsidian/secret.md','.git/secret.md','.trash/secret.md','attachments/secret.md'):
        write(tmp_path,path,'Поездки и дайвинг')
    (tmp_path/'bad.md').write_bytes(b'\xff\xfe')
    write(tmp_path,'good.md','# Поездки\nДайвинг в январе.')
    result=VaultRetrieval(tmp_path).search('поездками')
    assert [p['path'] for p in result['retrieved_pages']]==['good.md']
    for i in range(6):write(tmp_path,f'путешествие-{i}.md','Поездки дайвинг '+str(i))
    bounded=VaultRetrieval(tmp_path,max_files=2,max_results=1,max_context_chars=100).search('поездки')
    assert bounded['search']['truncated']
    assert len(bounded['retrieved_pages'])<=1
    assert sum(len(p['content']) for p in bounded['retrieved_pages'])<=100


def test_topic_links_supply_adjacent_notes_without_granting_write_context(tmp_path):
    write(tmp_path,'Поездки/Январь.md','# Январский отпуск\nВарианты: [[Раджа]] и [[Юннань]].')
    write(tmp_path,'Поездки/Раджа.md','# Раджа Ампат\nЛодка ещё не выбрана.')
    write(tmp_path,'Поездки/Юннань.md','# Юннань\nПлан изучить горы.')
    result=VaultRetrieval(tmp_path).search('Варианты январского отпуска')
    assert {'Поездки/Январь.md','Поездки/Раджа.md','Поездки/Юннань.md'} <= {p['path'] for p in result['retrieved_pages']}
    assert 'pages' not in result
    for page in result['retrieved_pages']:
        assert len(page['quotes'])<=4
        assert all(q['quote'] in page['content'] for q in page['quotes'])


def test_category_decision_followup_and_switch(tmp_path):
    route='**Север → Центр → Юг**'
    write(tmp_path,'wiki/concepts/alpha.md',
          '# Сводка\n## Основной маршрут\n\n'+route+'\n\nРешение принято.\n'
          '## Вариант\n\n**Запад → Восток**\n')
    write(tmp_path,'draft.md','---\ntitle: Экспедиция в Патагонию\ncategory: ["wiki/concepts/alpha"]\n---\n'
          'Маршрут экспедиции в Патагонию. Города и острова.')
    write(tmp_path,'other.md','# Патагония\nЭкспедиция и города. Маршрут возможен.\n')
    write(tmp_path,'repair.md','# Ремонт двигателя\nВыбран новый насос.')
    reader=VaultRetrieval(tmp_path)
    question='Какой маршрут экспедиции в Патогонию я запланировал?'
    initial=reader.search(question)
    prior={'question':question,'paths':[p['path'] for p in initial['retrieved_pages']]}
    follow=reader.search('В какой последовательности мы обрещим города и острова?',prior)
    for result in (initial,follow):
        first=result['retrieved_pages'][0]
        assert first['path']=='wiki/concepts/alpha.md'
        assert first['quotes'][0]['quote']==route
    assert reader.search('Какой насос двигателя выбрали?',prior)['retrieved_pages'][0]['path']=='repair.md'


def test_expanded_search_adds_lower_ranked_evidence(tmp_path):
    for i in range(14):
        write(tmp_path,f'item-{i:02}.md','# Проект\nОписание проекта.')
    reader=VaultRetrieval(tmp_path)
    initial=reader.search('Проект')
    expanded=reader.search('Проект',expanded=True)
    assert len(expanded['retrieved_pages'])<=8
    assert {p['path'] for p in expanded['retrieved_pages']} - {p['path'] for p in initial['retrieved_pages']}


def test_explicit_decision_beats_identically_named_drafts(tmp_path):
    for i in range(10):
        write(tmp_path, f'draft-{i}.md', '---\nstatus: draft\n---\n# Проект Маяк\nОбсуждался понедельник.')
    write(tmp_path, 'z.md', '---\nstatus: approved\n---\n# Проект Маяк\n## Принятое решение\nВстреча в пятницу.')
    pages = VaultRetrieval(tmp_path).search('Что решили по проекту Маяк?')['retrieved_pages']
    assert pages[0]['path'] == 'z.md'
    assert any(q['quote'] == 'Встреча в пятницу.' for q in pages[0]['quotes'])


def test_asr_correction_requires_unique_nearby_title(tmp_path):
    write(tmp_path, 'one.md', '# Патагония\nЭкспедиция.')
    reader = VaultRetrieval(tmp_path)
    assert reader.search('Патогония')['retrieved_pages'][0]['path'] == 'one.md'
    write(tmp_path, 'two.md', '# Патегония\nПлан.')
    assert not reader.search('Патогония')['retrieved_pages']


def test_realtime_search_excludes_opted_out_sources_even_via_links(tmp_path):
    write(tmp_path,'open.md','# Маяк\n[[closed]] и [[offline]]')
    for path, flag in [('closed', 'private: true'), ('offline', 'ai_review: false'),
                       ('broken', 'private: [true')]:
        write(tmp_path,path+'.md','---\n'+flag+'\n---\n# Маяк\nСекрет.')
    result = VaultRetrieval(tmp_path, respect_ai_review=True).search('Маяк')
    assert {page['path'] for page in result['retrieved_pages']} == {'open.md', 'closed.md'}
