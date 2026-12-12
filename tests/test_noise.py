from __future__ import annotations

import pytest

from ghtrends.github import RepoInfo
from ghtrends.noise import needs_farm_check, readme_noise, rule_noise, star_farm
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


@pytest.mark.parametrize(
    ("stars", "forks", "followers", "expected"),
    [
        (108, 0, 0, "star-farm"),
        (1435, 22, 0, "star-farm"),
        (288, 5, 0, "star-farm"),
        (109, 8, 0, None),
        (109, 0, 4, None),
        (40, 0, 0, None),
        (108, 0, None, None),
        (100, 2, 0, None),
    ],
    ids=[
        "farm-no-forks",
        "farm-few-forks-big",
        "farm-ratio-below-2pct",
        "real-has-forks",
        "owner-has-followers",
        "too-few-stars",
        "owner-unknown",
        "ratio-exactly-2pct",
    ],
)
def test_star_farm(stars: int, forks: int, followers: int | None, expected: str | None) -> None:
    # Arrange
    repo = make_repo(stars=stars, forks=forks)
    # Act
    reason = star_farm(repo, followers)
    # Assert
    assert reason == expected, f"★{stars} f{forks} followers={followers}: {reason}"


@pytest.mark.parametrize(
    ("stars", "forks", "expected"),
    [(108, 0, True), (108, 3, False), (49, 0, False), (500, 9, True)],
    ids=["no-forks", "enough-forks", "few-stars", "ratio-below"],
)
def test_needs_farm_check(stars: int, forks: int, expected: bool) -> None:
    # Arrange
    repo = make_repo(stars=stars, forks=forks)
    # Act
    needed = needs_farm_check(repo)
    # Assert
    assert needed is expected, f"★{stars} f{forks}: {needed}"
