from __future__ import annotations

import json

import httpx
import pytest

from ghtrends.llm import LLMClient, LLMError

GEMINI_OK = {"candidates": [{"content": {"parts": [{"text": '{"ok": "gemini"}'}]}}]}
ROUTER_OK = {"choices": [{"message": {"content": '```json\n{"ok": "router"}\n```'}}]}
GEMINI_BAD = {"candidates": [{"content": {"parts": [{"text": "not json"}]}}]}
GEMINI_EMPTY: dict[str, list[object]] = {"candidates": []}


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


def make_client(script: Script, gemini_key: str = "g-key", router_key: str = "r-key") -> LLMClient:
    return LLMClient(
        gemini_key,
        ("g1",),
        router_key,
        ("r1",),
        http=httpx.Client(transport=httpx.MockTransport(script)),
        sleep=lambda _: None,
    )


@pytest.mark.parametrize(
    ("gemini", "router", "expected"),
    [
        ([(200, GEMINI_OK)], [], {"ok": "gemini"}),
        ([(503, {}), (200, GEMINI_OK)], [], {"ok": "gemini"}),
        ([(429, {}), (429, {}), (200, GEMINI_OK)], [], {"ok": "gemini"}),
        ([(400, {"error": "bad"})], [(200, ROUTER_OK)], {"ok": "router"}),
        ([(200, GEMINI_BAD)], [(200, ROUTER_OK)], {"ok": "router"}),
        ([(200, GEMINI_EMPTY)] * 3, [(200, ROUTER_OK)], {"ok": "router"}),
        ([(500, {})] * 3, [(200, ROUTER_OK)], {"ok": "router"}),
    ],
    ids=[
        "gemini-ok",
        "retry-5xx",
        "retry-429",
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
