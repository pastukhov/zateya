from .dialog_search import dialog_search
from .knowledge.retrieval import VaultRetrieval


def write(root, path, text):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)


def route_fixture(root):
    # Synthetic fixture: an authoritative route and plausible reversed drafts.
    primary = "Затея/wiki/concepts/route.md"
    write(root, primary,
          "---\nprivate: false\n---\n# План поездки\n"
          + "Описание подготовки и транспорта.\n" * 100
          + "## Основной маршрут\n"
          + "**Хошимин → Пномпень → Сиануквиль → острова → Кампот**\n"
          + "## Другой вариант\nСиануквиль → Кампот → Пномпень\n")
    for number in range(12):
        write(root, f"Затея/ideas/вариант-{number}.md",
              "# Маршрут до Пномпеня\nКампот → Сиануквиль → Пномпень\n")
    write(root, "Затея/wiki/places/sea.md", "# Сиануквиль\nГород на море.")
    write(root, "Устройства/прошивка.md", "# Прошивка микрофона\nВерсия 49.")
    return primary


def prior(question, result):
    return {"question": question, "paths": [page["path"] for page in result["retrieved_pages"]]}


def test_route_to_phnom_penh_uses_primary_direction(tmp_path):
    primary = route_fixture(tmp_path)
    question = "Расскажи маршрут до Пномпеня"
    result = dialog_search(tmp_path, question, None)
    assert result["retrieved_pages"][0]["path"] == primary
    hints = result["dialog_hints"]["sequences"]
    assert hints
    assert hints[0]["path"] == primary
    assert hints[0]["direction"] == "до"
    assert hints[0]["requested_segment"] == ["Хошимин", "Пномпень"]
    assert hints[0]["after"][0] == "Сиануквиль"
    assert all(hint["primary"] for hint in hints)


def test_destination_followup_with_asr_variant_and_topic_switch(tmp_path):
    primary = route_fixture(tmp_path)
    question = "Расскажи маршрут до Пномпеня"
    context = prior(question, dialog_search(tmp_path, question))
    for destination in ("Сиануквиль", "Сянаквиль"):
        result = dialog_search(tmp_path, f"Расскажи про {destination}", context)
        hints = result["dialog_hints"]
        assert not hints["used_prior_search"]
        assert hints["resolved_term"] == "Сиануквиль"
        assert any(p["title"] == "Сиануквиль" for p in result["retrieved_pages"])
        assert not hints["sequences"]
        assert result["retrieved_pages"][0]["title"] == "Сиануквиль"

    switched = dialog_search(tmp_path, "Что с прошивкой микрофона?", context)
    assert not switched["dialog_hints"]["used_prior_search"]
    assert switched["retrieved_pages"][0]["path"] == "Устройства/прошивка.md"


def test_route_after_boundary_and_missing_private_history(tmp_path):
    primary = route_fixture(tmp_path)
    question = "Расскажи маршрут до Пномпеня"
    context = prior(question, dialog_search(tmp_path, question))
    result = dialog_search(tmp_path, "Маршрут после Пномпеня", context)
    hint = result["dialog_hints"]["sequences"][0]
    assert hint["direction"] == "после"
    assert hint["requested_segment"] == ["Сиануквиль", "острова", "Кампот"]

    secret = "Затея/wiki/secret.md"
    write(tmp_path, secret, "---\nai_review: false\n---\n# Тайна\nАльфа → Секретон → Бета")
    hidden = dialog_search(tmp_path, "Расскажи про Секретон",
                          {"question": "Тайный маршрут", "paths": [secret]})
    assert not hidden["dialog_hints"]["used_prior_search"]
    assert secret not in {page["path"] for page in hidden["retrieved_pages"]}
    assert hidden["dialog_hints"]["resolved_term"] is None


def test_managed_knowledge_is_scanned_before_unrelated_folders(tmp_path):
    write(tmp_path, "root-note.md", "# Маршрут до Пномпеня\nНе тот маршрут.")
    write(tmp_path, "А/other.md", "# Маршрут до Пномпеня\nОбратный вариант.")
    write(tmp_path, "Затея/ideas/a.md", "# Маршрут до Пномпеня\nОбратный вариант.")
    write(tmp_path, "Затея/wiki/concepts/primary.md",
          "# Поездка\n## Основной маршрут\n**Хошимин → Пномпень → Сиануквиль**")
    result = VaultRetrieval(tmp_path, respect_ai_review=True, prioritize_zateya=True,
                            max_files=1).search("Основной маршрут до Пномпеня")
    assert result["retrieved_pages"][0]["path"] == "Затея/wiki/concepts/primary.md"


