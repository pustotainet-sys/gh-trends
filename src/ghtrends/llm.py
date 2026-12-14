"""LLM: работа сосредоточена на первой (сильной) модели цепочки.

На 429 ждём столько, сколько попросил сервер, и повторяем ту же модель. К следующей
модели переходим только при серьёзных сбоях: исчерпана суточная квота, ошибка 4xx,
ответ не JSON, повторяющиеся 5xx и сетевые ошибки.

Ключи уходят только в заголовках запросов и никогда не пишутся в лог.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable

import httpx

from ghtrends.jsonutil import as_dict, as_list, as_str, parse_json_array, parse_json_object

log = logging.getLogger(__name__)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
PROVIDER_GEMINI = "gemini"
PROVIDER_OPENROUTER = "openrouter"
MAX_ATTEMPTS_PER_MODEL = 3
MAX_OUTPUT_TOKENS = 16384
TIMEOUT_S = 300.0  # батч из 20 README и запрос таксономии отвечают долго
ERROR_BODY_CHARS = 200
RETRY_BACKOFF_S = 2.0
TOO_MANY_REQUESTS = 429
SERVER_ERROR_STATUS = 500
DEFAULT_RATE_LIMIT_WAIT_S = 60.0
MAX_RATE_LIMIT_WAIT_S = 120.0
MAX_RATE_LIMIT_WAITS = 10  # дальше лимит не отпускает — считаем сбоем модели
DAILY_QUOTA_MARKER = "perday"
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
        retry_backoff_s: float = RETRY_BACKOFF_S,
    ) -> None:
        self._gemini_key = gemini_key
        self._gemini_models = gemini_models
        self._openrouter_key = openrouter_key
        self._openrouter_models = openrouter_models
        self._http = http if http is not None else httpx.Client(timeout=TIMEOUT_S)
        self._sleep = sleep
        # пауза между повторами при 5xx и сетевых сбоях растёт с номером попытки
        self._retry_backoff_s = retry_backoff_s
        # модели с исчерпанной суточной квотой: до конца прогона не вызываем
        self._exhausted: set[str] = set()

    def close(self) -> None:
        self._http.close()

    def available(self) -> bool:
        return bool(self._gemini_key or self._openrouter_key)

    def complete_json(
        self, system: str, user: str, list_key: str | None = None
    ) -> dict[str, object]:
        """JSON-объект от первой модели цепочки, которая ответила корректно.

        list_key — если ждём объект с одним списком (`{"repos": [...]}`), а модель вернула
        сам список, он принимается как значение этого ключа: содержание при этом верное,
        терять из-за обёртки запрос не нужно. Без list_key массив — некорректный ответ.
        """
        for provider, model in self._chain():
            if model in self._exhausted:
                continue
            parsed = self._try_model(provider, model, system, user, list_key)
            if parsed is not None:
                return parsed
        raise LLMError("ни одна модель не вернула корректный JSON")

    def _chain(self) -> list[tuple[str, str]]:
        chain: list[tuple[str, str]] = []
        if self._gemini_key:
            chain.extend((PROVIDER_GEMINI, model) for model in self._gemini_models)
        if self._openrouter_key:
            chain.extend((PROVIDER_OPENROUTER, model) for model in self._openrouter_models)
        return chain

    def _try_model(
        self, provider: str, model: str, system: str, user: str, list_key: str | None
    ) -> dict[str, object] | None:
        attempt = 0
        rate_limit_waits = 0
        while True:
            try:
                text = self._call(provider, model, system, user)
            except httpx.HTTPStatusError as exc:
                response = exc.response
                status = response.status_code
                log.warning("%s %s: HTTP %s %s", provider, model, status, _error_message(response))
                if status == TOO_MANY_REQUESTS:
                    if _daily_quota_exhausted(response):
                        log.warning("%s %s: суточная квота исчерпана", provider, model)
                        self._exhausted.add(model)
                        return None
                    rate_limit_waits += 1
                    if rate_limit_waits > MAX_RATE_LIMIT_WAITS:
                        return None
                    wait = _retry_delay(response)
                    log.info("%s %s: лимит запросов, жду %.0f с", provider, model, wait)
                    self._sleep(wait)
                    continue
                attempt += 1
                if attempt < MAX_ATTEMPTS_PER_MODEL and _transient(status):
                    self._sleep(self._retry_backoff_s * attempt)
                    continue
                return None
            except (httpx.TransportError, LLMError) as exc:
                log.warning("%s %s: %s %s", provider, model, type(exc).__name__, exc)
                attempt += 1
                if attempt < MAX_ATTEMPTS_PER_MODEL:
                    self._sleep(self._retry_backoff_s * attempt)
                    continue
                return None
            # массив проверяется первым: из `[{...}]` разбор объекта вырезал бы первый элемент
            wrapped = _wrapped_array(text, list_key, provider, model) if list_key else None
            parsed = wrapped if wrapped is not None else parse_json_object(text)
            if parsed is None:
                log.warning("%s %s: ответ не JSON, следующая модель", provider, model)
                return None
            log.info("%s %s: ответ получен", provider, model)
            return parsed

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


def _wrapped_array(text: str, list_key: str, provider: str, model: str) -> dict[str, object] | None:
    items = parse_json_array(text)
    if items is None:
        return None
    log.info("%s %s: ответ массивом, принят как %s", provider, model, list_key)
    return {list_key: items}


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
            return min(float(match.group(1)), MAX_RATE_LIMIT_WAIT_S)
    header = response.headers.get("retry-after", "")
    if header.isdigit():
        return min(float(header), MAX_RATE_LIMIT_WAIT_S)
    return DEFAULT_RATE_LIMIT_WAIT_S


def _daily_quota_exhausted(response: httpx.Response) -> bool:
    """Gemini помечает суточные квоты в QuotaFailure: quotaId вида ...PerDay..."""
    for detail in as_list(_error_body(response).get("details")):
        for violation in as_list(as_dict(detail).get("violations")):
            if DAILY_QUOTA_MARKER in as_str(as_dict(violation).get("quotaId")).casefold():
                return True
    return False
