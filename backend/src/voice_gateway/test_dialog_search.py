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
    hints = result["dialog_hints"]["route_segments"]
    assert hints
    assert hints[0]["path"] == primary
    assert hints[0]["direction"] == "до"
    assert hints[0]["requested_segment"] == ["Хошимин", "Пномпень"]
    assert hints[0]["after"][0] == "Сиануквиль"
    assert all(hint["primary_route"] for hint in hints)


def test_destination_followup_with_asr_variant_and_topic_switch(tmp_path):
    primary = route_fixture(tmp_path)
    question = "Расскажи маршрут до Пномпеня"
    context = prior(question, dialog_search(tmp_path, question))
    for destination in ("Сиануквиль", "Сянаквиль"):
        result = dialog_search(tmp_path, f"Расскажи про {destination}", context)
        hints = result["dialog_hints"]
        assert hints["used_prior_search"]
        assert hints["resolved_location"] == "Сиануквиль"
        assert any(p["title"] == "Сиануквиль" for p in result["retrieved_pages"])
        assert hints["route_segments"][0]["path"] == primary
        assert hints["route_segments"][0]["before"][-1] == "Пномпень"

    switched = dialog_search(tmp_path, "Что с прошивкой микрофона?", context)
    assert not switched["dialog_hints"]["used_prior_search"]
    assert switched["retrieved_pages"][0]["path"] == "Устройства/прошивка.md"


def test_route_after_boundary_and_missing_private_history(tmp_path):
    primary = route_fixture(tmp_path)
    question = "Расскажи маршрут до Пномпеня"
    context = prior(question, dialog_search(tmp_path, question))
    result = dialog_search(tmp_path, "Маршрут после Пномпеня", context)
    hint = result["dialog_hints"]["route_segments"][0]
    assert hint["direction"] == "после"
    assert hint["requested_segment"] == ["Сиануквиль", "острова", "Кампот"]

    secret = "Затея/wiki/secret.md"
    write(tmp_path, secret, "---\nprivate: true\n---\n# Тайна\nАльфа → Секретон → Бета")
    hidden = dialog_search(tmp_path, "Расскажи про Секретон",
                          {"question": "Тайный маршрут", "paths": [secret]})
    assert not hidden["dialog_hints"]["used_prior_search"]
    assert secret not in {page["path"] for page in hidden["retrieved_pages"]}
    assert hidden["dialog_hints"]["resolved_location"] is None


def test_managed_knowledge_is_scanned_before_unrelated_folders(tmp_path):
    write(tmp_path, "root-note.md", "# Маршрут до Пномпеня\nНе тот маршрут.")
    write(tmp_path, "А/other.md", "# Маршрут до Пномпеня\nОбратный вариант.")
    write(tmp_path, "Затея/ideas/a.md", "# Маршрут до Пномпеня\nОбратный вариант.")
    write(tmp_path, "Затея/wiki/concepts/primary.md",
          "# Поездка\n## Основной маршрут\n**Хошимин → Пномпень → Сиануквиль**")
    result = VaultRetrieval(tmp_path, exclude_private=True, prioritize_zateya=True,
                            max_files=1).search("Основной маршрут до Пномпеня")
    assert result["retrieved_pages"][0]["path"] == "Затея/wiki/concepts/primary.md"