def test_new_subject_followup_and_return(tmp_path):
    primary = route_fixture(tmp_path)
    write(tmp_path, "host.md", "---\naliases: [Домашний сервер]\n---\n# Узел\nТребуется заменить вентилятор.")
    first = prior("Маршрут до Пномпеня", dialog_search(tmp_path, "Маршрут до Пномпеня"))
    host = dialog_search(tmp_path, "Домашний сервер", first)
    assert host["retrieved_pages"][0]["path"] == "host.md"
    assert primary not in [p["path"] for p in host["retrieved_pages"]]
    follow = dialog_search(tmp_path, "Какие с ним проблемы?", prior("Домашний сервер", host))
    assert follow["retrieved_pages"][0]["path"] == "host.md"
    back = dialog_search(tmp_path, "После Пномпеня", prior("Домашний сервер", host))
    assert back["dialog_hints"]["sequences"][0]["requested_segment"][0] == "Сиануквиль"


def test_arbitrary_ordered_process_and_independent_description(tmp_path):
    write(tmp_path, "steps.md", "# Релиз\n## Основной процесс\nСборка → Тестирование → Публикация")
    write(tmp_path, "term.md", "# Тестирование\nПроверка поведения системы.")
    result = dialog_search(tmp_path, "Этапы релиза до тестирования")
    assert result["dialog_hints"]["sequences"][0]["requested_segment"] == ["Сборка", "Тестирование"]
    detail = dialog_search(tmp_path, "Расскажи про тестирование", prior("Этапы релиза", result))
    assert detail["retrieved_pages"][0]["path"] == "term.md"
    assert not detail["dialog_hints"]["sequences"]


def test_named_boundary_vs_general_knowledge():
    from .dialog_search import known_boundary as check
    assert check("Расскажи маршрут до Пномпеня", ["Пномпень"])
    assert check("Назови этапы до тестирования", ["Тестирование"])
    assert not check("Что такое тестирование?", ["Тестирование"])
    assert not check("Кто жил до нашей эры?", ["Тестирование"])
    assert not check("Без заметок расскажи до Пномпеня", ["Пномпень"])


def test_explicit_return_overrides_immediately_previous_subject(tmp_path):
    write(tmp_path, "hardware.md", "# Сервер\nНужен новый диск.")
    write(tmp_path, "books.md", "# Читательский клуб\nВ пятницу обсуждаем Обломова.")
    context = prior("Сервер", dialog_search(tmp_path, "Сервер"))
    back = dialog_search(tmp_path, "Вернёмся к книгам. Что там читают? Читательский клуб", context)
    assert [page["path"] for page in back["retrieved_pages"]] == ["books.md"]


def test_no_answer_for_unrelated_partial_matches(tmp_path):
    write(tmp_path, "guide.md", "# Путеводитель\nУ меня есть домашний рецепт.")
    write(tmp_path, "idea.md", "# Идея\nСервер распознаёт речь.")
    assert not dialog_search(tmp_path, "А как у меня устроен домашний сервер?")["retrieved_pages"]


def test_semantic_only_match_and_private_filter(tmp_path):
    write(tmp_path, "storage.md", "# Архив\nСнимки дисков каждую ночь.")
    write(tmp_path, "unrelated.md", "# Лес\nСнимки леса.")
    write(tmp_path, "secret.md", "---\nai_review: false\n---\n# Скрытое\nПароль")
    def score(query, docs):
        assert "secret.md" not in docs
        return {"storage.md": (.78, 0), "unrelated.md": (.18, 0)}
    r = dialog_search(tmp_path, "Резервное копирование", semantic=score)
    assert [p["path"] for p in r["retrieved_pages"]] == ["storage.md"]


def test_query_expansion_cannot_admit_an_unrelated_page(tmp_path):
    write(tmp_path, "guide.md", "# Путеводитель\nДомашний рецепт и инфраструктура города.")
    write(tmp_path, "old.md", "# Диктофон\nСервер обрабатывает аудио.")
    r = dialog_search(tmp_path, "Как устроен домашний сервер?. Инфраструктура Docker",
                      semantic=lambda *_: {"old.md": (.438, 0), "guide.md": (.372, 0)})
    assert r["retrieved_pages"] == []


