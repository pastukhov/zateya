from .dialog_vocabulary import recognition_terms


def test_only_ai_eligible_primary_places(tmp_path):
    root = tmp_path / "Затея/wiki/concepts"
    root.mkdir(parents=True)
    route = "## Основной маршрут\n**Хошимин → Пномпень → Сиануквиль → Хошимин**"
    (root / "trip.md").write_text(route + "\n## Варианты\nАстрахань → Казань → Москва")
    other = "## Основной маршрут\nЛондон → Париж → Берлин"
    (root / "private.md").write_text("---\nai_review: false\n---\n" + other)
    (root / "draft.md").write_text("---\nstatus: draft\n---\n" + other)
    (tmp_path / "foreign").write_text(other)
    (root / "link.md").symlink_to(tmp_path / "foreign")
    assert {"Хошимин", "Пномпень", "Сиануквиль"} <= set(recognition_terms(tmp_path))
    assert "Лондон" not in recognition_terms(tmp_path)


def test_absent_or_symlinked_wiki(tmp_path):
    assert recognition_terms(tmp_path) == []
    (tmp_path / "wiki/concepts").mkdir(parents=True)
    (tmp_path / "wiki/concepts/trip.md").write_text("## Основной маршрут\nЛондон → Париж → Берлин")
    (tmp_path / "Затея").symlink_to(tmp_path)
    assert recognition_terms(tmp_path) == []


def test_recognition_covers_other_subjects(tmp_path):
    root = tmp_path / "Затея/wiki/concepts"
    root.mkdir(parents=True)
    (root / "new.md").write_text("# Proxmox\n## Компоненты\nCoreS3 → MQTT → Zigbee\n[[Обломов]]")
    names = recognition_terms(tmp_path)
    assert {"Proxmox", "MQTT", "CoreS3", "Обломов"} <= set(names)
