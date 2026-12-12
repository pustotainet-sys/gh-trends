from __future__ import annotations

import pytest

from ghtrends.github import RepoInfo
from ghtrends.noise import readme_noise, rule_noise
from tests.factories import make_repo


@pytest.mark.parametrize(
    ("repo", "expected"),
    [
        (make_repo("acme/tool"), None),
        (make_repo("acme/acme"), "profile"),
        (make_repo("acme/acme.github.io"), "pages-site"),
        (make_repo("acme/awesome-agents"), "name"),
        (make_repo("acme/my-dotfiles"), "name"),
        (make_repo("acme/cs101_homework"), "name"),
        (make_repo("acme/awesomeness"), None),
        (make_repo("acme/list", topics=("Awesome-List",)), "topic"),
        (make_repo("acme/starter", is_template=True), "template"),
        (make_repo("acme/blank", size_kb=0), "empty"),
    ],
    ids=[
        "real-project",
        "profile-readme",
        "pages-site",
        "awesome-prefix",
        "dotfiles",
        "homework",
        "awesome-inside-word",
        "awesome-topic",
        "template",
        "empty-repo",
    ],
)
def test_rule_noise(repo: RepoInfo, expected: str | None) -> None:
    # Arrange — repo из параметров
    # Act
    reason = rule_noise(repo)
    # Assert
    assert reason == expected, f"{repo.full_name}: ждали {expected}, получили {reason}"


@pytest.mark.parametrize(
    ("description", "readme", "expected"),
    [
        ("Tool", "", None),
        ("", "x" * 200, None),
        ("", "short", "empty"),
        ("   ", "  ", "empty"),
    ],
    ids=["has-description", "long-readme", "nothing", "whitespace-only"],
)
def test_readme_noise(description: str, readme: str, expected: str | None) -> None:
    # Arrange
    repo = make_repo(description=description)
    # Act
    reason = readme_noise(repo, readme)
    # Assert
    assert reason == expected, f"ждали {expected}, получили {reason}"