def test_month_route_and_confirmed_hotels(tmp_path):
    plan = "Затея/wiki/concepts/winter.md"
    facts = "Затея/ideas/records.md"
    write(tmp_path, plan, "# Поездка в январе 2027\n## Основной маршрут\n"
          "**Гавань → Маяк → Берег**\n[[Затея/ideas/records|Актуальные брони]]\n"
          "[[Затея/ideas/hidden|Подтверждённые заказы]]\n## Другой вариант\nГавань → Риф → Порт")
    write(tmp_path, facts, "---\nprivate: true\nstatus: active\ntitle: Бронирования и логистика 2027\n---\n"
          "Описание транспорта. " + "другое " * 300 + "\n## Подтверждённые отели\n| 2 → 4 января | Альбатрос |\n| 4 → 5 января | нет подтверждения |")
    write(tmp_path, "Затея/ideas/hidden.md", "---\nai_review: false\n---\n## Подтверждённые заказы\nСекрет")
    for i in range(8):
        write(tmp_path, f"draft{i}.md", "---\nstatus: draft\ncategory: wiki/concepts/winter\n"
              f"title: Маршрут на январь {i}\n---\nГавань → Риф → Порт")
    write(tmp_path, "old.md", "# Маршрут на январь\n> **Историческая версия планирования**\nГавань → Риф")
    write(tmp_path, "catalog.md", "# Отели с наградами\nПодборка гостиниц на январь")
    write(tmp_path, "service.md", "# Docker\nКонтейнеры")
    for question in ("Какой у нас маршрут на январь?", "Маршрут на январь 2027 года"):
        result = dialog_search(tmp_path, question, rerank=False)
        pages = result["retrieved_pages"]
        assert [p['path'] for p in pages[:2]] == [plan, facts]
        assert "Маяк" in pages[0]["content"] and "Альбатрос" in pages[1]["content"]
        assert "Секрет" not in str(pages)
    context = prior(question, result)
    for q in ("А какие отели у нас забронированы?", "А что с бронями?", "А отели?", "А по гостиницам?"):
        answer = dialog_search(tmp_path, q, context, rerank=False)
        assert answer["dialog_hints"]["used_prior_search"]
        assert answer["retrieved_pages"][0]["path"] == facts
    assert dialog_search(tmp_path, "Какие есть брони отелей на январь?")["retrieved_pages"][0]["path"] == facts
    assert not dialog_search(tmp_path, "А что с Docker?", context)["dialog_hints"]["used_prior_search"]
    historical = dialog_search(tmp_path, "Сравни варианты маршрута на январь")
    assert any(p["path"].startswith("draft") for p in historical["retrieved_pages"])


def test_current_technical_decision_and_linked_record(tmp_path):
    write(tmp_path, "active.md", "---\nstatus: approved\ntitle: Система сборки\n---\n"
          "## Принятое решение\nСборка на сервере. [[protocol|Протокол испытаний]]")
    write(tmp_path, "protocol.md", "---\nstatus: confirmed\n---\nПроверка пройдена.")
    write(tmp_path, "draft.md", "---\nstatus: superseded\ntitle: Решение системы сборки\n---\nСтарый процесс")
    pages = dialog_search(tmp_path, "Какое решение по системе сборки принято?")["retrieved_pages"]
    assert [p["path"] for p in pages[:2]] == ["active.md", "protocol.md"]


def test_month_and_year_exclude_other_editions_and_links(tmp_path):
    write(tmp_path, "winter.md", "# Маршрут на январь 2027\n## Основной маршрут\n"
          "Гавань → Маяк → Берег. Позже сравним с поездкой 2028 года. [[old]]")
    write(tmp_path, "old.md", "---\nstatus: confirmed\ntitle: Заказы на январь 2026\n---\nГавань")
    assert not dialog_search(tmp_path, "Маршрут на январь 2028 года")["retrieved_pages"]
    pages = dialog_search(tmp_path, "Маршрут на январь 2027 года")["retrieved_pages"]
    assert [p['path'] for p in pages] == ['winter.md']


def test_active_note_preserves_requested_section(tmp_path):
    write(tmp_path, "plan.md", "---\nstatus: active\ntitle: План запуска\n---\n"
          "## Подтверждённые даты\nМарт.\n" + "Описание. "*240 +
          "\n## Диагностика сервиса\nЖурнал доступен через консоль.")
    result = dialog_search(tmp_path, "План запуска — где диагностика сервиса?")
    assert "через консоль" in result["retrieved_pages"][0]["content"]


def test_plans_use_primary_section_not_a_coincidental_date(tmp_path):
    write(tmp_path, "topic.md", "# Отпуск в январе 2027\n## Основной план\nПосетить заповедник.")
    write(tmp_path, "other.md", "---\nstatus: active\ntitle: Визы на январь 2027\n---\n"
          "## Подтверждённые даты\nПаспорт действителен до 2028 года.")
    write(tmp_path, "archive.md", "# Визы\nДействуют до марта 2028 года. План на январь 2027.")
    result = dialog_search(tmp_path, "Что у нас запланировано на январь?")
    assert result["retrieved_pages"][0]["path"] == "topic.md"
    assert not dialog_search(tmp_path, "План на январь 2028 года")["retrieved_pages"]


