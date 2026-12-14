from __future__ import annotations

import json

import httpx
import pytest

from ghtrends.llm import MAX_RATE_LIMIT_WAITS, LLMClient, LLMError

GEMINI_HOST = "generativelanguage.googleapis.com"
GEMINI_OK = {"candidates": [{"content": {"parts": [{"text": '{"ok": "gemini"}'}]}}]}
ROUTER_OK = {"choices": [{"message": {"content": '```json\n{"ok": "router"}\n```'}}]}
GEMINI_BAD = {"candidates": [{"content": {"parts": [{"text": "not json"}]}}]}
GEMINI_EMPTY: dict[str, list[object]] = {"candidates": []}
RATE_7S = {
    "error": {
        "code": 429,
        "message": "You exceeded your current quota,\n  please check your plan.",
        "details": [
            {
                "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                "violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}],
            },
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"},
        ],
    }
}
DAILY_QUOTA = {
    "error": {
        "code": 429,
        "details": [
            {"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
            {"retryDelay": "40s"},
        ],
    }
}


class Script:
    """Отвечает заранее заданной последовательностью и запоминает запросы."""

    def __init__(self, gemini: list[tuple[int, object]], router: list[tuple[int, object]]) -> None:
        self.gemini = gemini
        self.router = router
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        queue = self.gemini if request.url.host == GEMINI_HOST else self.router
        status, body = queue.pop(0) if queue else (500, {"error": "exhausted"})
        return httpx.Response(status, json=body)

    def gemini_calls(self) -> int:
        return sum(1 for request in self.requests if request.url.host == GEMINI_HOST)


def make_client(
    script: Script,
    gemini_key: str = "g-key",
    router_key: str = "r-key",
    sleeps: list[float] | None = None,
) -> LLMClient:
    return LLMClient(
        gemini_key,
        ("g1",),
        router_key,
        ("r1",),
        http=httpx.Client(transport=httpx.MockTransport(script)),
        sleep=(sleeps if sleeps is not None else []).append,
    )


@pytest.mark.parametrize(
    ("gemini", "router", "expected"),
    [
        ([(200, GEMINI_OK)], [], {"ok": "gemini"}),
        ([(503, {}), (200, GEMINI_OK)], [], {"ok": "gemini"}),
        ([(429, RATE_7S), (429, RATE_7S), (200, GEMINI_OK)], [(200, ROUTER_OK)], {"ok": "gemini"}),
        ([(429, DAILY_QUOTA)], [(200, ROUTER_OK)], {"ok": "router"}),
        ([(400, {"error": "bad"})], [(200, ROUTER_OK)], {"ok": "router"}),
        ([(200, GEMINI_BAD)], [(200, ROUTER_OK)], {"ok": "router"}),
        ([(200, GEMINI_EMPTY)] * 3, [(200, ROUTER_OK)], {"ok": "router"}),
        ([(500, {})] * 3, [(200, ROUTER_OK)], {"ok": "router"}),
    ],
    ids=[
        "gemini-ok",
        "retry-5xx",
        "429-waits-and-stays-on-model",
        "daily-quota-falls-back",
        "4xx-falls-back",
        "non-json-falls-back",
        "empty-falls-back",
        "5xx-exhausted-falls-back",
    ],
)
def test_complete_json_chain(
    gemini: list[tuple[int, object]], router: list[tuple[int, object]], expected: dict[str, str]
) -> None:
    # Arrange
    client = make_client(Script(gemini, router))
    # Act
    parsed = client.complete_json("system", "user")
    # Assert
    assert parsed == expected, f"получили {parsed}"


@pytest.mark.parametrize(
    ("rate_limited", "expected_sleeps"),
    [
        (RATE_7S, [7.0]),
        ({"error": {"code": 429}}, [60.0]),
        ({"error": {"details": [{"retryDelay": "900s"}]}}, [120.0]),
        ({"error": {"details": [{"retryDelay": "1.5s"}]}}, [1.5]),
    ],
    ids=["retry-info", "default", "capped", "fractional"],
)
def test_rate_limit_wait(rate_limited: object, expected_sleeps: list[float]) -> None:
    # Arrange
    sleeps: list[float] = []
    script = Script([(429, rate_limited), (200, GEMINI_OK)], [])
    client = make_client(script, sleeps=sleeps)
    # Act
    parsed = client.complete_json("system", "user")
    # Assert
    assert parsed == {"ok": "gemini"}, f"получили {parsed}"
    assert sleeps == expected_sleeps, f"паузы {sleeps}"
    assert script.gemini_calls() == 2, "повтор той же модели"


def test_endless_rate_limit_falls_back() -> None:
    # Arrange
    script = Script([(429, RATE_7S)] * (MAX_RATE_LIMIT_WAITS + 1), [(200, ROUTER_OK)])
    client = make_client(script)
    # Act
    parsed = client.complete_json("system", "user")
    # Assert
    assert parsed == {"ok": "router"}, f"получили {parsed}"
    assert script.gemini_calls() == MAX_RATE_LIMIT_WAITS + 1, script.gemini_calls()


def test_daily_quota_skips_model_for_rest_of_run() -> None:
    # Arrange
    script = Script([(429, DAILY_QUOTA), (200, GEMINI_OK)], [(200, ROUTER_OK)] * 2)
    sleeps: list[float] = []
    client = make_client(script, sleeps=sleeps)
    # Act
    first = client.complete_json("system", "user")
    second = client.complete_json("system", "user")
    # Assert
    assert (first, second) == ({"ok": "router"}, {"ok": "router"}), (first, second)
    assert script.gemini_calls() == 1 and sleeps == [], (script.gemini_calls(), sleeps)


def test_complete_json_raises_when_all_fail() -> None:
    # Arrange
    client = make_client(Script([(400, {})], [(400, {})]))
    # Act / Assert
    with pytest.raises(LLMError):
        client.complete_json("system", "user")


def test_keys_only_in_headers() -> None:
    # Arrange
    script = Script([(400, {})], [(200, ROUTER_OK)])
    client = make_client(script, gemini_key="SECRET-G", router_key="SECRET-R")
    # Act
    client.complete_json("system", "user")
    # Assert
    gemini_request, router_request = script.requests
    assert "SECRET" not in str(gemini_request.url), "ключ Gemini не должен попадать в URL"
    assert gemini_request.headers["x-goog-api-key"] == "SECRET-G", "ключ Gemini в заголовке"
    assert router_request.headers["authorization"] == "Bearer SECRET-R", "ключ OpenRouter"
    assert "SECRET" not in json.dumps(json.loads(router_request.content)), "ключ не в теле"


def test_error_logged_on_one_line(caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    client = make_client(Script([(429, RATE_7S), (200, GEMINI_OK)], []))
    # Act
    client.complete_json("system", "user")
    # Assert
    warning = next(rec.getMessage() for rec in caplog.records if "HTTP 429" in rec.getMessage())
    assert warning.endswith("You exceeded your current quota, please check your plan."), warning


@pytest.mark.parametrize(
    ("gemini_key", "router_key", "expected"),
    [("g", "", True), ("", "r", True), ("", "", False)],
    ids=["gemini-only", "router-only", "none"],
)
def test_available(gemini_key: str, router_key: str, expected: bool) -> None:
    # Arrange
    client = make_client(Script([], []), gemini_key=gemini_key, router_key=router_key)
    # Act
    available = client.available()
    # Assert
    assert available is expected, f"available={available}"


@pytest.mark.parametrize(
    ("backoff", "expected_sleeps"),
    [(None, [2.0, 4.0]), (30.0, [30.0, 60.0]), (0.5, [0.5, 1.0])],
    ids=["default", "agents", "short"],
)
def test_server_error_backoff(backoff: float | None, expected_sleeps: list[float]) -> None:
    # Arrange
    script = Script([(503, {}), (503, {}), (200, GEMINI_OK)], [])
    sleeps: list[float] = []
    http = httpx.Client(transport=httpx.MockTransport(script))
    if backoff is None:
        client = LLMClient("g-key", ("g1",), "", (), http=http, sleep=sleeps.append)
    else:
        client = LLMClient(
            "g-key", ("g1",), "", (), http=http, sleep=sleeps.append, retry_backoff_s=backoff
        )
    # Act
    parsed = client.complete_json("system", "user")
    # Assert
    assert parsed == {"ok": "gemini"} and sleeps == expected_sleeps, (parsed, sleeps)


GEMINI_ARRAY = {"candidates": [{"content": {"parts": [{"text": '[{"repo": "a/b"}]'}]}}]}
THREE = '[{"repo": "a/1"}, {"repo": "a/2"}, {"repo": "a/3"}]'
GEMINI_ARRAY3 = {"candidates": [{"content": {"parts": [{"text": THREE}]}}]}


@pytest.mark.parametrize(
    ("answer", "list_key", "router", "expected"),
    [
        (GEMINI_ARRAY, "repos", [], {"repos": [{"repo": "a/b"}]}),
        (
            GEMINI_ARRAY3,
            "repos",
            [],
            {"repos": [{"repo": "a/1"}, {"repo": "a/2"}, {"repo": "a/3"}]},
        ),
        (GEMINI_ARRAY, "items", [], {"items": [{"repo": "a/b"}]}),
        # без list_key поведение прежнее, как у ежедневной разметки: из массива
        # в один элемент берётся сам элемент, из нескольких — следующая модель
        (GEMINI_ARRAY, None, [], {"repo": "a/b"}),
        (GEMINI_ARRAY3, None, [(200, ROUTER_OK)], {"ok": "router"}),
    ],
    ids=[
        "single-item-wrapped",
        "several-items-wrapped",
        "any-key",
        "without-key-single-item",
        "without-key-several-fall-back",
    ],
)
def test_top_level_array(
    answer: object,
    list_key: str | None,
    router: list[tuple[int, object]],
    expected: dict[str, object],
) -> None:
    # Arrange
    script = Script([(200, answer)], router)
    client = make_client(script)
    # Act
    parsed = client.complete_json("system", "user", list_key=list_key)
    # Assert
    assert parsed == expected, f"получили {parsed}"
    assert script.gemini_calls() == 1, "массив не повод повторять модель"


def test_object_answer_ignores_list_key() -> None:
    # Arrange
    client = make_client(Script([(200, GEMINI_OK)], []))
    # Act
    parsed = client.complete_json("system", "user", list_key="repos")
    # Assert
    assert parsed == {"ok": "gemini"}, f"объект берётся как есть: {parsed}"
