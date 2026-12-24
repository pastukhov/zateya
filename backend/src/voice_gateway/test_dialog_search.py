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
