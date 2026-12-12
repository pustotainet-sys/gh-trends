from __future__ import annotations

import json

import httpx
import pytest

from ghtrends.llm import LLMClient, LLMError

GEMINI_OK = {"candidates": [{"content": {"parts": [{"text": '{"ok": "gemini"}'}]}}]}
ROUTER_OK = {"choices": [{"message": {"content": '```json\n{"ok": "router"}\n```'}}]}
GEMINI_BAD = {"candidates": [{"content": {"parts": [{"text": "not json"}]}}]}
GEMINI_EMPTY: dict[str, list[object]] = {"candidates": []}
QUOTA_7S = {
    "error": {
        "code": 429,
        "message": "You exceeded your current quota,\n  please check your plan.",
        "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}],
    }
}


class FakeTime:
    """Часы, которые сдвигает sleep: паузы после 429 проверяются без ожидания."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def clock(self) -> float:
        return self.now


class Script:
    """Отвечает заранее заданной последовательностью и запоминает запросы."""

    def __init__(self, gemini: list[tuple[int, object]], router: list[tuple[int, object]]) -> None:
        self.gemini = gemini
        self.router = router
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        queue = self.gemini if "googleapis" in request.url.host else self.router
        status, body = queue.pop(0) if queue else (500, {"error": "exhausted"})
        return httpx.Response(status, json=body)


def make_client(
    script: Script,
    gemini_key: str = "g-key",
    router_key: str = "r-key",
    fake_time: FakeTime | None = None,
) -> LLMClient:
    timer = fake_time or FakeTime()
    return LLMClient(
        gemini_key,
        ("g1",),
        router_key,
        ("r1",),
        http=httpx.Client(transport=httpx.MockTransport(script)),
        sleep=timer.sleep,
        clock=timer.clock,
    )


@pytest.mark.parametrize(
    ("gemini", "router", "expected"),
    [
        ([(200, GEMINI_OK)], [], {"ok": "gemini"}),
        ([(503, {}), (200, GEMINI_OK)], [], {"ok": "gemini"}),
        ([(429, QUOTA_7S)], [(200, ROUTER_OK)], {"ok": "router"}),
        ([(400, {"error": "bad"})], [(200, ROUTER_OK)], {"ok": "router"}),
        ([(200, GEMINI_BAD)], [(200, ROUTER_OK)], {"ok": "router"}),
        ([(200, GEMINI_EMPTY)] * 3, [(200, ROUTER_OK)], {"ok": "router"}),
        ([(500, {})] * 3, [(200, ROUTER_OK)], {"ok": "router"}),
    ],
    ids=[
        "gemini-ok",
        "retry-5xx",
        "429-falls-back-at-once",
        "4xx-falls-back",
        "non-json-falls-back",
        "empty-falls-back",
        "retries-exhausted",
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
    ("gemini", "router_key", "expected_sleeps", "expected_gemini_calls"),
    [
        ([(429, QUOTA_7S), (200, GEMINI_OK)], "", [7.0], 2),
        ([(429, {}), (200, GEMINI_OK)], "", [60.0], 2),
        (
            [(429, {"error": {"details": [{"retryDelay": "900s"}]}}), (200, GEMINI_OK)],
            "",
            [120.0],
            2,
        ),
    ],
    ids=["retry-info-delay", "default-delay", "delay-capped"],
)
def test_waits_when_every_model_cools_down(
    gemini: list[tuple[int, object]],
    router_key: str,
    expected_sleeps: list[float],
    expected_gemini_calls: int,
) -> None:
    # Arrange
    script = Script(gemini, [])
    timer = FakeTime()
    client = make_client(script, router_key=router_key, fake_time=timer)
    # Act
    parsed = client.complete_json("system", "user")
    # Assert
    assert parsed == {"ok": "gemini"}, f"получили {parsed}"
    assert timer.sleeps == expected_sleeps, f"паузы {timer.sleeps}"
    assert len(script.requests) == expected_gemini_calls, f"запросов {len(script.requests)}"


def test_cooled_model_is_skipped_until_pause_ends() -> None:
    # Arrange
    script = Script([(429, QUOTA_7S), (200, GEMINI_OK)], [(200, ROUTER_OK), (200, ROUTER_OK)])
    timer = FakeTime()
    client = make_client(script, fake_time=timer)
    # Act
    first = client.complete_json("system", "user")
    second = client.complete_json("system", "user")
    timer.now += 8
    third = client.complete_json("system", "user")
    # Assert
    hosts = [request.url.host for request in script.requests]
    assert (first, second, third) == ({"ok": "router"}, {"ok": "router"}, {"ok": "gemini"}), (
        first,
        second,
        third,
    )
    assert hosts.count("generativelanguage.googleapis.com") == 2, hosts


def test_error_logged_on_one_line(caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    client = make_client(Script([(429, QUOTA_7S)], [(200, ROUTER_OK)]))
    # Act
    client.complete_json("system", "user")
    # Assert
    warning = next(rec.getMessage() for rec in caplog.records if "HTTP 429" in rec.getMessage())
    assert warning.endswith("You exceeded your current quota, please check your plan."), warning
