from .dialog_vocabulary import place_names


def test_only_public_primary_places(tmp_path):
    root = tmp_path / "Затея/wiki/concepts"
    root.mkdir(parents=True)
    route = "## Основной маршрут\n**Хошимин → Пномпень → Сиануквиль → Хошимин**"
    (root / "trip.md").write_text(route + "\n## Варианты\nАстрахань → Казань → Москва")
    other = "## Основной маршрут\nЛондон → Париж → Берлин"
    (root / "private.md").write_text("---\nprivate: true\n---\n" + other)
    (root / "draft.md").write_text("---\nstatus: draft\n---\n" + other)
    (tmp_path / "foreign").write_text(other)
    (root / "link.md").symlink_to(tmp_path / "foreign")
    assert place_names(tmp_path) == ["Хошимин", "Пномпень", "Сиануквиль"]


def test_absent_or_symlinked_wiki(tmp_path):
    assert place_names(tmp_path) == []
    (tmp_path / "wiki/concepts").mkdir(parents=True)
    (tmp_path / "wiki/concepts/trip.md").write_text("## Основной маршрут\nЛондон → Париж → Берлин")
    (tmp_path / "Затея").symlink_to(tmp_path)
    assert place_names(tmp_path) == []
