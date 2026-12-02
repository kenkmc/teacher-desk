"""Tesseract runner, ruled-table grid detection, and positioned OCR grid reconstruction."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from teacher_desk.services.timetable.constants import DAY_PATTERN, SPAN_PATTERN, TIME_PATTERN, WEEKDAYS
from teacher_desk.services.timetable.office import _rows_text
from teacher_desk.services.timetable.parser import _clock, _span, _weekday, parse_timetable_text

def find_tesseract() -> Path | None:
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        bundled = Path(bundle_root) / "tesseract" / "tesseract.exe"
        if bundled.is_file():
            return bundled
    found = shutil.which("tesseract")
    if found:
        return Path(found)
    for path in (
        Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
        Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
    ):
        if path.is_file():
            return path
    return None


def _run_tesseract(tesseract: Path, path: Path, languages: str, page_mode: int) -> str:
    result = subprocess.run(
        [str(tesseract), str(path), "stdout", "-l", languages, "--psm", str(page_mode)],
        capture_output=True, encoding="utf-8", errors="replace", timeout=120, check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "OCR 讀取失敗")
    return result.stdout.strip()


def _grid_boundaries(path: Path) -> tuple[list[int], list[int]] | None:
    """Find long ruled lines so OCR can read timetable cells separately."""
    from PIL import Image

    with Image.open(path) as source:
        original_width, original_height = source.size
        image = source.convert("L")
        image.thumbnail((1800, 1800))
    width, height = image.size
    pixels = image.tobytes()
    column_counts = [0] * width
    row_counts = [0] * height
    for y in range(height):
        row = pixels[y * width:(y + 1) * width]
        for x, value in enumerate(row):
            if value < 150:
                row_counts[y] += 1
                column_counts[x] += 1

    def centers(counts: list[int], minimum: int) -> list[int]:
        found = [index for index, count in enumerate(counts) if count >= minimum]
        groups: list[list[int]] = []
        for index in found:
            if not groups or index > groups[-1][-1] + 1:
                groups.append([])
            groups[-1].append(index)
        return [round(sum(group) / len(group)) for group in groups]

    xs = centers(column_counts, round(height * 0.65))
    ys = centers(row_counts, round(width * 0.65))
    if not (3 <= len(xs) <= 15 and 3 <= len(ys) <= 30):
        return None
    xs = [round(x * original_width / width) for x in xs]
    ys = [round(y * original_height / height) for y in ys]
    if any(right - left < 35 for left, right in zip(xs, xs[1:])):
        return None
    if any(bottom - top < 30 for top, bottom in zip(ys, ys[1:])):
        return None
    return xs, ys


def _weekly_grid_boundaries(path: Path) -> tuple[list[int], list[int]] | None:
    """Find the time column and weekday columns of a ruled weekly timetable.

    The time column has every row line; lesson columns may omit a line when a
    lesson spans two periods, so their horizontal projections cannot be used.
    """
    from PIL import Image

    with Image.open(path) as source:
        image = source.convert("L")
    width, height = image.size
    pixels = image.tobytes()
    threshold = 210  # photographed light-grey grid lines are still visible

    def centers(counts: list[int], minimum: int) -> list[int]:
        runs: list[list[int]] = []
        for index, count in enumerate(counts):
            if count < minimum:
                continue
            if not runs or index > runs[-1][-1] + 1:
                runs.append([])
            runs[-1].append(index)
        return [round(sum(run) / len(run)) for run in runs]

    x_counts = [0] * width
    margin = round(width * 0.012)
    for y in range(height):
        row = pixels[y * width:(y + 1) * width]
        for x in range(margin, width - margin):
            if row[x] < threshold:
                x_counts[x] += 1
    xs = [x for x in centers(x_counts, round(height * 0.5)) if margin < x < width - margin]
    if not 4 <= len(xs) <= 9:
        return None
    if any(right - left < width * 0.04 for left, right in zip(xs, xs[1:])):
        return None

    # The first vertical rule is continuous from the table top to bottom.
    runs: list[list[int]] = []
    for y in range(height):
        if pixels[y * width + xs[0]] >= threshold:
            continue
        if not runs or y > runs[-1][-1] + 1:
            runs.append([])
        runs[-1].append(y)
    if not runs:
        return None
    table_run = max(runs, key=len)
    if len(table_run) < height * 0.4:
        return None
    left, right = xs[0] + 4, xs[1] - 4
    y_counts = [0] * height
    for y in range(table_run[0], table_run[-1] + 1):
        row = pixels[y * width:(y + 1) * width]
        y_counts[y] = sum(row[x] < threshold for x in range(left, right))
    ys = [y for y in centers(y_counts, round((right - left) * 0.75))
          if table_run[0] - 2 <= y <= table_run[-1] + 2]
    if not 5 <= len(ys) <= 30:
        return None
    if any(bottom - top < height * 0.015 for top, bottom in zip(ys, ys[1:])):
        return None
    return xs, ys


def _native_pdf_periods(text: str, expected: int) -> list[tuple[str, tuple[str, str]]] | None:
    """Use the PDF's precise printed times even when its Chinese font is broken."""
    lines = text.splitlines()
    periods = [
        (line.strip(), span)
        for index, line in enumerate(lines[:-1])
        if re.fullmatch(r"\d{1,2}|Recess\d+|Lunch", line.strip(), re.IGNORECASE)
        if (span := _span(lines[index + 1])) is not None
    ]
    return periods if len(periods) == expected else None


