from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from ghtrends.github import API_URL, GitHubClient, GitHubError, parse_release, parse_repo


def repo_item(index: int) -> dict[str, object]:
    return {
        "full_name": f"acme/repo{index}",
        "html_url": f"https://github.com/acme/repo{index}",
        "description": None,
        "language": "Go",
        "topics": ["cli", 3],
        "stargazers_count": 10 + index,
        "forks_count": 1,
        "created_at": "2026-12-06T00:00:00Z",
        "size": 5,
        "is_template": False,
    }


def make_client(
    handler: httpx.MockTransport, sleeps: list[float], token: str = "tok"
) -> GitHubClient:
    return GitHubClient(
        token,
        http=httpx.Client(base_url=API_URL, transport=handler),
        sleep=sleeps.append,
        clock=lambda: 1000.0,
    )


@pytest.mark.parametrize(
    ("page_sizes", "expected_total", "expected_pages"),
    [
        ([3], 3, 1),
        ([100, 7], 107, 2),
        ([0], 0, 1),
        ([100] * 10, 1000, 10),
    ],
    ids=["one-page", "two-pages", "empty", "max-pages"],
)
def test_search_paginates(page_sizes: list[int], expected_total: int, expected_pages: int) -> None:
    # Arrange
    pages: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        pages.append(request)
        size = page_sizes[len(pages) - 1] if len(pages) <= len(page_sizes) else 0
        return httpx.Response(200, json={"items": [repo_item(n) for n in range(size)]})

    client = make_client(httpx.MockTransport(handler), [])
    # Act
    found = client.search_created_on(date(2026, 12, 6), min_stars=10)
    # Assert
    assert len(found) == expected_total, f"репозиториев {len(found)}"
    assert len(pages) == expected_pages, f"страниц {len(pages)}"
    assert "created:2026-12-06" in str(pages[0].url.params["q"]), pages[0].url
    assert pages[0].headers["authorization"] == "Bearer tok", "токен в заголовке"


@pytest.mark.parametrize(
    ("first", "expected_sleep"),
    [
        (httpx.Response(403, headers={"retry-after": "7"}), 7.0),
        (httpx.Response(429, headers={"retry-after": "500"}), 90.0),
        (
            httpx.Response(
                403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1030"}
            ),
            31.0,
        ),
        (httpx.Response(502), 2.0),
    ],
    ids=["retry-after", "retry-after-capped", "reset-header", "server-error"],
)
def test_request_waits_and_retries(first: httpx.Response, expected_sleep: float) -> None:
    # Arrange
    responses = [first, httpx.Response(200, text="# readme")]
    sleeps: list[float] = []
    client = make_client(httpx.MockTransport(lambda _: responses.pop(0)), sleeps)
    # Act
    text = client.readme("acme/tool")
    # Assert
    assert text == "# readme", f"получили {text!r}"
    assert sleeps == [expected_sleep], f"ожидания {sleeps}"


@pytest.mark.parametrize(
    ("status", "expected"),
    [(200, "body"), (404, ""), (451, "")],
    ids=["found", "missing", "blocked"],
)
def test_readme_statuses(status: int, expected: str) -> None:
    # Arrange
    client = make_client(httpx.MockTransport(lambda _: httpx.Response(status, text="body")), [])
    # Act
    text = client.readme("acme/tool")
    # Assert
    assert text == expected, f"получили {text!r}"


def test_readme_raises_on_forbidden() -> None:
    # Arrange
    client = make_client(httpx.MockTransport(lambda _: httpx.Response(401)), [])
    # Act / Assert
    with pytest.raises(httpx.HTTPStatusError):
        client.readme("acme/tool")


def test_pace_sleeps_when_window_exhausted() -> None:
    # Arrange
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1010"}
    sleeps: list[float] = []
    client = make_client(
        httpx.MockTransport(lambda _: httpx.Response(200, text="x", headers=headers)), sleeps
    )
    # Act
    client.readme("acme/tool")
    # Assert
    assert sleeps == [11.0], f"ожидания {sleeps}"


