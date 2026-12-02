from __future__ import annotations

from pathlib import Path

from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from teacher_desk.services.seating import RoomLayout

FONT_NAME = "TeacherDeskSans"
_REGISTERED_FONT_NAME: str | None = None

FONT_CANDIDATES: tuple[Path, ...] = (
    Path(r"C:\Windows\Fonts\msjh.ttc"),
    Path(r"C:\Windows\Fonts\msjh.ttf"),
    Path(r"C:\Windows\Fonts\msyh.ttc"),
    Path(r"C:\Windows\Fonts\mingliu.ttc"),
    Path(r"C:\Windows\Fonts\kaiu.ttf"),
    Path(r"C:\Windows\Fonts\simsun.ttc"),
    Path(r"C:\Windows\Fonts\simhei.ttf"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
    Path("/usr/share/fonts/truetype/arphic/ukai.ttc"),
    Path("/System/Library/Fonts/PingFang.ttc"),
    Path("/System/Library/Fonts/STHeiti Light.ttc"),
)


def _register_font(candidates: tuple[Path, ...] = FONT_CANDIDATES) -> str:
    global _REGISTERED_FONT_NAME
    if _REGISTERED_FONT_NAME is not None:
        if _REGISTERED_FONT_NAME == "Helvetica" or _REGISTERED_FONT_NAME in pdfmetrics.getRegisteredFontNames():
            return _REGISTERED_FONT_NAME
    for path in candidates:
        if not path.is_file():
            continue
        try:
            if path.suffix.lower() == ".ttc":
                pdfmetrics.registerFont(TTFont(FONT_NAME, str(path), subfontIndex=0))
            else:
                pdfmetrics.registerFont(TTFont(FONT_NAME, str(path)))
            _REGISTERED_FONT_NAME = FONT_NAME
            return FONT_NAME
        except Exception:  # noqa: BLE001
            continue
    _REGISTERED_FONT_NAME = "Helvetica"
    return "Helvetica"


def _wrap_single_line(text: str, font: str, font_size: float, max_width: float) -> list[str]:
    if not text:
        return []
    if pdfmetrics.stringWidth(text, font, font_size) <= max_width:
        return [text]

    words = text.split(" ")
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip() if current else word
        if pdfmetrics.stringWidth(trial, font, font_size) <= max_width:
            current = trial
            continue
        if current:
            lines.append(current)
            current = ""
        if pdfmetrics.stringWidth(word, font, font_size) <= max_width:
            current = word
            continue
        # Break long word / CJK string character by character
        chunk = ""
        for ch in word:
            if pdfmetrics.stringWidth(chunk + ch, font, font_size) <= max_width or not chunk:
                chunk += ch
            else:
                lines.append(chunk)
                chunk = ch
        current = chunk
    if current:
        lines.append(current)
    return lines


def _fit_text_lines(
    text: str, font: str, max_width: float, max_height: float, max_size: float = 10.0, min_size: float = 5.5
) -> tuple[float, list[str]]:
    raw_lines = [line.strip() for line in (text or "空").splitlines() if line.strip()] or ["空"]
    size = max_size
    chosen_lines = raw_lines
    while size >= min_size:
        wrapped: list[str] = []
        for line in raw_lines:
            wrapped.extend(_wrap_single_line(line, font, size, max_width))
        line_height = size * 1.22
        if len(wrapped) * line_height <= max_height:
            return size, wrapped
        chosen_lines = wrapped
        size = round(size - 0.5, 2)

    line_height = min_size * 1.22
    max_lines = max(1, int(max_height // line_height))
    if len(chosen_lines) > max_lines:
        trimmed = chosen_lines[:max_lines]
        last = trimmed[-1]
        while last and pdfmetrics.stringWidth(last + "…", font, min_size) > max_width:
            last = last[:-1]
        trimmed[-1] = (last + "…") if last else "…"
        chosen_lines = trimmed
    return min_size, chosen_lines


def export_seating_pdf(
    output: Path,
    class_name: str,
    layout_name: str,
    layout: RoomLayout,
    labels: dict[int, str],
) -> None:
    font = _register_font()
    output.parent.mkdir(parents=True, exist_ok=True)

    boxes = [(layout.podium.x, layout.podium.y, layout.podium.w, layout.podium.h)]
    boxes.extend((seat.x, seat.y, seat.w, seat.h) for seat in layout.seats)
    min_x = min((x for x, _y, _w, _h in boxes), default=0)
    min_y = min((y for _x, y, _w, _h in boxes), default=0)
    max_x = max((x + w for x, _y, w, _h in boxes), default=1)
    max_y = max((y + h for _x, y, _w, h in boxes), default=1)
    content_w = max(max_x - min_x, 1)
    content_h = max(max_y - min_y, 1)

    pagesize = landscape(A4) if content_w > content_h * 1.05 else A4
    width, height = pagesize
    pdf = canvas.Canvas(str(output), pagesize=pagesize)

    margin_x = 14 * mm
    margin_top = 30 * mm
    margin_bottom = 14 * mm
    pdf.setFillColorRGB(0.12, 0.16, 0.22)
    pdf.setFont(font, 15)
    pdf.drawString(margin_x, height - 15 * mm, f"{class_name}　座位表")
    pdf.setFont(font, 10)
    pdf.setFillColorRGB(0.35, 0.40, 0.46)
    pdf.drawString(margin_x, height - 22 * mm, f"配置：{layout_name}")

    usable_w = width - 2 * margin_x
    usable_h = height - margin_top - margin_bottom
    scale = min(usable_w / content_w, usable_h / content_h)
    offset_x = margin_x + (usable_w - content_w * scale) / 2
    offset_y = margin_bottom + (usable_h - content_h * scale) / 2

    def draw_box(x: int, y: int, w: int, h: int, text: str, fill: bool = False) -> None:
        px = offset_x + (x - min_x) * scale
        py = offset_y + (max_y - (y + h)) * scale
        pw = max(w * scale, 12.0)
        ph = max(h * scale, 12.0)
        radius = min(3.0, pw * 0.08, ph * 0.12)
        occupied = bool((text or "").strip())

        pdf.saveState()
        if fill:
            pdf.setStrokeColorRGB(0.11, 0.21, 0.34)
            pdf.setFillColorRGB(0.11, 0.21, 0.34)
            pdf.setLineWidth(1.0)
            pdf.roundRect(px, py, pw, ph, radius, fill=1, stroke=1)
            text_color = (1.0, 1.0, 1.0)
        elif occupied:
            pdf.setStrokeColorRGB(0.28, 0.36, 0.44)
            pdf.setFillColorRGB(0.97, 0.98, 0.99)
            pdf.setLineWidth(0.8)
            pdf.roundRect(px, py, pw, ph, radius, fill=1, stroke=1)
            text_color = (0.10, 0.14, 0.18)
        else:
            pdf.setStrokeColorRGB(0.68, 0.72, 0.76)
            pdf.setFillColorRGB(1.0, 1.0, 1.0)
            pdf.setLineWidth(0.6)
            pdf.roundRect(px, py, pw, ph, radius, fill=1, stroke=1)
            text_color = (0.55, 0.58, 0.62)

        # Clip text strictly inside the cell so nothing can ever bleed into adjacent seats.
        clip = pdf.beginPath()
        clip.rect(px + 1.5, py + 1.5, max(pw - 3.0, 1.0), max(ph - 3.0, 1.0))
        pdf.clipPath(clip, stroke=0, fill=0)

        pad_x = max(3.0, min(6.0, pw * 0.06))
        pad_y = max(2.5, min(5.0, ph * 0.08))
        max_font = 11.0 if fill else 9.5
        font_size, lines = _fit_text_lines(
            text or "空", font, max(pw - 2 * pad_x, 6.0), max(ph - 2 * pad_y, 6.0), max_size=max_font
        )
        pdf.setFillColorRGB(*text_color)
        pdf.setFont(font, font_size)
        line_height = font_size * 1.22
        total_h = len(lines) * line_height
        top_baseline = py + (ph + total_h) / 2 - font_size * 0.95
        center_x = px + pw / 2
        for index, line in enumerate(lines):
            pdf.drawCentredString(center_x, top_baseline - index * line_height, line)
        pdf.restoreState()

    draw_box(layout.podium.x, layout.podium.y, layout.podium.w, layout.podium.h, "講台", fill=True)
    for seat in layout.seats:
        label = labels.get(seat.student_id, "") if seat.student_id else ""
        draw_box(seat.x, seat.y, seat.w, seat.h, label)
    pdf.save()
