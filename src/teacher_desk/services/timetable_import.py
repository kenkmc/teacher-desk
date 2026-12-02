"""Read common timetable files and suggest weekly entries for teacher review."""

from __future__ import annotations

from bisect import bisect_right
import subprocess
import tempfile
from pathlib import Path

from pypdf import PdfReader

from teacher_desk.services.timetable.constants import (
    DAY_ALIASES,
    DAY_PATTERN,
    IMAGE_EXTENSIONS,
    SPAN_PATTERN,
    TIME_PATTERN,
    WEEKDAYS,
    SuggestedEntry,
)
from teacher_desk.services.timetable.grid import (
    _grid_boundaries,
    _native_pdf_periods,
    _ocr_grid,
    _positioned_ocr_grid,
    _run_tesseract,
    _weekly_grid_boundaries,
    _weekly_grid_text,
    find_tesseract,
)
from teacher_desk.services.timetable.office import (
    _cell_text,
    _read_doc,
    _read_docx,
    _read_excel,
    _read_xls,
    _rows_text,
)
from teacher_desk.services.timetable.parser import (
    _clock,
    _header_kind,
    _line_entry,
    _span,
    _table_entries,
    _weekday,
    parse_timetable_text,
)
from teacher_desk.services.timetable_vision import (
    DEFAULT_MODEL,
    DEFAULT_OPENROUTER_MODEL,
    recognize_image,
    recognize_image_nvidia,
    recognize_image_openrouter,
)

def _ocr_image(path: Path, native_text: str = "") -> str:
    tesseract = find_tesseract()
    if tesseract is None:
        raise RuntimeError("讀取圖片或掃描 PDF 需要安裝 Tesseract OCR（繁體中文及英文語言資料）")
    languages = subprocess.run(
        [str(tesseract), "--list-langs"], capture_output=True, encoding="utf-8", errors="replace",
        timeout=15, check=False,
    ).stdout
    selected = [language for language in ("chi_tra", "eng") if language in languages.splitlines()]
    if not selected:
        raise RuntimeError("Tesseract OCR 沒有繁體中文或英文語言資料")
    language_arg = "+".join(selected)
    weekly_text = _weekly_grid_text(path, native_text=native_text)
    if weekly_text:
        return weekly_text
    grid_text = _ocr_grid(path, tesseract, language_arg)
    if grid_text and parse_timetable_text(grid_text):
        return grid_text
    text = _run_tesseract(tesseract, path, language_arg, 6)
    if not text:
        text = _run_tesseract(tesseract, path, language_arg, 11)
    return text or grid_text


def _read_pdf(path: Path) -> str:
    reader = PdfReader(str(path))
    rendered = None
    try:
        if reader.is_encrypted:
            raise ValueError("加密 PDF 無法讀取")
        if len(reader.pages) > 12:
            raise ValueError("時間表 PDF 超過 12 頁，請先用 PDF 工具擷取相關頁面")
        texts = []
        native_texts = []
        for index, page in enumerate(reader.pages):
            text = page.extract_text(extraction_mode="layout") or ""
            native_text = page.extract_text() or ""
            native_texts.append(native_text)
            if len(text.strip()) < 20:
                if rendered is None:
                    import pypdfium2 as pdfium

                    rendered = pdfium.PdfDocument(str(path))
                with tempfile.TemporaryDirectory() as directory:
                    image_path = Path(directory) / "page.png"
                    rendered[index].render(scale=3).to_pil().save(image_path)
                    text = _ocr_image(image_path, native_text=native_text)
            texts.append(text)
        extracted = "\n\n".join(texts)
        if parse_timetable_text(extracted) or find_tesseract() is None:
            return extracted
        if rendered is None:
            import pypdfium2 as pdfium

            rendered = pdfium.PdfDocument(str(path))
        ocr_pages = []
        for index in range(len(reader.pages)):
            with tempfile.TemporaryDirectory() as directory:
                image_path = Path(directory) / "page.png"
                rendered[index].render(scale=3).to_pil().save(image_path)
                ocr_pages.append(_ocr_image(image_path, native_text=native_texts[index]))
        recognized = "\n\n".join(ocr_pages)
        return recognized if parse_timetable_text(recognized) else extracted + "\n\n" + recognized
    finally:
        if rendered is not None:
            rendered.close()
        reader.close()


def _vision_rows(path: Path, model: str, method: str, api_key: str) -> str:
    def recognize(image_path: Path) -> list[dict[str, object]]:
        if method == "openrouter":
            return recognize_image_openrouter(image_path, api_key, model)
        return recognize_image(image_path, model)

    if path.suffix.lower() == ".pdf":
        import pypdfium2 as pdfium

        reader = PdfReader(str(path))
        try:
            if reader.is_encrypted:
                raise ValueError("加密 PDF 無法讀取")
            if len(reader.pages) > 12:
                raise ValueError("時間表 PDF 超過 12 頁，請先用 PDF 工具擷取相關頁面")
        finally:
            reader.close()
        document = pdfium.PdfDocument(str(path))
        try:
            with tempfile.TemporaryDirectory() as directory:
                entries = []
                for index in range(len(document)):
                    image_path = Path(directory) / f"page-{index + 1}.png"
                    document[index].render(scale=2.5).to_pil().save(image_path)
                    entries.extend(recognize(image_path))
        finally:
            document.close()
    else:
        entries = recognize(path)

    rows: list[list[object]] = [["星期", "開始", "結束", "課堂", "地點"]]
    for entry in entries:
        weekday = entry.get("weekday")
        start = entry.get("start_time")
        end = entry.get("end_time")
        title = entry.get("title")
        location = entry.get("location", "")
        if not (type(weekday) is int and 0 <= weekday <= 6 and
                isinstance(start, str) and isinstance(end, str) and
                isinstance(title, str) and isinstance(location, str)):
            continue
        start_time, end_time = _clock(start), _clock(end)
        if start_time is None or end_time is None or start_time >= end_time or not title.strip():
            continue
        rows.append([WEEKDAYS[weekday], start_time, end_time, title.strip(), location.strip()])
    return _rows_text(rows)


