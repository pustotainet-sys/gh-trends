"""Активность наблюдаемых репозиториев из GitHub GraphQL.

GraphQL, а не поиск: у поиска потолок 1000 результатов, а у openclaw около 2000
смёрженных PR за полунеделю. Запрос стоит 1 пункт лимита и отдаёт 100 записей.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Protocol

from ghtrends.agents.activity import Change, ItemKind, RepoMetrics
from ghtrends.agents.periods import Period
from ghtrends.agents.watchlist import ChangeSource, WatchedRepo
from ghtrends.github import GitHubError, ReleaseInfo
from ghtrends.jsonutil import as_dict, as_int, as_list, as_str

log = logging.getLogger(__name__)

PAGE_SIZE = 100
MAX_PAGES = 80  # 8000 записей: с запасом на полунеделю openclaw, собранную с опозданием
RELEASES_LIMIT = 100
SHORT_SHA = 9
BOT_SUFFIX = "[bot]"
# только автоматика зависимостей и CI: прочие боты публикуют настоящую работу
# (у openai/codex все PR открывает бот-приложение, переносящее внутренние изменения)
AUTOMATION_BOTS = frozenset(
    {
        "dependabot",
        "renovate",
        "github-actions",
        "pre-commit-ci",
        "mergify",
        "release-please",
        "allcontributors",
        "imgbot",
        "snyk-bot",
    }
)

METRICS_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    stargazerCount
    forkCount
    issues(states: OPEN) { totalCount }
    pullRequests(states: OPEN) { totalCount }
    watchers { totalCount }
  }
}
"""

