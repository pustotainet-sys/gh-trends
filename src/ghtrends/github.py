"""GitHub API: поиск новых репозиториев, README, релизы и запросы GraphQL."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from datetime import date, datetime

import httpx
from pydantic import BaseModel, ConfigDict

from ghtrends.jsonutil import as_dict, as_int, as_list, as_str

log = logging.getLogger(__name__)

API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
USER_AGENT = "gh-trends"
JSON_ACCEPT = "application/vnd.github+json"
RAW_ACCEPT = "application/vnd.github.raw+json"
GRAPHQL_PATH = "/graphql"
PAGE_SIZE = 100
MAX_PAGES = 10  # поиск отдаёт не больше 1000 результатов на запрос
RELEASES_PAGE_SIZE = 30  # больше, чем любой наблюдаемый репозиторий выпускает за двое суток
MAX_ATTEMPTS = 4
MAX_WAIT_S = 90.0
MIN_WAIT_S = 1.0
TIMEOUT_S = 30.0
NOT_FOUND = 404
NO_README_STATUSES = frozenset({NOT_FOUND, 451})
RATE_LIMIT_STATUSES = frozenset({403, 429})
SERVER_ERROR_STATUS = 500


class RepoInfo(BaseModel):
    """Репозиторий из результатов поиска."""

    model_config = ConfigDict(frozen=True)

    full_name: str
    url: str
    description: str
    language: str
    topics: tuple[str, ...]
    stars: int
    forks: int
    created_at: str
    size_kb: int
    is_template: bool

    @property
    def owner(self) -> str:
        return self.full_name.split("/", 1)[0]

    @property
    def name(self) -> str:
        return self.full_name.split("/", 1)[-1]


def parse_repo(item: object) -> RepoInfo | None:
    fields = as_dict(item)
    full_name = as_str(fields.get("full_name"))
    if "/" not in full_name:
        return None
    return RepoInfo(
        full_name=full_name,
        url=as_str(fields.get("html_url")),
        description=as_str(fields.get("description")),
        language=as_str(fields.get("language")),
        topics=tuple(topic for topic in map(as_str, as_list(fields.get("topics"))) if topic),
        stars=as_int(fields.get("stargazers_count")),
        forks=as_int(fields.get("forks_count")),
        created_at=as_str(fields.get("created_at")),
        size_kb=as_int(fields.get("size")),
        is_template=fields.get("is_template") is True,
    )


class GitHubError(Exception):
    """GitHub ответил успешно, но с ошибкой в теле: GraphQL кладёт ошибки в errors."""


class ReleaseInfo(BaseModel):
    """Опубликованный релиз репозитория."""

    model_config = ConfigDict(frozen=True)

    tag: str
    name: str
    url: str
    published_at: datetime
    prerelease: bool
    body: str


def parse_release(item: object) -> ReleaseInfo | None:
    """Релиз из ответа API; черновик и релиз без тега или даты публикации — None."""
    fields = as_dict(item)
    tag = as_str(fields.get("tag_name"))
    published = as_str(fields.get("published_at"))
    if not tag or not published or fields.get("draft") is True:
        return None
    try:
        published_at = datetime.fromisoformat(published)
    except ValueError:
        return None
    return ReleaseInfo(
        tag=tag,
        name=as_str(fields.get("name")) or tag,
        url=as_str(fields.get("html_url")),
        published_at=published_at,
        prerelease=fields.get("prerelease") is True,
        body=as_str(fields.get("body")),
    )


class GitHubClient:
    """Клиент с ретраями и ожиданием сброса лимитов. Токен уходит только в заголовке."""

    def __init__(
        self,
        token: str,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._http = http if http is not None else httpx.Client(base_url=API_URL, timeout=TIMEOUT_S)
        self._headers = {"X-GitHub-Api-Version": API_VERSION, "User-Agent": USER_AGENT}
        if token:
            self._headers["Authorization"] = f"Bearer {token}"
        self._sleep = sleep
        self._clock = clock

    def close(self) -> None:
        self._http.close()

    def search_created_on(self, day: date, min_stars: int) -> list[RepoInfo]:
        """Репозитории, созданные в этот день, от самых звёздных; не больше 1000."""
        query = f"created:{day.isoformat()} stars:>={min_stars} fork:false archived:false"
        found: list[RepoInfo] = []
        for page in range(1, MAX_PAGES + 1):
            response = self._get(
                "/search/repositories",
                {"q": query, "sort": "stars", "order": "desc", "per_page": PAGE_SIZE, "page": page},
                JSON_ACCEPT,
            )
            response.raise_for_status()
            items = as_list(as_dict(response.json()).get("items"))
            found.extend(repo for repo in map(parse_repo, items) if repo is not None)
            if len(items) < PAGE_SIZE:
                break
        return found

    def readme(self, full_name: str) -> str:
        response = self._get(f"/repos/{full_name}/readme", None, RAW_ACCEPT)
        if response.status_code in NO_README_STATUSES:
            return ""
        response.raise_for_status()
        return response.text

    def releases(self, full_name: str, limit: int = RELEASES_PAGE_SIZE) -> list[ReleaseInfo]:
        """Последние релизы, от новых к старым: одна страница до limit, без черновиков."""
        response = self._get(f"/repos/{full_name}/releases", {"per_page": limit}, JSON_ACCEPT)
        response.raise_for_status()
        items = as_list(response.json())
        return [release for release in map(parse_release, items) if release is not None]

    def owner_followers(self, login: str) -> int | None:
        """Число подписчиков владельца; None, если аккаунта нет."""
        response = self._get(f"/users/{login}", None, JSON_ACCEPT)
        if response.status_code == NOT_FOUND:
            return None
        response.raise_for_status()
        return as_int(as_dict(response.json()).get("followers"))

    def graphql(self, query: str, variables: Mapping[str, object]) -> dict[str, object]:
        """Поле data ответа GraphQL; ошибки в теле ответа — GitHubError."""
        response = self._request(
            "POST", GRAPHQL_PATH, None, JSON_ACCEPT, {"query": query, "variables": variables}
        )
        response.raise_for_status()
        payload = as_dict(response.json())
        errors = as_list(payload.get("errors"))
        if errors:
            messages = "; ".join(as_str(as_dict(error).get("message")) for error in errors)
            raise GitHubError(f"GraphQL: {messages[:300]}")
        return as_dict(payload.get("data"))

    def _get(
        self, path: str, params: Mapping[str, str | int] | None, accept: str
    ) -> httpx.Response:
        return self._request("GET", path, params, accept, None)

    def _request(
        self,
        method: str,
        path: str,
        params: Mapping[str, str | int] | None,
        accept: str,
        body: Mapping[str, object] | None,
    ) -> httpx.Response:
        headers = {**self._headers, "Accept": accept}
        for attempt in range(1, MAX_ATTEMPTS + 1):
            last = attempt == MAX_ATTEMPTS
            try:
                response = self._http.request(
                    method, path, params=params, headers=headers, json=body
                )
            except httpx.TransportError as exc:
                if last:
                    raise
                log.warning("GitHub %s: сетевая ошибка %s, повтор", path, type(exc).__name__)
                self._sleep(float(2**attempt))
                continue
            wait = self._limit_wait(response)
            if wait is not None and not last:
                log.info("GitHub: лимит запросов, жду %.0f с", wait)
                self._sleep(wait)
                continue
            if response.status_code >= SERVER_ERROR_STATUS and not last:
                log.warning("GitHub %s: HTTP %s, повтор", path, response.status_code)
                self._sleep(float(2**attempt))
                continue
            self._pace(response)
            return response
        raise RuntimeError("недостижимо: цикл ретраев всегда возвращает ответ")

    def _limit_wait(self, response: httpx.Response) -> float | None:
        if response.status_code not in RATE_LIMIT_STATUSES:
            return None
        retry_after = response.headers.get("retry-after", "")
        if retry_after.isdigit():
            return _clamp(float(retry_after))
        if response.headers.get("x-ratelimit-remaining") == "0":
            return self._until_reset(response)
        return None

    def _pace(self, response: httpx.Response) -> None:
        """Исчерпали окно лимита успешным запросом — ждём сброса до следующего."""
        if response.is_success and response.headers.get("x-ratelimit-remaining") == "0":
            wait = self._until_reset(response)
            log.info("GitHub: окно лимита исчерпано, жду %.0f с", wait)
            self._sleep(wait)

    def _until_reset(self, response: httpx.Response) -> float:
        reset = response.headers.get("x-ratelimit-reset", "")
        if not reset.isdigit():
            return MAX_WAIT_S
        return _clamp(float(reset) - self._clock() + MIN_WAIT_S)


def _clamp(seconds: float) -> float:
    return min(max(seconds, MIN_WAIT_S), MAX_WAIT_S)
