"""
Tests for the Automated File Organizer.

Every test works inside its own temporary folder filled with dummy files, so
your real Downloads folder is never touched.

Run from the project folder:
    python -m unittest discover -s tests -v
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest import mock

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import file_handler  # noqa: E402
import organizer as org  # noqa: E402
from logger import setup_logger, shutdown_logger  # noqa: E402
from watchdog.events import (DirCreatedEvent, FileCreatedEvent,  # noqa: E402
                             FileMovedEvent)

# Very short waits so the tests run quickly.
FAST_STABILITY = {
    "check_interval_seconds": 0.05,
    "required_stable_checks": 2,
    "timeout_seconds": 5,
    "move_retries": 2,
    "retry_delay_seconds": 0.01,
}


class BaseTest(unittest.TestCase):
    """Creates a fresh temporary 'Downloads' folder for every test."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.downloads = self.root / "Downloads"
        self.downloads.mkdir()
        # The log lives OUTSIDE the downloads folder, in the temp directory.
        self.logger = setup_logger(self.root / "test.log", console=False)

    def tearDown(self):
        shutdown_logger(self.logger)
        self._tmp.cleanup()

    def make_config(self, **overrides):
        """Real config.json, but pointed at the temp folder with fast timings."""
        with open(PROJECT_DIR / "config.json", encoding="utf-8") as f:
            raw = json.load(f)
        raw["downloads_folder"] = str(self.downloads)
        raw["stability"] = dict(FAST_STABILITY)
        raw.update(overrides)
        return org.validate_config(raw)

    def make_organizer(self, mode="extension", dry_run=False, protected=None,
                       **config_overrides):
        return org.Organizer(self.make_config(**config_overrides), self.logger,
                             mode=mode, dry_run=dry_run, protected_paths=protected)

    def make_file(self, name, content=b"hello", modified=None):
        path = self.downloads / name
        path.write_bytes(content)
        if modified is not None:
            stamp = modified.timestamp()
            os.utime(path, (stamp, stamp))
        return path


class ExtensionModeTests(BaseTest):
    def test_different_extensions_go_to_the_right_folder(self):
        expected = {
            "photo.jpg": "Images", "report.pdf": "Documents", "movie.mp4": "Videos",
            "song.mp3": "Audio", "bundle.zip": "Archives", "script.py": "Code",
            "setup.exe": "Installers", "mystery.xyz": "Others", "noextension": "Others",
        }
        organizer = self.make_organizer()
        for name in expected:
            self.make_file(name, content=name.encode())
        for name, folder in expected.items():
            with self.subTest(file=name):
                outcome = organizer.handle_path(self.downloads / name)
                self.assertEqual(outcome, org.MOVED)
                moved = self.downloads / folder / name
                self.assertTrue(moved.is_file())
                self.assertEqual(moved.read_bytes(), name.encode())
                self.assertFalse((self.downloads / name).exists())

    def test_extensions_are_case_insensitive(self):
        organizer = self.make_organizer()
        for name in ("PHOTO.JPG", "Report.PDF", "Song.Mp3"):
            self.make_file(name)
            organizer.handle_path(self.downloads / name)
        self.assertTrue((self.downloads / "Images" / "PHOTO.JPG").is_file())
        self.assertTrue((self.downloads / "Documents" / "Report.PDF").is_file())
        self.assertTrue((self.downloads / "Audio" / "Song.Mp3").is_file())

    def test_extension_map_comes_from_config_not_code(self):
        organizer = self.make_organizer(extension_map={"Pictures": ["JPG"]})
        self.make_file("a.jpg")
        organizer.handle_path(self.downloads / "a.jpg")
        self.assertTrue((self.downloads / "Pictures" / "a.jpg").is_file())


class DateModeTests(BaseTest):
    def test_files_go_to_year_and_month_folders(self):
        organizer = self.make_organizer(mode="date")
        self.make_file("old.txt", modified=datetime(2025, 3, 15, 12, 0))
        self.make_file("new.txt", modified=datetime(2026, 12, 1, 9, 30))
        organizer.handle_path(self.downloads / "old.txt")
        organizer.handle_path(self.downloads / "new.txt")
        self.assertTrue((self.downloads / "2025" / "03-March" / "old.txt").is_file())
        self.assertTrue((self.downloads / "2026" / "12-December" / "new.txt").is_file())

    def test_get_date_folder_names(self):
        path = self.make_file("x.txt", modified=datetime(2026, 11, 20, 8, 0))
        self.assertEqual(file_handler.get_date_folder(path), Path("2026/11-November"))