# по дате изменения от новых: смёрженный в периоде PR изменён не раньше начала периода,
# поэтому листать можно до первого PR, изменённого раньше
PULLS_QUERY = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: MERGED, first: 100, after: $after,
                 orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title bodyText url mergedAt updatedAt
        author { login }
        labels(first: 10) { nodes { name } }
      }
    }
  }
}
"""

COMMITS_QUERY = """
query($owner: String!, $name: String!, $since: GitTimestamp!, $until: GitTimestamp!,
      $after: String) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef {
      target {
        ... on Commit {
          history(first: 100, after: $after, since: $since, until: $until) {
            pageInfo { hasNextPage endCursor }
            nodes {
              oid messageHeadline messageBody url committedDate
              parents { totalCount }
              author { name user { login } }
            }
          }
        }
      }
    }
  }
}
"""


class GitHubApi(Protocol):
    def graphql(self, query: str, variables: Mapping[str, object]) -> dict[str, object]: ...

    def releases(self, full_name: str, limit: int) -> list[ReleaseInfo]: ...


class GitHubActivity:
    def __init__(self, client: GitHubApi) -> None:
        self._client = client

    def metrics(self, watched: WatchedRepo) -> RepoMetrics:
        data = self._client.graphql(METRICS_QUERY, _repo_vars(watched))
        repo = _repository(data)
        return RepoMetrics(
            stars=as_int(repo.get("stargazerCount")),
            forks=as_int(repo.get("forkCount")),
            open_issues=_total(repo.get("issues")),
            open_pulls=_total(repo.get("pullRequests")),
            watchers=_total(repo.get("watchers")),
        )

    def changes(self, watched: WatchedRepo, period: Period) -> list[Change]:
        if watched.changes is ChangeSource.COMMITS:
            return self._commits(watched, period)
        return self._merged_pulls(watched, period)

    def releases(self, watched: WatchedRepo) -> list[ReleaseInfo]:
        return self._client.releases(watched.repo, RELEASES_LIMIT)

    def _merged_pulls(self, watched: WatchedRepo, period: Period) -> list[Change]:
        found: list[Change] = []
        after: str | None = None
        for _ in range(MAX_PAGES):
            data = self._client.graphql(PULLS_QUERY, {**_repo_vars(watched), "after": after})
            connection = as_dict(_repository(data).get("pullRequests"))
            reached_older = False
            for node in map(as_dict, as_list(connection.get("nodes"))):
                updated = _moment(node.get("updatedAt"))
                if updated is not None and updated < period.start:
                    reached_older = True
                    break
                change = _pull(node)
                if change is not None and period.contains(change.at):
                    found.append(change)
            after = _next_cursor(connection)
            if reached_older or after is None:
                return found
        log.warning(
            "%s: PR не уместились в %s страниц, остальное пропущено", watched.repo, MAX_PAGES
        )
        return found

    def _commits(self, watched: WatchedRepo, period: Period) -> list[Change]:
        found: list[Change] = []
        after: str | None = None
        span = {"since": period.start.isoformat(), "until": period.end.isoformat()}
        for _ in range(MAX_PAGES):
            data = self._client.graphql(
                COMMITS_QUERY, {**_repo_vars(watched), **span, "after": after}
            )
            branch = as_dict(_repository(data).get("defaultBranchRef"))
            history = as_dict(as_dict(branch.get("target")).get("history"))
            for node in map(as_dict, as_list(history.get("nodes"))):
                change = _commit(node)
                if change is not None and period.contains(change.at):
                    found.append(change)
            after = _next_cursor(history)
            if after is None:
                return found
        log.warning(
            "%s: коммиты не уместились в %s страниц, остальное пропущено", watched.repo, MAX_PAGES
        )
        return found


def is_automation(login: str) -> bool:
    return login.casefold().removesuffix(BOT_SUFFIX) in AUTOMATION_BOTS


def _repo_vars(watched: WatchedRepo) -> dict[str, object]:
    return {"owner": watched.owner, "name": watched.name}


def _repository(data: dict[str, object]) -> dict[str, object]:
    repo = data.get("repository")
    if not isinstance(repo, dict):
        raise GitHubError("GraphQL: репозиторий не найден")
    return as_dict(repo)


def _total(connection: object) -> int:
    return as_int(as_dict(connection).get("totalCount"))


def _next_cursor(connection: dict[str, object]) -> str | None:
    page = as_dict(connection.get("pageInfo"))
    cursor = as_str(page.get("endCursor"))
    return cursor if page.get("hasNextPage") is True and cursor else None


def _moment(raw: object) -> datetime | None:
    try:
        return datetime.fromisoformat(as_str(raw))
    except ValueError:
        return None


def _pull(node: dict[str, object]) -> Change | None:
    merged = _moment(node.get("mergedAt"))
    if merged is None:
        return None
    author = as_dict(node.get("author"))
    login = as_str(author.get("login"))
    return Change(
        kind=ItemKind.PULL,
        ref=f"#{as_int(node.get('number'))}",
        title=as_str(node.get("title")),
        body=as_str(node.get("bodyText")),
        author=login,
        is_bot=is_automation(login),
        labels=tuple(
            name
            for name in (
                as_str(as_dict(label).get("name"))
                for label in as_list(as_dict(node.get("labels")).get("nodes"))
            )
            if name
        ),
        at=merged,
        url=as_str(node.get("url")),
    )


def _commit(node: dict[str, object]) -> Change | None:
    """Коммит основной ветки; merge-коммиты пропускаются — их содержание есть в самих коммитах."""
    committed = _moment(node.get("committedDate"))
    if committed is None or _total(node.get("parents")) > 1:
        return None
    author = as_dict(node.get("author"))
    login = as_str(as_dict(author.get("user")).get("login"))
    name = login or as_str(author.get("name"))
    return Change(
        kind=ItemKind.COMMIT,
        ref=as_str(node.get("oid"))[:SHORT_SHA],
        title=as_str(node.get("messageHeadline")),
        body=as_str(node.get("messageBody")),
        author=name,
        is_bot=is_automation(name),
        labels=(),
        at=committed,
        url=as_str(node.get("url")),
    )