def _nvidia_image_text(path: Path, api_key: str, native_text: str = "") -> str:
    """Place OCR words back in their timetable cells before parsing."""
    from PIL import Image, ImageOps

    with tempfile.TemporaryDirectory() as directory:
        normalized = Path(directory) / "page.png"
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((3200, 3200), Image.Resampling.LANCZOS)
            width, height = image.size
            image.save(normalized)
        words = recognize_image_nvidia(normalized, api_key)
        if not words:
            raise RuntimeError("NVIDIA OCR 沒有辨識到文字，請檢查圖片清晰度")
        weekly_text = _weekly_grid_text(normalized, words=words, native_text=native_text)
        if weekly_text:
            return weekly_text
        bounds = _grid_boundaries(normalized)

    if bounds:
        xs, ys = bounds
        cells: list[list[list[dict[str, object]]]] = [
            [[] for _ in range(len(xs) - 1)] for _ in range(len(ys) - 1)
        ]
        for word in words:
            column = bisect_right(xs, float(word["x"]) * width) - 1
            row = bisect_right(ys, float(word["y"]) * height) - 1
            if 0 <= row < len(cells) and 0 <= column < len(cells[row]):
                cells[row][column].append(word)
        rows = [
            [" ".join(str(word["text"]) for word in sorted(cell, key=lambda item: (round(float(item["y"]) / 0.012), float(item["x"]))))
             for cell in row]
            for row in cells
        ]
        grid_text = _rows_text(rows)
        if parse_timetable_text(grid_text):
            return grid_text

    positioned_text = _positioned_ocr_grid(words)
    if positioned_text:
        return positioned_text

    lines: list[list[dict[str, object]]] = []
    for word in sorted(words, key=lambda item: (float(item["y"]), float(item["x"]))):
        if not lines or abs(float(word["y"]) - float(lines[-1][0]["y"])) > 0.012:
            lines.append([])
        lines[-1].append(word)
    return "\n".join(
        " ".join(str(word["text"]) for word in sorted(line, key=lambda item: float(item["x"])))
        for line in lines
    )



def _nvidia_text(path: Path, api_key: str) -> str:
    if path.suffix.lower() != ".pdf":
        return _nvidia_image_text(path, api_key)
    import pypdfium2 as pdfium

    reader = PdfReader(str(path))
    try:
        if reader.is_encrypted:
            raise ValueError("加密 PDF 無法讀取")
        if len(reader.pages) > 12:
            raise ValueError("時間表 PDF 超過 12 頁，請先用 PDF 工具擷取相關頁面")
        native_pages = [page.extract_text() or "" for page in reader.pages]
    finally:
        reader.close()
    document = pdfium.PdfDocument(str(path))
    try:
        with tempfile.TemporaryDirectory() as directory:
            pages = []
            for index in range(len(document)):
                image_path = Path(directory) / f"page-{index + 1}.png"
                document[index].render(scale=3).to_pil().save(image_path)
                pages.append(_nvidia_image_text(image_path, api_key, native_pages[index]))
            return "\n\n".join(pages)
    finally:
        document.close()


def extract_timetable_text(
    path: Path, method: str = "standard", model: str | None = None, api_key: str = "",
) -> str:
    suffix = path.suffix.lower()
    if method not in {"standard", "vision", "openrouter", "nvidia"}:
        raise ValueError(f"不支援的辨識方式：{method}")
    if method == "nvidia" and (suffix in IMAGE_EXTENSIONS or suffix == ".pdf"):
        return _nvidia_text(path, api_key)
    if method in {"vision", "openrouter"} and (suffix in IMAGE_EXTENSIONS or suffix == ".pdf"):
        selected_model = model if model is not None else (
            DEFAULT_OPENROUTER_MODEL if method == "openrouter" else DEFAULT_MODEL
        )
        return _vision_rows(path, selected_model, method, api_key)
    if suffix in {".xlsx", ".xlsm"}:
        return _read_excel(path)
    if suffix == ".xls":
        return _read_xls(path)
    if suffix == ".docx":
        return _read_docx(path)
    if suffix == ".doc":
        return _read_doc(path)
    if suffix == ".pdf":
        return _read_pdf(path)
    if suffix in IMAGE_EXTENSIONS:
        return _ocr_image(path)
    raise ValueError(f"不支援的時間表格式：{suffix}")

