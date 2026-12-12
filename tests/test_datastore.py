from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from ghtrends.config import ROOT
from ghtrends.datastore import DataStore
from ghtrends.trends import compute
from tests.factories import DAY, make_record, make_taxonomy


def test_records_roundtrip(tmp_path: Path) -> None:
    # Arrange
    store = DataStore(tmp_path)
    first = [make_record("acme/a", features=("rag",)), make_record("acme/b", noise="name")]
    # Act
    store.append(DAY, first)
    store.append(DAY + timedelta(days=1), [make_record("acme/c")])
    written = store.append(DAY, [])
    # Assert
    assert written == 0, "пустая запись ничего не создаёт"
    assert list(store.iter_records()) == [*first, make_record("acme/c")], "записи совпадают"
    assert store.seen_names() == {"acme/a", "acme/b", "acme/c"}, store.seen_names()
    assert store.records_on(DAY) == first, "записи одного дня"
    assert store.records_on(DAY - timedelta(days=1)) == [], "дня без сбора нет"


def test_empty_store(tmp_path: Path) -> None:
    # Arrange
    store = DataStore(tmp_path / "missing")
    # Act / Assert
    assert list(store.iter_records()) == [], "нет каталога — нет записей"
    assert store.latest_trends() is None and store.trend_weeks() == [], "нет отчётов"


def test_taxonomy_and_trends_roundtrip(tmp_path: Path) -> None:
    # Arrange
    store = DataStore(tmp_path)
    taxonomy = make_taxonomy(theme_aliases={"x": "Agents"})
    report = compute([make_record()], taxonomy, DAY)
    older = compute([], taxonomy, DAY - timedelta(days=7))
    # Act
    store.save_taxonomy(taxonomy)
    store.save_trends(older)
    store.save_trends(report)
    # Assert
    assert store.load_taxonomy() == taxonomy, "таксономия совпадает"
    assert store.trend_weeks() == ["2026-W49", "2026-W50"], store.trend_weeks()
    assert store.latest_trends() == report, "последний отчёт совпадает"
    assert store.load_trends("2026-W01") is None, "несуществующая неделя"


def test_seed_taxonomy_is_valid() -> None:
    # Arrange
    store = DataStore(ROOT / "data")
    # Act
    taxonomy = store.load_taxonomy()
    # Assert
    names = [name.casefold() for name in taxonomy.theme_names()]
    assert len(names) == len(set(names)) and len(names) >= 20, names