class DuplicateTests(BaseTest):
    def test_duplicates_get_a_number_and_nothing_is_overwritten(self):
        organizer = self.make_organizer()
        for content in (b"first", b"second", b"third"):
            self.make_file("report.pdf", content=content)
            self.assertEqual(organizer.handle_path(self.downloads / "report.pdf"),
                             org.MOVED)
        docs = self.downloads / "Documents"
        self.assertEqual((docs / "report.pdf").read_bytes(), b"first")
        self.assertEqual((docs / "report_1.pdf").read_bytes(), b"second")
        self.assertEqual((docs / "report_2.pdf").read_bytes(), b"third")

    def test_existing_file_in_destination_is_preserved(self):
        (self.downloads / "Documents").mkdir()
        (self.downloads / "Documents" / "a.pdf").write_bytes(b"precious")
        self.make_file("a.pdf", content=b"new")
        self.make_organizer().handle_path(self.downloads / "a.pdf")
        self.assertEqual((self.downloads / "Documents" / "a.pdf").read_bytes(), b"precious")
        self.assertEqual((self.downloads / "Documents" / "a_1.pdf").read_bytes(), b"new")

    def test_unique_destination_names(self):
        folder = self.root / "dest"
        folder.mkdir()
        (folder / "a.tar.gz").write_bytes(b"x")
        self.assertEqual(file_handler.unique_destination(folder, "a.tar.gz").name,
                         "a_1.tar.gz")
        self.assertEqual(file_handler.unique_destination(folder, "b.txt").name, "b.txt")

    def test_reserve_claims_the_name(self):
        folder = self.root / "dest"
        folder.mkdir()
        first = file_handler.unique_destination(folder, "a.txt", reserve=True)
        second = file_handler.unique_destination(folder, "a.txt", reserve=True)
        self.assertEqual((first.name, second.name), ("a.txt", "a_1.txt"))


class IncompleteDownloadTests(BaseTest):
    def test_temporary_extensions_are_ignored(self):
        organizer = self.make_organizer()
        names = ["movie.mp4.crdownload", "file.part", "x.tmp", "UPPER.CRDOWNLOAD"]
        for name in names:
            self.make_file(name)
            with self.subTest(file=name):
                self.assertEqual(organizer.handle_path(self.downloads / name),
                                 org.SKIPPED)
                self.assertTrue((self.downloads / name).exists())

    def test_hidden_and_system_files_are_ignored(self):
        organizer = self.make_organizer()
        for name in (".DS_Store", "desktop.ini", "~$lock.docx"):
            self.make_file(name)
            with self.subTest(file=name):
                self.assertEqual(organizer.handle_path(self.downloads / name),
                                 org.SKIPPED)


class StabilityTests(BaseTest):
    def test_file_still_being_written_is_not_moved_early(self):
        organizer = self.make_organizer(stability={
            "check_interval_seconds": 0.3, "required_stable_checks": 3,
            "timeout_seconds": 10, "move_retries": 2, "retry_delay_seconds": 0.01})
        path = self.make_file("big.zip", content=b"x")
        writer_done = threading.Event()

        def writer():
            for _ in range(8):
                time.sleep(0.1)  # a new chunk arrives every 0.1 s
                with open(path, "ab") as f:
                    f.write(b"more")
            writer_done.set()

        thread = threading.Thread(target=writer)
        thread.start()
        outcome = organizer.handle_path(path)
        self.assertTrue(writer_done.is_set(), "file was moved before writing finished")
        thread.join()
        self.assertEqual(outcome, org.MOVED)
        moved = self.downloads / "Archives" / "big.zip"
        self.assertEqual(moved.read_bytes(), b"x" + b"more" * 8)  # nothing lost

    def test_file_that_never_stabilizes_is_left_alone(self):
        organizer = self.make_organizer(stability={
            "check_interval_seconds": 0.1, "required_stable_checks": 3,
            "timeout_seconds": 0.6, "move_retries": 2, "retry_delay_seconds": 0.01})
        path = self.make_file("endless.zip")
        keep_writing = threading.Event()
        keep_writing.set()

        def writer():
            while keep_writing.is_set():
                with open(path, "ab") as f:
                    f.write(b"y")
                time.sleep(0.03)

        thread = threading.Thread(target=writer)
        thread.start()
        try:
            outcome = organizer.handle_path(path)
        finally:
            keep_writing.clear()
            thread.join()
        self.assertEqual(outcome, org.SKIPPED)
        self.assertTrue(path.exists())

    def test_shutdown_interrupts_waiting(self):
        organizer = self.make_organizer()
        path = self.make_file("a.pdf")
        organizer.stop_event.set()
        self.assertEqual(organizer.handle_path(path), org.SKIPPED)
        self.assertTrue(path.exists())


