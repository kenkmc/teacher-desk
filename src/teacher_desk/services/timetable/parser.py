"""Parse extracted timetable text and TSV grids into structured SuggestedEntry items."""

from __future__ import annotations

import csv
import io
import re

from teacher_desk.services.timetable.constants import (
    DAY_ALIASES,
    DAY_PATTERN,
    SPAN_PATTERN,
    TIME_PATTERN,
    WEEKDAYS,
    SuggestedEntry,
)

def _weekday(value: str) -> int | None:
    cleaned = value.strip().lower().replace(" ", "")
    if cleaned in DAY_ALIASES:
        return DAY_ALIASES[cleaned]
    if cleaned.startswith(("星期", "週", "周")):
        return DAY_ALIASES.get(cleaned[-1])
    return None


def _clock(value: str) -> str | None:
    match = TIME_PATTERN.fullmatch(value.strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    return f"{hour:02d}:{minute:02d}" if hour < 24 else None


def _span(value: str) -> tuple[str, str] | None:
    cleaned = re.sub(r"[:：]{2,}", ":", value)
    cleaned = re.sub(r"([-–—~～])\s*:(?=\s*[0-2]?\d\s*[:：.])", r"\1", cleaned)
    cleaned = re.sub(r"([-–—~～]){2,}", r"\1", cleaned)
    match = SPAN_PATTERN.search(cleaned)
    if not match:
        return None
    start, end = _clock(match.group(1)), _clock(match.group(2))
    if start and end and start < end:
        return start, end
    return None


def _header_kind(value: str) -> str:
    text = value.strip().lower().replace(" ", "")
    if text in {"星期", "週", "周", "日期", "day", "weekday"}:
        return "day"
    if text in {"開始", "開始時間", "上課", "start", "starttime"}:
        return "start"
    if text in {"結束", "結束時間", "下課", "end", "endtime"}:
        return "end"
    if text in {"時間", "時段", "節次時間", "time", "period"}:
        return "period"
    if text in {"科目", "課堂", "課程", "內容", "subject", "lesson", "title"}:
        return "title"
    if text in {"班別", "班級", "class", "group"}:
        return "class"
    if text in {"課室", "教室", "地點", "room", "location"}:
        return "location"
    if text in {"啟用", "enabled"}:
        return "enabled"
    return ""


def _table_entries(rows: list[list[str]]) -> list[SuggestedEntry]:
    for header_index, header in enumerate(rows[:5]):
        fields = {_header_kind(cell): index for index, cell in enumerate(header) if _header_kind(cell)}
        if "day" in fields and ("period" in fields or {"start", "end"} <= fields.keys()):
            entries = []
            for row in rows[header_index + 1:]:
                def value(key: str) -> str:
                    index = fields.get(key, -1)
                    return row[index].strip() if 0 <= index < len(row) else ""

                weekday = _weekday(value("day"))
                times = _span(value("period")) if "period" in fields else None
                if times is None and "start" in fields and "end" in fields:
                    start, end = _clock(value("start")), _clock(value("end"))
                    times = (start, end) if start and end and start < end else None
                title = " ".join(part for part in (value("title"), value("class")) if part)
                if weekday is not None and times and title:
                    enabled = value("enabled").lower() not in {"0", "否", "false", "no"}
                    entries.append(SuggestedEntry(weekday, *times, title, value("location"), enabled))
            return entries

        day_columns = {index: day for index, cell in enumerate(header) if (day := _weekday(cell)) is not None}
        if len(day_columns) >= 2:
            # OCR sometimes reads adjacent weekday headers as the same character.
            previous_day: int | None = None
            for index in sorted(day_columns):
                if previous_day is not None and day_columns[index] == previous_day and previous_day < 6:
                    day_columns[index] = previous_day + 1
                previous_day = day_columns[index]
            entries = []
            for row in rows[header_index + 1:]:
                period = next((_span(cell) for index, cell in enumerate(row) if index not in day_columns and _span(cell)), None)
                if not period:
                    start_column = next((index for index, cell in enumerate(header) if _header_kind(cell) == "start"), None)
                    end_column = next((index for index, cell in enumerate(header) if _header_kind(cell) == "end"), None)
                    if start_column is not None and end_column is not None:
                        start = _clock(row[start_column]) if start_column < len(row) else None
                        end = _clock(row[end_column]) if end_column < len(row) else None
                        period = (start, end) if start and end and start < end else None
                if not period:
                    times = [
                        _clock(match.group())
                        for index, cell in enumerate(row) if index not in day_columns
                        for match in TIME_PATTERN.finditer(cell)
                    ]
                    if len(times) == 2 and times[0] and times[1] and times[0] < times[1]:
                        period = (times[0], times[1])
                if not period:
                    continue
                for index, weekday in day_columns.items():
                    if index < len(row) and row[index].strip():
                        parts = [part.strip() for part in row[index].splitlines() if part.strip()]
                        title = " ".join(parts[:1])
                        location = " ".join(parts[1:])
                        entries.append(SuggestedEntry(weekday, *period, title, location))
            return entries
    return []


def _line_entry(line: str) -> SuggestedEntry | None:
    day_match = DAY_PATTERN.search(line)
    period = _span(line)
    if not day_match or not period:
        return None
    weekday = _weekday(day_match.group())
    if weekday is None:
        return None
    title = DAY_PATTERN.sub("", line, count=1)
    title = SPAN_PATTERN.sub("", title, count=1).strip(" \t:：-–—|,，")
    title = " ".join(title.split())
    return SuggestedEntry(weekday, *period, title) if title else None


def parse_timetable_text(text: str) -> list[SuggestedEntry]:
    entries: list[SuggestedEntry] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        if not block.strip():
            continue
        rows = list(csv.reader(io.StringIO(block), delimiter="\t"))
        parsed = _table_entries(rows)
        if parsed:
            entries.extend(parsed)
        else:
            entries.extend(entry for line in block.splitlines() if (entry := _line_entry(line)))
    return sorted(set(entries), key=lambda item: (item.weekday, item.start_time, item.title))
