"""Readers for Excel (.xlsx/.xlsm/.xls) and Word (.docx/.doc) timetables."""

from __future__ import annotations

import csv
import io
import subprocess
import tempfile
from datetime import datetime, time
from pathlib import Path

from openpyxl import load_workbook

from teacher_desk.services.word_convert import which_soffice

def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (time, datetime)):
        return value.strftime("%H:%M")
    return str(value).strip()


def _rows_text(rows: list[list[object]]) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter="\t", lineterminator="\n")
    writer.writerows([_cell_text(cell) for cell in row] for row in rows)
    return output.getvalue().rstrip("\n")


def _read_excel(path: Path) -> str:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        return "\n\n".join(
            _rows_text([list(row) for row in sheet.iter_rows(values_only=True)])
            for sheet in workbook.worksheets
        )
    finally:
        workbook.close()


def _read_docx(path: Path) -> str:
    from docx import Document

    document = Document(path)
    blocks = [
        _rows_text([[cell.text for cell in row.cells] for row in table.rows])
        for table in document.tables
    ]
    blocks.extend(paragraph.text for paragraph in document.paragraphs if paragraph.text.strip())
    return "\n\n".join(blocks)


def _read_doc(path: Path) -> str:
    soffice = which_soffice()
    if soffice:
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [str(soffice), "--headless", "--convert-to", "docx", "--outdir", directory, str(path)],
                capture_output=True, text=True, timeout=120, check=False,
            )
            converted = Path(directory) / f"{path.stem}.docx"
            if result.returncode == 0 and converted.exists():
                return _read_docx(converted)
    if sys.platform == "win32":
        try:
            import pythoncom  # type: ignore
            import win32com.client  # type: ignore

            pythoncom.CoInitialize()
            try:
                word = win32com.client.DispatchEx("Word.Application")
                word.Visible = False
                word.AutomationSecurity = 3
                try:
                    document = word.Documents.Open(str(path.resolve()), ReadOnly=True, AddToRecentFiles=False)
                    with tempfile.TemporaryDirectory() as directory:
                        converted = Path(directory) / f"{path.stem}.docx"
                        try:
                            document.SaveAs2(str(converted), FileFormat=16)
                        finally:
                            document.Close(False)
                        return _read_docx(converted)
                finally:
                    word.Quit()
            finally:
                pythoncom.CoUninitialize()
        except (ImportError, OSError) as exc:
            raise RuntimeError("舊版 .doc 需要 Microsoft Word 或 LibreOffice 才能讀取") from exc
    raise RuntimeError("舊版 .doc 需要 Microsoft Word 或 LibreOffice 才能讀取")


def _read_xls(path: Path) -> str:
    soffice = which_soffice()
    if soffice:
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [str(soffice), "--headless", "--convert-to", "xlsx", "--outdir", directory, str(path)],
                capture_output=True, text=True, timeout=120, check=False,
            )
            converted = Path(directory) / f"{path.stem}.xlsx"
            if result.returncode == 0 and converted.exists():
                return _read_excel(converted)
    if sys.platform == "win32":
        try:
            import pythoncom  # type: ignore
            import win32com.client  # type: ignore

            pythoncom.CoInitialize()
            try:
                excel = win32com.client.DispatchEx("Excel.Application")
                excel.Visible = False
                excel.DisplayAlerts = False
                excel.AutomationSecurity = 3
                try:
                    workbook = excel.Workbooks.Open(str(path.resolve()), ReadOnly=True)
                    with tempfile.TemporaryDirectory() as directory:
                        converted = Path(directory) / f"{path.stem}.xlsx"
                        try:
                            workbook.SaveAs(str(converted), FileFormat=51)
                        finally:
                            workbook.Close(False)
                        return _read_excel(converted)
                finally:
                    excel.Quit()
            finally:
                pythoncom.CoUninitialize()
        except (ImportError, OSError) as exc:
            raise RuntimeError("舊版 .xls 需要 Microsoft Excel 或 LibreOffice 才能讀取") from exc
    raise RuntimeError("舊版 .xls 需要 Microsoft Excel 或 LibreOffice 才能讀取")

