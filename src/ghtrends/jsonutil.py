"""Сужение типов для JSON из внешних API и ответов LLM."""

from __future__ import annotations

import json
import re

_FENCE = re.compile(r"^```(?:json)?|```$", flags=re.MULTILINE)
_OBJECT = re.compile(r"\{.*\}", flags=re.DOTALL)
_ARRAY = re.compile(r"\[.*\]", flags=re.DOTALL)


def as_dict(obj: object) -> dict[str, object]:
    if isinstance(obj, dict):
        return {str(key): val for key, val in obj.items()}
    return {}


def as_list(obj: object) -> list[object]:
    return list(obj) if isinstance(obj, list) else []


def as_str(obj: object) -> str:
    return obj if isinstance(obj, str) else ""


def as_int(obj: object) -> int:
    if isinstance(obj, bool):
        return 0
    return obj if isinstance(obj, int) else 0


def parse_json_object(text: str) -> dict[str, object] | None:
    """JSON-объект из ответа модели: снимает ```-ограждения и лишний текст вокруг."""
    cleaned = _FENCE.sub("", text.strip()).strip()
    for candidate in (cleaned, _first_object(cleaned)):
        if not candidate:
            continue
        try:
            parsed: object = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return as_dict(parsed)
    return None


def parse_json_array(text: str) -> list[object] | None:
    """JSON-массив верхнего уровня из ответа модели: так же снимает ограждения и лишний текст.

    Верхний уровень определяет первая скобка: у `{"repos": [...]}` массив вложенный,
    и это не массив, а объект.
    """
    cleaned = _FENCE.sub("", text.strip()).strip()
    first = next((char for char in cleaned if char in "[{"), "")
    if first != "[":
        return None
    match = _ARRAY.search(cleaned)
    for candidate in (cleaned, match.group(0) if match else ""):
        if not candidate:
            continue
        try:
            parsed: object = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, list):
            return parsed
    return None


def _first_object(text: str) -> str:
    match = _OBJECT.search(text)
    return match.group(0) if match else ""