def _weekly_grid_text(
    path: Path, words: list[dict[str, object]] | None = None, native_text: str = "",
) -> str:
    """Build editable reminder rows from lesson cells, including merged periods."""
    bounds = _weekly_grid_boundaries(path)
    if bounds is None:
        return ""
    from PIL import Image

    xs, ys = bounds
    with Image.open(path) as source:
        image = source.convert("RGB")
    width, height = image.size
    grey = image.convert("L").tobytes()
    tesseract = find_tesseract()
    available = ""
    if tesseract:
        available = subprocess.run(
            [str(tesseract), "--list-langs"], capture_output=True, encoding="utf-8", errors="replace",
            timeout=15, check=False,
        ).stdout
    language_names = set(available.splitlines())
    header_language = "eng" if "eng" in language_names else None
    # A single Traditional Chinese model reads mixed Chinese/Latin aSc cells
    # more reliably than Tesseract's competing Chinese and English models.
    cell_languages = "chi_tra" if "chi_tra" in language_names else "eng" if "eng" in language_names else ""

    def words_in_box(left: int, top: int, right: int, bottom: int) -> str:
        if not words:
            return ""
        selected = [word for word in words if left + 2 < float(word["x"]) * width < right - 2
                    and top + 2 < float(word["y"]) * height < bottom - 2]
        lines: list[list[dict[str, object]]] = []
        for word in sorted(selected, key=lambda item: (float(item["y"]), float(item["x"]))):
            if not lines or float(word["y"]) - float(lines[-1][0]["y"]) > 0.015:
                lines.append([])
            lines[-1].append(word)
        return "\n".join(
            " ".join(str(word["text"]) for word in sorted(line, key=lambda item: float(item["x"])))
            for line in lines
        )

    with tempfile.TemporaryDirectory() as directory:
        crop_path = Path(directory) / "cell.png"

        def ocr_box(left: int, top: int, right: int, bottom: int, languages: str, psm: int) -> str:
            if not tesseract or not languages or right - left < 10 or bottom - top < 10:
                return ""
            crop = image.crop((left, top, right, bottom))
            factor = 3 if width < 1600 else 2 if width < 2400 else 1
            if factor > 1:
                crop = crop.resize((crop.width * factor, crop.height * factor), Image.Resampling.LANCZOS)
            crop.save(crop_path)
            return _run_tesseract(tesseract, crop_path, languages, psm)

        owner = ocr_box(round(width * 0.32), 4, round(width * 0.68), ys[0] - 4,
                        "chi_tra" if "chi_tra" in language_names else "", 7).strip()
        if not (2 <= len(owner) <= 8 and re.fullmatch(r"[\u3400-\u9fff]+", owner)):
            owner = ""

        weekdays: list[int | None] = []
        for column in range(1, len(xs) - 1):
            box = (xs[column] + 4, ys[0] + 3, xs[column + 1] - 4, ys[1] - 3)
            header = words_in_box(*box) or ocr_box(*box, header_language or "", 7)
            weekdays.append(_weekday(header))
        if sum(day is not None for day in weekdays) < 2:
            return ""

        period_bounds = ys[1:]
        periods = _native_pdf_periods(native_text, len(period_bounds) - 1) if native_text else None
        if periods is None:
            periods = []
            for top, bottom in zip(period_bounds, period_bounds[1:]):
                box = (xs[0] + 4, top + 3, xs[1] - 4, bottom - 3)
                period_text = ocr_box(*box, header_language or "", 6) or words_in_box(*box)
                first_line = period_text.splitlines()[0].strip() if period_text.splitlines() else ""
                label_match = re.match(r"^(\d{1,2}|Recess\s*\d+|Lunch)(?=\s|$)", first_line, re.IGNORECASE)
                periods.append((label_match.group() if label_match else "", _span(period_text)))

        rows: list[list[object]] = [["星期", "開始", "結束", "課堂", "地點", "啟用"]]
        boundary_index = {y: index for index, y in enumerate(period_bounds)}
        for column, weekday in enumerate(weekdays, start=1):
            if weekday is None:
                continue
            left, right = xs[column], xs[column + 1]
            column_bounds = [period_bounds[0]]
            for y in period_bounds[1:]:
                inner_left, inner_right = left + 5, right - 5
                ink = max(
                    sum(grey[yy * width + x] < 210 for x in range(inner_left, inner_right))
                    for yy in range(max(0, y - 2), min(height, y + 3))
                )
                if ink >= (inner_right - inner_left) * 0.7:
                    column_bounds.append(y)
            if column_bounds[-1] != period_bounds[-1]:
                column_bounds.append(period_bounds[-1])
            for top, bottom in zip(column_bounds, column_bounds[1:]):
                first = boundary_index[top]
                last = boundary_index[bottom] - 1
                covered = periods[first:last + 1]
                if not covered or any(not label.isdigit() or span is None for label, span in covered):
                    continue  # no lesson reminders for Recess or Lunch
                start, end = covered[0][1][0], covered[-1][1][1]
                if start >= end:
                    continue
                box = (left + 5, top + 3, right - 5, bottom - 3)
                crop_ink = image.crop(box).convert("L").tobytes()
                dark = sum(value < 150 for value in crop_ink)
                if dark < max(12, round(len(crop_ink) * 0.001)):
                    continue  # Tesseract can hallucinate letters on empty white cells
                cell_text = words_in_box(*box) or ocr_box(*box, cell_languages, 6)
                if not cell_text.strip():
                    continue
                # The Latin model is useful for class suffixes such as 1X,
                # which the Chinese model sometimes drops from a class name.
                missing_suffix = re.search(r"中[一二三四五六七八九]\s*([1-6])(?![A-Za-z0-9])", cell_text)
                if missing_suffix and header_language:
                    latin = ocr_box(*box, header_language, 6)
                    suffix = re.search(rf"{missing_suffix.group(1)}([A-Z])\b", latin, re.IGNORECASE)
                    if suffix:
                        cell_text = cell_text[:missing_suffix.end()] + suffix.group(1).upper() + cell_text[missing_suffix.end():]
                rooms = re.findall(r"(?i)\bRM\s*\d+(?:\s*,\s*RM?\s*\d+)*", cell_text)
                location = ", ".join(rooms)
                if "全校" in cell_text and not location:
                    location = "全校"
                cleaned = re.sub(r"(?i)\bRM\s*\d+(?:\s*,\s*RM?\s*\d+)*", " ", cell_text)
                if owner:
                    cleaned = cleaned.replace(owner, " ")
                cleaned = cleaned.replace("全校", " ") if location == "全校" else cleaned
                lines = []
                for line in cleaned.splitlines():
                    line = " ".join(line.split())
                    if not line or line in lines:
                        continue
                    if lines and "/" in line and not re.search(r"\d", line):
                        continue  # list of staff names, not the lesson title
                    lines.append(line)
                if (location == "全校" and len(lines) == 2
                        and all(re.fullmatch(r"[\u3400-\u9fff]{2,3}", line) for line in lines)
                        and lines[0][-1] == lines[1][-1]):
                    lines = [lines[1]]
                title = " ".join(lines)
                if not title:
                    continue
                # Crowded, overlapping print in the source is unreliable for
                # automatic reminders even when OCR returns plausible words.
                needs_review = dark / len(crop_ink) > 0.065
                if needs_review:
                    title = f"[需核對] {title}"
                rows.append([WEEKDAYS[weekday], start, end, title, location, "否" if needs_review else "是"])

    # Repeated lessons provide evidence for a few OCR typos. Reconcile only
    # within the same room and class group when a title appears twice elsewhere.
    groups: dict[tuple[str, str], list[list[object]]] = defaultdict(list)
    for row in rows[1:]:
        group = re.search(r"\b[1-6][A-Z](?:/[1-6][A-Z])+\b", str(row[3]))
        if group and row[5] == "是":
            groups[(str(row[4]), group.group())].append(row)

    def within_two_edits(left: str, right: str) -> bool:
        if left == right or abs(len(left) - len(right)) > 2:
            return False
        previous = list(range(len(right) + 1))
        for index, char in enumerate(left, start=1):
            current = [index]
            for column, other in enumerate(right, start=1):
                current.append(min(current[-1] + 1, previous[column] + 1,
                                   previous[column - 1] + (char != other)))
            if min(current) > 2:
                return False
            previous = current
        return previous[-1] <= 2

    for group_rows in groups.values():
        common, count = Counter(str(row[3]) for row in group_rows).most_common(1)[0]
        if count < 2:
            continue
        for row in group_rows:
            if within_two_edits(str(row[3]), common):
                row[3] = common
    return _rows_text(rows) if len(rows) > 1 else ""