def test_primary_plan_includes_nested_evidence(tmp_path):
    write(tmp_path, "trip.md", "# Поездка\n## Основной план\n### Маршрут\nМаяк → Порт → Берег\n"
          "[[tickets]]\n## Подготовка\nАрхив.")
    write(tmp_path, "tickets.md", "---\nstatus: confirmed\n---\nОплачено.")
    pages = dialog_search(tmp_path, "Что у нас запланировано по поездке?")["retrieved_pages"]
    assert "Берег" in pages[0]["content"] and "Архив" not in pages[0]["content"]
    assert pages[1]["path"] == "tickets.md"


def test_alternative_subsection_does_not_invalidate_plan(tmp_path):
    write(tmp_path, "trip.md", "---\nstatus: approved\ntitle: План поездки\n---\n"
          "## Основной маршрут\nГавань → Порт → Маяк\n## Альтернативный вариант\nРиф")
    page = dialog_search(tmp_path, "Какой маршрут поездки?")["retrieved_pages"][0]
    assert page["evidence_status"] == "decision"
    assert "Риф" not in page["content"]


def test_supporting_event_does_not_override_plan_period(tmp_path):
    write(tmp_path, "trip.md", "# План поездки 2027\nБилеты куплены в декабре 2026.\n"
          "## Основной маршрут\nВ январе отправляемся в порт.")
    assert dialog_search(tmp_path, "Какой маршрут на январь 2027 года?")["retrieved_pages"]


def test_followup_with_different_subject_discards_shared_word(tmp_path):
    write(tmp_path, "car.md", "# Диагностика автомобиля\nДвигатель.")
    write(tmp_path, "server.md", "# Диагностика сервера\nЛоги.")
    q = "Диагностика автомобиля"
    result = dialog_search(tmp_path, "А какая диагностика сервера?", prior(q, dialog_search(tmp_path, q)))
    assert not result["dialog_hints"]["used_prior_search"]
    assert result["retrieved_pages"][0]["path"] == "server.md"


def test_linked_source_keeps_relevant_window(tmp_path):
    write(tmp_path, "build.md", "## Принятое решение\nСистема сборки [[protocol]]")
    write(tmp_path, "protocol.md", "---\nstatus: confirmed\n---\n## Итоги настройки\nГотово\n"
          "## Испытания сборки\nСборка занимает 42 секунды.")
    result = dialog_search(tmp_path, "Какое решение по системе сборки принято и сколько занимает сборка?")
    assert any("42 секунды" in p["content"] for p in result["retrieved_pages"])


def test_short_link_followup(tmp_path):
    write(tmp_path, "trip/plan.md", "## Основной маршрут\nПорт [[hotels|Брони]]")
    write(tmp_path, "trip/hotels.md", "---\nstatus: confirmed\n---\nОтели у порта")
    q = "Какой маршрут?"
    result = dialog_search(tmp_path, "А отели?", prior(q, dialog_search(tmp_path, q)))
    assert result["dialog_hints"]["used_prior_search"]


def test_comparison_shares_month(tmp_path):
    for year in (2026, 2027):
        write(tmp_path, f"{year}.md", f"# Маршрут на январь {year}\nПорт")
    result = dialog_search(tmp_path, "Сравни маршруты на январь 2027 и 2026 годов")
    assert len(result["retrieved_pages"]) == 2


def test_multiple_current_sections(tmp_path):
    write(tmp_path, "trip.md", "# План поездки\n## Основной маршрут\nПорт → Риф\n"
          "## Подтверждённые отели\nГостиница Маяк\n## Альтернативный вариант\nЛагуна")
    page = dialog_search(tmp_path, "Какой маршрут поездки и какие отели забронированы?")["retrieved_pages"][0]
    assert "Риф" in page["content"] and "Маяк" in page["content"]
    assert "Лагуна" not in page["content"]


def test_long_decision_retains_duration(tmp_path):
    write(tmp_path, "trip.md", "# План поездки\n## Основной маршрут\nПорт → Риф\n" +
          "Описание дороги. " * 150 + "Переезд занимает 42 часа.")
    page = dialog_search(tmp_path, "Какой маршрут поездки и сколько занимает переезд?")["retrieved_pages"][0]
    assert "42 часа" in page["content"] and "Риф" in page["content"]


def test_single_booking_anchor(tmp_path):
    write(tmp_path, "trip.md", "# Поездка\nБронь: ABC123. Отель Маяк.")
    assert dialog_search(tmp_path, "Где бронь?")["retrieved_pages"]
