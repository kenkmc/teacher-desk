from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from teacher_desk.app import acquire_single_instance_lock, release_single_instance_lock
from teacher_desk.db import Database
from teacher_desk.i18n import set_catalog, t
from teacher_desk.language import set_language
from teacher_desk.modules.file_conversion.widget import FileConversionWidget
from teacher_desk.services.checkmate import (
    ReleaseAsset,
    download_and_install,
    iter_checkmate_exes,
    official_install_dir,
    validate_release_page_url,
)
from teacher_desk.services.timetable import parse_timetable_text as modular_parse
from teacher_desk.services.timetable_vision import _extract_json_object
from teacher_desk.ui.main_window import MainWindow


def test_checkmate_release_url_validation() -> None:
    valid = "https://github.com/kenkmc/Checkmate/releases/tag/v1.7.1"
    assert validate_release_page_url(valid) == valid
    with pytest.raises(ValueError):
        validate_release_page_url("http://github.com/kenkmc/Checkmate")
    with pytest.raises(ValueError):
        validate_release_page_url("https://evil.example.com/kenkmc/Checkmate")
    with pytest.raises(ValueError):
        validate_release_page_url("https://github.com/only-owner")


def test_checkmate_download_aborts_without_sha256(monkeypatch) -> None:
    asset = ReleaseAsset(tag="v1.7.1", name="CheckMate_Setup.exe", url="https://github.com/kenkmc/Checkmate/releases/download/v1.7.1/CheckMate_Setup.exe", size=100, sha256="")
    monkeypatch.setattr("teacher_desk.services.checkmate.fetch_setup_asset", lambda *a, **k: asset)
    called = False

    def fake_install(*a, **k):
        nonlocal called
        called = True
        return Path("fake.exe")

    monkeypatch.setattr("teacher_desk.services.checkmate.install_setup", fake_install)
    with pytest.raises(RuntimeError, match="SHA256"):
        download_and_install("https://github.com/kenkmc/Checkmate/releases/tag/v1.7.1")
    assert not called


def test_checkmate_iter_supports_cancel(tmp_path: Path) -> None:
    (tmp_path / "CheckMate.exe").write_bytes(b"fake")
    assert iter_checkmate_exes([tmp_path], cancel_check=lambda: True) == []
    assert official_install_dir().name == "CheckMate"


def test_vision_extract_json_strips_markdown_fence() -> None:
    fenced = 'Here is the timetable:\n```json\n{"entries": [{"weekday": 0, "start_time": "08:30", "end_time": "09:15", "title": "Math", "location": "201"}]}\n```'
    parsed = _extract_json_object(fenced)
    assert len(parsed["entries"]) == 1
    assert parsed["entries"][0]["title"] == "Math"


def test_sqlite_wal_and_busy_timeout(tmp_path: Path) -> None:
    db = Database(tmp_path / "wal.sqlite3")
    with db.session() as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    assert str(mode).lower() == "wal"
    assert int(timeout) >= 5000


def test_single_instance_lock_blocks_second_instance(tmp_path: Path) -> None:
    lock_file = tmp_path / "app.lock"
    first = acquire_single_instance_lock(lock_file)
    assert first is not None
    try:
        second = acquire_single_instance_lock(lock_file)
        assert second is None
    finally:
        release_single_instance_lock()
    third = acquire_single_instance_lock(lock_file)
    assert third is not None
    release_single_instance_lock()


def test_image_conversion_runs_in_background_thread(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    src = tmp_path / "sample.webp"
    Image.new("RGB", (32, 32), (10, 120, 200)).save(src, format="WEBP")
    widget = FileConversionWidget(Database(tmp_path / "fc.sqlite3"))
    panel = widget.image_panel
    panel.add_paths([src])
    panel._start()
    deadline = time.monotonic() + 15
    while panel.has_active_work() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert not panel.has_active_work()
    assert panel.ok_count == 1
    assert (tmp_path / "Converted" / "sample.jpg").is_file()


def test_i18n_helper_and_modular_timetable_and_mainwindow(tmp_path: Path) -> None:
    set_catalog({"你好，{name}": "Hello, {name}"})
    set_language("zh")
    assert t("你好，{name}", name="Ken") == "你好，Ken"
    set_language("en")
    assert t("你好，{name}", name="Ken") == "Hello, Ken"
    set_language("zh")

    entries = modular_parse("星期一 08:30-09:15 1A 中文 201室")
    assert len(entries) == 1 and entries[0].start_time == "08:30"

    app = QApplication.instance() or QApplication([])
    window = MainWindow(Database(tmp_path / "mw.sqlite3"))
    assert not window.has_active_tasks()
    window._quit_application()
    app.processEvents()
