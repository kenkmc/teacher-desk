"""Lightweight runtime i18n helper supporting zh/en lookup from source or packaged builds."""

from __future__ import annotations

import json
from pathlib import Path

from teacher_desk.language import is_english

_catalog: dict[str, str] = {}


def set_catalog(mapping: dict[str, str]) -> None:
    _catalog.clear()
    _catalog.update(mapping)


def load_catalog_json(path: Path) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        set_catalog({str(k): str(v) for k, v in data.items()})


def t(text: str, **kwargs: object) -> str:
    """Translate a Traditional Chinese source string when English mode is active."""
    template = _catalog.get(text, text) if is_english() else text
    return template.format(**kwargs) if kwargs else template
