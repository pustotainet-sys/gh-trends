from __future__ import annotations

from pathlib import Path

import pytest

from ghtrends.datastore import DataStore
from ghtrends.llm import LLMError
from ghtrends.weekly import run
from tests.factories import DAY, make_record, make_taxonomy


class FakeLLM:
    def __init__(self, payload: dict[str, object] | None, has_keys: bool = True) -> None:
        self.payload = payload
        self.has_keys = has_keys
        self.requests: list[str] = []

    def available(self) -> bool:
        return self.has_keys

    def complete_json(self, system: str, user: str) -> dict[str, object]:
        self.requests.append(user)
        if self.payload is None:
            raise LLMError("down")
        return self.payload


@pytest.fixture
def store(tmp_path: Path) -> DataStore:
    data = DataStore(tmp_path)
    data.save_taxonomy(make_taxonomy())
    data.append(
        DAY,
        [
            make_record("acme/a", theme=None, new_theme="Robot Pets", features=("mcp-server",)),
            make_record("acme/b", theme=None, new_theme="Robot Pets", features=("rag",)),
            make_record("acme/c", features=("rag",)),
        ],
    )
    return data


@pytest.mark.parametrize(
    ("llm", "expected_theme", "expected_saved"),
    [
        (
            FakeLLM(
                {
                    "new_themes": [{"name": "Robotics", "description": "r"}],
                    "theme_aliases": {"Robot Pets": "Robotics"},
                    "feature_aliases": {"mcp-server": "mcp server"},
                }
            ),
            "Robotics",
            True,
        ),
        (FakeLLM(None), "Other", False),
        (FakeLLM({}, has_keys=False), "Other", False),
    ],
    ids=["taxonomy-updated", "llm-down", "no-keys"],
)
def test_run(store: DataStore, llm: FakeLLM, expected_theme: str, expected_saved: bool) -> None:
    # Arrange
    before = store.load_taxonomy()
    # Act
    report = run(store, llm, "system", DAY)
    # Assert
    themes = {theme.name: theme.count for theme in report.themes}
    assert themes == {expected_theme: 2, "Agents": 1}, themes
    assert (store.load_taxonomy() != before) is expected_saved, "таксономия сохранена"
    assert store.latest_trends() == report, "отчёт записан"


def test_run_sends_only_unmapped(store: DataStore) -> None:
    # Arrange
    store.save_taxonomy(
        make_taxonomy(
            theme_aliases={"robot pets": "Agents"}, feature_aliases={"mcp-server": "mcp server"}
        )
    )
    llm = FakeLLM({})
    # Act
    run(store, llm, "system", DAY)
    # Assert
    assert len(llm.requests) == 1, "фича rag ещё не в словаре — запрос нужен"
    assert "Robot Pets" not in llm.requests[0] and "mcp-server" not in llm.requests[0], (
        llm.requests[0]
    )
