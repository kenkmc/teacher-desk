"""Shared constants and data structures for timetable import."""

from __future__ import annotations

import re
from dataclasses import dataclass

WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
DAY_ALIASES = {
    "一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6,
    "mon": 0, "monday": 0, "tue": 1, "tuesday": 1, "wed": 2, "wednesday": 2,
    "thu": 3, "thursday": 3, "fri": 4, "friday": 4, "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
    "mo": 0, "tu": 1, "we": 2, "th": 3, "fr": 4, "sa": 5, "su": 6,
}
DAY_PATTERN = re.compile(
    r"星期[一二三四五六日天]|[週周][一二三四五六日天]|"
    r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun|mo|tu|we|th|fr|sa|su)\b",
    re.IGNORECASE,
)
TIME_PATTERN = re.compile(r"(?<!\d)([0-2]?\d)\s*[:：.]\s*([0-5]\d)(?!\d)")
SPAN_PATTERN = re.compile(
    r"(?<!\d)([0-2]?\d\s*[:：.]\s*[0-5]\d)\s*(?:-|–|—|~|～|至|到)\s*"
    r"([0-2]?\d\s*[:：.]\s*[0-5]\d)(?!\d)"
)
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}


@dataclass(frozen=True)
class SuggestedEntry:
    weekday: int
    start_time: str
    end_time: str
    title: str
    location: str = ""
    enabled: bool = True

