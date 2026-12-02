"""Modular timetable import subpackage."""

from teacher_desk.services.timetable.constants import IMAGE_EXTENSIONS, WEEKDAYS, SuggestedEntry
from teacher_desk.services.timetable.grid import find_tesseract
from teacher_desk.services.timetable.parser import parse_timetable_text

__all__ = ["IMAGE_EXTENSIONS", "SuggestedEntry", "WEEKDAYS", "find_tesseract", "parse_timetable_text"]
