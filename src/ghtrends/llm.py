"""LLM с цепочкой фолбэков: Gemini → OpenRouter, до трёх попыток на модель.

Ключи уходят только в заголовках запросов и никогда не пишутся в лог.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable

import httpx

from ghtrends.jsonutil import as_dict, as_list, as_str, parse_json_object

log = logging.getLogger(__name__)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
PROVIDER_GEMINI = "gemini"
PROVIDER_OPENROUTER = "openrouter"
MAX_ATTEMPTS_PER_MODEL = 3
MAX_OUTPUT_TOKENS = 16384
TIMEOUT_S = 180.0
ERROR_BODY_CHARS = 200
RETRY_BACKOFF_S = 2.0
TOO_MANY_REQUESTS = 429
SERVER_ERROR_STATUS = 500
DEFAULT_COOLDOWN_S = 60.0
MAX_COOLDOWN_S = 120.0
RETRY_DELAY = re.compile(r"^(\d+(?:\.\d+)?)s$")


class LLMError(RuntimeError):
    """Ни одна модель не дала пригодный ответ."""


class LLMClient:
    def __init__(
        self,
        gemini_key: str,
        gemini_models: tuple[str, ...],
        openrouter_key: str,
        openrouter_models: tuple[str, ...],
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._gemini_key = gemini_key
        self._gemini_models = gemini_models
        self._openrouter_key = openrouter_key
        self._openrouter_models = openrouter_models
        self._http = http if http is not None else httpx.Client(timeout=TIMEOUT_S)
        self._sleep = sleep
        self._clock = clock
        # модель упёрлась в лимит (429) — до этого момента её пропускаем
        self._cooldown_until: dict[str, float] = {}

    def close(self) -> None:
        self._http.close()

    def available(self) -> bool:
        return bool(self._gemini_key or self._openrouter_key)

    def complete_json(self, system: str, user: str) -> dict[str, object]:
        """JSON-объект от первой модели цепочки, которая ответила корректно.

        Модели на паузе после 429 пропускаются. Если пауза мешает всем оставшимся,
        клиент дожидается ближайшей и проходит цепочку ещё раз.
        """
        parsed = self._pass(system, user)
        if parsed is None:
            wait = self._earliest_cooldown()
            if wait is not None:
                log.info("все модели на паузе после 429, жду %.0f с", wait)
                self._sleep(wait)
                parsed = self._pass(system, user)
        if parsed is None:
            raise LLMError("ни одна модель не вернула корректный JSON")
        return parsed

    def _pass(self, system: str, user: str) -> dict[str, object] | None:
        for provider, model in self._chain():
            if self._cooldown_until.get(model, 0.0) > self._clock():
                continue
            parsed = self._try_model(provider, model, system, user)
            if parsed is not None:
                return parsed
        return None

    def _earliest_cooldown(self) -> float | None:
        now = self._clock()
        waits = [until - now for until in self._cooldown_until.values() if until > now]
        return min(waits) if waits else None

    def _chain(self) -> list[tuple[str, str]]:
        chain: list[tuple[str, str]] = []
        if self._gemini_key:
            chain.extend((PROVIDER_GEMINI, model) for model in self._gemini_models)
        if self._openrouter_key:
            chain.extend((PROVIDER_OPENROUTER, model) for model in self._openrouter_models)
        return chain

    def _try_model(
        self, provider: str, model: str, system: str, user: str
    ) -> dict[str, object] | None:
        for attempt in range(1, MAX_ATTEMPTS_PER_MODEL + 1):
            retry_left = attempt < MAX_ATTEMPTS_PER_MODEL
            try:
                text = self._call(provider, model, system, user)
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                log.warning(
                    "%s %s: HTTP %s %s", provider, model, status, _error_message(exc.response)
                )
                if status == TOO_MANY_REQUESTS:
                    cooldown = _retry_delay(exc.response)
                    self._cooldown_until[model] = self._clock() + cooldown
                    log.info("%s %s: пауза %.0f с, следующая модель", provider, model, cooldown)
                    return None
                if retry_left and _transient(status):
                    self._sleep(RETRY_BACKOFF_S * attempt)
                    continue
                return None
            except (httpx.TransportError, LLMError) as exc:
                log.warning("%s %s: %s %s", provider, model, type(exc).__name__, exc)
                if retry_left:
                    self._sleep(RETRY_BACKOFF_S * attempt)
                    continue
                return None
            parsed = parse_json_object(text)
            if parsed is None:
                log.warning("%s %s: ответ не JSON, следующая модель", provider, model)
                return None
            log.info("%s %s: ответ получен", provider, model)
            return parsed
        return None

    def _call(self, provider: str, model: str, system: str, user: str) -> str:
        if provider == PROVIDER_GEMINI:
            return self._call_gemini(model, system, user)
        return self._call_openrouter(model, system, user)

    def _call_gemini(self, model: str, system: str, user: str) -> str:
        response = self._http.post(
            GEMINI_URL.format(model=model),
            headers={"x-goog-api-key": self._gemini_key},
            json={
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {
                    "temperature": 0,
                    "maxOutputTokens": MAX_OUTPUT_TOKENS,
                    "responseMimeType": "application/json",
                },
            },
        )
        response.raise_for_status()
        candidates = as_list(as_dict(response.json()).get("candidates"))
        content = as_dict(as_dict(candidates[0] if candidates else None).get("content"))
        text = "".join(as_str(as_dict(part).get("text")) for part in as_list(content.get("parts")))
        if not text.strip():
            raise LLMError("пустой ответ")
        return text

    def _call_openrouter(self, model: str, system: str, user: str) -> str:
        response = self._http.post(
            OPENROUTER_URL,
            headers={"Authorization": f"Bearer {self._openrouter_key}"},
            json={
                "model": model,
                "temperature": 0,
                "max_tokens": MAX_OUTPUT_TOKENS,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
        )
        response.raise_for_status()
        choices = as_list(as_dict(response.json()).get("choices"))
        message = as_dict(as_dict(choices[0] if choices else None).get("message"))
        text = as_str(message.get("content"))
        if not text.strip():
            raise LLMError("пустой ответ")
        return text


def _transient(status: int) -> bool:
    return status >= SERVER_ERROR_STATUS


def _error_body(response: httpx.Response) -> dict[str, object]:
    try:
        body: object = response.json()
    except ValueError:
        return {}
    return as_dict(as_dict(body).get("error"))


def _error_message(response: httpx.Response) -> str:
    """Одна строка вместо многострочного JSON ошибки."""
    message = as_str(_error_body(response).get("message")) or response.text
    return " ".join(message.split())[:ERROR_BODY_CHARS]


def _retry_delay(response: httpx.Response) -> float:
    """Пауза из RetryInfo Gemini или заголовка retry-after, иначе по умолчанию."""
    for detail in as_list(_error_body(response).get("details")):
        match = RETRY_DELAY.match(as_str(as_dict(detail).get("retryDelay")))
        if match:
            return min(float(match.group(1)), MAX_COOLDOWN_S)
    header = response.headers.get("retry-after", "")
    if header.isdigit():
        return min(float(header), MAX_COOLDOWN_S)
    return DEFAULT_COOLDOWN_S