class DryRunTests(BaseTest):
    def test_dry_run_changes_nothing(self):
        organizer = self.make_organizer(dry_run=True)
        path = self.make_file("photo.jpg", content=b"pixels")
        before = sorted(p.name for p in self.downloads.iterdir())
        with self.assertLogs(self.logger.name, level="INFO") as captured:
            outcome = organizer.handle_path(path)
        self.assertEqual(outcome, org.PLANNED)
        self.assertTrue(any("DRY RUN" in line and "Images" in line
                            for line in captured.output))
        self.assertEqual(path.read_bytes(), b"pixels")
        self.assertEqual(sorted(p.name for p in self.downloads.iterdir()), before)
        self.assertFalse((self.downloads / "Images").exists())

    def test_dry_run_reports_each_file_only_once(self):
        organizer = self.make_organizer(dry_run=True)
        path = self.make_file("a.pdf")
        self.assertEqual(organizer.handle_path(path), org.PLANNED)
        self.assertEqual(organizer.handle_path(path), org.DUPLICATE)

    def test_dry_run_shows_duplicate_rename(self):
        (self.downloads / "Documents").mkdir()
        (self.downloads / "Documents" / "a.pdf").write_bytes(b"old")
        organizer = self.make_organizer(dry_run=True)
        path = self.make_file("a.pdf", content=b"new")
        with self.assertLogs(self.logger.name, level="INFO") as captured:
            organizer.handle_path(path)
        self.assertTrue(any("a_1.pdf" in line for line in captured.output))


class ErrorHandlingTests(BaseTest):
    def test_permission_error_does_not_crash_and_leaves_file(self):
        organizer = self.make_organizer()
        path = self.make_file("locked.pdf")
        with mock.patch("os.replace", side_effect=PermissionError("in use")):
            outcome = organizer.handle_path(path)
        self.assertEqual(outcome, org.ERROR)
        self.assertTrue(path.exists())
        # No empty leftover file from the name reservation:
        self.assertEqual(list((self.downloads / "Documents").iterdir()), [])
        # The file can be handled again later, once it is no longer locked.
        self.assertEqual(organizer.handle_path(path), org.MOVED)

    def test_missing_file_does_not_crash(self):
        organizer = self.make_organizer()
        self.assertEqual(organizer.handle_path(self.downloads / "ghost.pdf"),
                         org.MISSING)

    def test_unexpected_exception_is_contained(self):
        organizer = self.make_organizer()
        path = self.make_file("a.pdf")
        with mock.patch.object(organizer, "destination_folder",
                               side_effect=RuntimeError("boom")):
            self.assertEqual(organizer.handle_path(path), org.ERROR)
        self.assertTrue(path.exists())


class MultipleEventTests(BaseTest):
    def test_same_file_is_processed_only_once(self):
        organizer = self.make_organizer()
        path = self.make_file("dup.pdf")
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(organizer.handle_path, [str(path)] * 8))
        self.assertEqual(outcomes.count(org.MOVED), 1)
        others = [o for o in outcomes if o != org.MOVED]
        self.assertTrue(all(o in (org.DUPLICATE, org.MISSING) for o in others))
        self.assertEqual([p.name for p in (self.downloads / "Documents").iterdir()],
                         ["dup.pdf"])