def _ocr_grid(path: Path, tesseract: Path, languages: str) -> str:
    bounds = _grid_boundaries(path)
    if bounds is None:
        return ""
    from PIL import Image

    xs, ys = bounds
    with Image.open(path) as image, tempfile.TemporaryDirectory() as directory:
        rows = []
        temp_path = Path(directory) / "cell.png"
        for top, bottom in zip(ys, ys[1:]):
            cells = []
            for left, right in zip(xs, xs[1:]):
                cell = image.crop((left + 5, top + 5, right - 5, bottom - 5)).convert("RGB")
                if cell.convert("L").getextrema()[0] > 200:
                    cells.append("")
                    continue
                cell.save(temp_path)
                cells.append(_run_tesseract(tesseract, temp_path, languages, 6))
            rows.append(cells)
    return _rows_text(rows)



def _positioned_ocr_grid(words: list[dict[str, object]]) -> str:
    """Rebuild an unruled weekly grid from weekday headings and printed times."""
    headings = sorted(
        ((float(word["x"]), float(word["y"]), day)
         for word in words if (day := _weekday(str(word["text"]))) is not None),
        key=lambda item: (item[1], item[0]),
    )
    groups: list[list[tuple[float, float, int]]] = []
    for heading in headings:
        if not groups or heading[1] - groups[-1][0][1] > 0.025:
            groups.append([])
        groups[-1].append(heading)
    candidates = [group for group in groups if len({item[2] for item in group}) >= 2]
    if not candidates:
        return ""
    header = sorted(max(candidates, key=lambda group: (len({item[2] for item in group}), -group[0][1])),
                    key=lambda item: item[0])
    day_centers = [item[0] for item in header]
    if len(day_centers) < 2 or day_centers[-1] - day_centers[0] < 0.12:
        return ""
    header_y = sum(item[1] for item in header) / len(header)
    first_boundary = max(0.0, day_centers[0] - (day_centers[1] - day_centers[0]) / 2)

    def lines(items: list[dict[str, object]]) -> list[list[dict[str, object]]]:
        grouped: list[list[dict[str, object]]] = []
        for item in sorted(items, key=lambda word: (float(word["y"]), float(word["x"]))):
            if not grouped or float(item["y"]) - float(grouped[-1][0]["y"]) > 0.015:
                grouped.append([])
            grouped[-1].append(item)
        return grouped

    time_words = [word for word in words if float(word["x"]) < first_boundary
                  and float(word["y"]) > header_y + 0.02]
    row_bands: list[tuple[float, float, str]] = []
    # aSc-style timetables print the period number and class above the time.
    # Period numbers give more accurate row boundaries than the time's position.
    markers = sorted(
        (float(word["y"]) for word in time_words
         if re.fullmatch(r"\d{1,2}", str(word["text"]).strip())
         and 1 <= int(str(word["text"]).strip()) <= 20),
    )
    markers = [y for index, y in enumerate(markers) if index == 0 or y - markers[index - 1] > 0.02]
    if len(markers) >= 2:
        for index, marker_y in enumerate(markers):
            before = max(header_y + 0.015, marker_y - 0.015)
            after = markers[index + 1] - 0.015 if index + 1 < len(markers) else min(
                1.0, marker_y + (marker_y - markers[index - 1]) - 0.015
            )
            period_words = [word for word in time_words if before <= float(word["y"]) < after]
            period = " ".join(
                str(word["text"]) for line in lines(period_words)
                for word in sorted(line, key=lambda item: float(item["x"]))
            )
            if _span(period):
                row_bands.append((before, after, period))

    if not row_bands:
        time_rows: list[tuple[float, str]] = []
        for line in lines(time_words):
            text = " ".join(str(word["text"]) for word in sorted(line, key=lambda word: float(word["x"])))
            if _span(text):
                time_rows.append((sum(float(word["y"]) for word in line) / len(line), text))
        for index, (center_y, period) in enumerate(time_rows):
            before = (time_rows[index - 1][0] + center_y) / 2 if index else header_y + 0.015
            after = (center_y + time_rows[index + 1][0]) / 2 if index + 1 < len(time_rows) else (
                center_y + (center_y - time_rows[index - 1][0]) / 2 if index else center_y + 0.08
            )
            row_bands.append((before, after, period))
    if not row_bands:
        return ""

    column_boundaries = [(left + right) / 2 for left, right in zip(day_centers, day_centers[1:])]
    rows: list[list[object]] = [["時間", *[WEEKDAYS[day] for _, _, day in header]]]
    for before, after, period in row_bands:
        cells: list[list[dict[str, object]]] = [[] for _ in header]
        for word in words:
            x, y = float(word["x"]), float(word["y"])
            if not before <= y < after or x < first_boundary:
                continue
            column = bisect_right(column_boundaries, x)
            cells[column].append(word)
        row: list[object] = [period]
        for cell in cells:
            row.append("\n".join(
                " ".join(str(word["text"]) for word in sorted(line, key=lambda word: float(word["x"])))
                for line in lines(cell)
            ))
        rows.append(row)
    text = _rows_text(rows)
    return text if parse_timetable_text(text) else ""