@pytest.mark.parametrize(
    ("item", "expected_name"),
    [
        (repo_item(1), "acme/repo1"),
        ({"full_name": "noslash"}, None),
        ("not a dict", None),
    ],
    ids=["valid", "bad-name", "not-dict"],
)
def test_parse_repo(item: object, expected_name: str | None) -> None:
    # Arrange — item из параметров
    # Act
    repo = parse_repo(item)
    # Assert
    assert (repo.full_name if repo else None) == expected_name, f"получили {repo}"
    if repo:
        assert repo.topics == ("cli",) and repo.description == "", repo


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [(200, {"followers": 12}, 12), (200, {"followers": 0}, 0), (200, {}, 0), (404, {}, None)],
    ids=["has-followers", "zero", "missing-field", "no-account"],
)
def test_owner_followers(status: int, body: dict[str, int], expected: int | None) -> None:
    # Arrange
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, json=body)

    transport = httpx.MockTransport(handler)
    client = make_client(transport, [])
    # Act
    followers = client.owner_followers("acme")
    # Assert
    assert followers == expected, f"получили {followers}"
    assert requests[0].url.path == "/users/acme", requests[0].url


def release_item(tag: str = "v1.0.0", **overrides: object) -> dict[str, object]:
    item: dict[str, object] = {
        "tag_name": tag,
        "name": f"Release {tag}",
        "html_url": f"https://github.com/acme/agent/releases/tag/{tag}",
        "published_at": "2026-12-14T07:05:24Z",
        "prerelease": False,
        "draft": False,
        "body": "notes",
    }
    return {**item, **overrides}


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        (release_item(), ("v1.0.0", "Release v1.0.0", False)),
        (release_item(name=None), ("v1.0.0", "v1.0.0", False)),
        (release_item(prerelease=True), ("v1.0.0", "Release v1.0.0", True)),
        (release_item(draft=True), None),
        (release_item(published_at=None), None),
        (release_item(published_at="yesterday"), None),
        (release_item(tag_name=""), None),
        ("not a dict", None),
    ],
    ids=["stable", "no-name", "prerelease", "draft", "unpublished", "bad-date", "no-tag", "junk"],
)
def test_parse_release(item: object, expected: tuple[str, str, bool] | None) -> None:
    # Arrange — item из параметров
    # Act
    release = parse_release(item)
    # Assert
    got = (release.tag, release.name, release.prerelease) if release else None
    assert got == expected, f"получили {release}"
    if release:
        assert release.published_at.tzinfo is not None, "дата с часовым поясом"


def test_releases_request() -> None:
    # Arrange
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=[release_item("v2.0.0"), release_item(draft=True)])

    client = make_client(httpx.MockTransport(handler), [])
    # Act
    releases = client.releases("acme/agent")
    # Assert
    assert [release.tag for release in releases] == ["v2.0.0"], "черновик отброшен"
    assert requests[0].url.path == "/repos/acme/agent/releases", requests[0].url
    assert requests[0].url.params["per_page"] == "30", requests[0].url.params


def test_releases_raises_on_missing_repo() -> None:
    # Arrange
    client = make_client(httpx.MockTransport(lambda _: httpx.Response(404)), [])
    # Act / Assert
    with pytest.raises(httpx.HTTPStatusError):
        client.releases("acme/gone")


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"data": {"repository": {"stargazerCount": 1}}}, {"repository": {"stargazerCount": 1}}),
        ({"data": None}, {}),
        ({"data": {}, "errors": [{"message": "Could not resolve"}]}, "Could not resolve"),
        ({"errors": [{"message": "a"}, {"message": "b"}]}, "a; b"),
    ],
    ids=["data", "null-data", "error", "several-errors"],
)
def test_graphql(body: dict[str, object], expected: dict[str, object] | str) -> None:
    # Arrange
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=body)

    client = make_client(httpx.MockTransport(handler), [])
    # Act
    if isinstance(expected, str):
        with pytest.raises(GitHubError, match=expected):
            client.graphql("query { x }", {"owner": "acme"})
        data = None
    else:
        data = client.graphql("query { x }", {"owner": "acme"})
    # Assert
    if data is not None:
        assert data == expected, data
    assert requests[0].method == "POST" and requests[0].url.path == "/graphql", requests[0]
    sent = json.loads(requests[0].content)
    assert sent == {"query": "query { x }", "variables": {"owner": "acme"}}, sent
    assert requests[0].headers["authorization"] == "Bearer tok", "токен в заголовке"


def test_graphql_retries_server_error() -> None:
    # Arrange
    responses = [httpx.Response(502), httpx.Response(200, json={"data": {"ok": True}})]
    sleeps: list[float] = []
    client = make_client(httpx.MockTransport(lambda _: responses.pop(0)), sleeps)
    # Act
    data = client.graphql("query { ok }", {})
    # Assert
    assert data == {"ok": True} and sleeps == [2.0], (data, sleeps)