class SafetyTests(BaseTest):
    def test_config_and_log_files_are_never_moved(self):
        config_file = self.make_file("config.json", content=b"{}")
        log_file = self.make_file("organizer.log", content=b"log")
        organizer = self.make_organizer(protected=[config_file, log_file])
        self.assertEqual(organizer.handle_path(config_file), org.SKIPPED)
        self.assertEqual(organizer.handle_path(log_file), org.SKIPPED)
        self.assertTrue(config_file.exists() and log_file.exists())

    def test_application_files_are_protected(self):
        organizer = self.make_organizer()
        for name in org.APP_FILES:
            self.assertIsNotNone(organizer.skip_reason(org.APP_DIR / name), name)

    def test_directories_are_skipped(self):
        organizer = self.make_organizer()
        folder = self.downloads / "SomeFolder"
        folder.mkdir()
        self.assertEqual(organizer.handle_path(folder), org.SKIPPED)
        self.assertTrue(folder.is_dir())


class FakeExecutor:
    """Collects submitted jobs instead of running them."""

    def __init__(self):
        self.paths = []

    def submit(self, func, path):
        self.paths.append(path)


class WatchHandlerTests(BaseTest):
    def setUp(self):
        super().setUp()
        self.executor = FakeExecutor()
        self.handler = org.DownloadsHandler(self.make_organizer(), self.executor)
        (self.downloads / "Images").mkdir()

    def test_top_level_file_creation_is_handled(self):
        path = str(self.downloads / "new.pdf")
        self.handler.on_created(FileCreatedEvent(path))
        self.assertEqual(self.executor.paths, [path])

    def test_directory_events_are_ignored(self):
        self.handler.on_created(DirCreatedEvent(str(self.downloads / "NewDir")))
        self.assertEqual(self.executor.paths, [])

    def test_files_in_subfolders_are_ignored(self):
        self.handler.on_created(FileCreatedEvent(str(self.downloads / "Images" / "a.jpg")))
        self.assertEqual(self.executor.paths, [])

    def test_own_move_into_subfolder_is_ignored(self):
        self.handler.on_moved(FileMovedEvent(str(self.downloads / "a.jpg"),
                                             str(self.downloads / "Images" / "a.jpg")))
        self.assertEqual(self.executor.paths, [])

    def test_browser_rename_after_download_is_handled(self):
        final = str(self.downloads / "movie.mp4")
        self.handler.on_moved(FileMovedEvent(str(self.downloads / "movie.mp4.crdownload"),
                                             final))
        self.assertEqual(self.executor.paths, [final])


class ConfigTests(BaseTest):
    def test_shipped_config_is_valid(self):
        config = org.load_config(PROJECT_DIR / "config.json")
        self.assertEqual(config["extension_lookup"][".jpg"], "Images")
        self.assertIn(".crdownload", config["ignored_extensions"])

    def test_extensions_are_normalized(self):
        config = org.validate_config({
            "downloads_folder": str(self.downloads),
            "extension_map": {"Pictures": ["JPG", " .Png "]}})
        self.assertEqual(config["extension_lookup"], {".jpg": "Pictures", ".png": "Pictures"})

    def test_invalid_settings_are_rejected(self):
        base = {"downloads_folder": str(self.downloads),
                "extension_map": {"Images": [".jpg"]}}
        bad_variants = [
            dict(base, mode="alphabet"),
            dict(base, extension_map={}),
            dict(base, extension_map={"../escape": [".jpg"]}),
            dict(base, stability={"check_interval_seconds": 0}),
            {"extension_map": base["extension_map"]},
        ]
        for raw in bad_variants:
            with self.subTest(raw=raw):
                with self.assertRaises(org.ConfigError):
                    org.validate_config(raw)

    def test_environment_variables_in_folder_path_are_expanded(self):
        with mock.patch.dict(os.environ, {"ORGANIZER_TEST_HOME": str(self.root)}):
            config = org.validate_config({
                "downloads_folder": "$ORGANIZER_TEST_HOME/Downloads",
                "extension_map": {"Images": [".jpg"]}})
        self.assertEqual(Path(config["downloads_folder"]), self.downloads)

    def test_missing_config_file(self):
        with self.assertRaises(org.ConfigError):
            org.load_config(self.root / "nope.json")


if __name__ == "__main__":
    unittest.main()
