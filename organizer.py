"""
organizer.py
------------
The "brain" of the application.

It contains:
    * load_config / validate_config  - read and check config.json
    * Organizer                      - decides where ONE file goes and moves it
    * DownloadsHandler               - the watchdog handler that reacts to
                                       new files in the Downloads folder
    * scan_existing_files            - optional: queue files already present

The low-level file work (waiting, duplicate names, moving) is in file_handler.py.
"""

import copy
import json
import os
import threading
from pathlib import Path

from watchdog.events import FileSystemEventHandler

import file_handler

# Folder that contains this program. Used to protect our own files.
APP_DIR = Path(__file__).resolve().parent
APP_FILES = (
    "main.py", "organizer.py", "file_handler.py", "logger.py",
    "config.json", "organizer.log", "requirements.txt", "README.md",
)

VALID_MODES = ("extension", "date")

# Outcomes returned by Organizer.handle_path()
MOVED = "moved"
PLANNED = "planned"        # dry-run: the move was only reported
SKIPPED = "skipped"
MISSING = "missing"
DUPLICATE = "duplicate"    # another event for a file already being handled
ERROR = "error"

DEFAULT_STABILITY = {
    "check_interval_seconds": 1.0,
    "required_stable_checks": 3,
    "timeout_seconds": 300,
    "move_retries": 3,
    "retry_delay_seconds": 2.0,
}
DEFAULT_IGNORED_EXTENSIONS = [".crdownload", ".part", ".tmp"]
DEFAULT_IGNORED_FILENAMES = ["desktop.ini", "thumbs.db", ".ds_store"]


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

class ConfigError(Exception):
    """Raised when config.json is missing or contains invalid settings."""


def _normalize_ext(ext):
    """'JPG' / '.JPG' / ' .jpg ' -> '.jpg'"""
    if not isinstance(ext, str) or not ext.strip():
        raise ConfigError(f"Invalid extension in config: {ext!r}")
    ext = ext.strip().lower()
    return ext if ext.startswith(".") else "." + ext


def _check_folder_name(name):
    """Folder names must be plain names, so files cannot escape Downloads."""
    if (not isinstance(name, str) or not name.strip()
            or name in (".", "..") or "/" in name or "\\" in name):
        raise ConfigError(f"Invalid folder name in config: {name!r}")


def validate_config(raw):
    """Check a config dictionary and return a cleaned-up copy.

    Besides validating, it prepares fast lookups:
        extension_lookup   {".jpg": "Images", ...}
        ignored_extensions a set of lowercase extensions
    """
    if not isinstance(raw, dict):
        raise ConfigError("config.json must contain a JSON object.")
    config = copy.deepcopy(raw)

    folder = config.get("downloads_folder")
    if not isinstance(folder, str) or not folder.strip():
        raise ConfigError('"downloads_folder" must be a non-empty string.')
    # "~" and Windows variables such as %USERPROFILE% are expanded here.
    config["downloads_folder"] = os.path.abspath(
        os.path.expandvars(os.path.expanduser(folder)))

    mode = config.get("mode", "extension")
    if mode not in VALID_MODES:
        raise ConfigError(f'"mode" must be one of {VALID_MODES}, not {mode!r}.')
    config["mode"] = mode

    extension_map = config.get("extension_map")
    if not isinstance(extension_map, dict) or not extension_map:
        raise ConfigError('"extension_map" must be a non-empty JSON object.')
    lookup = {}
    for folder_name, extensions in extension_map.items():
        _check_folder_name(folder_name)
        if not isinstance(extensions, list):
            raise ConfigError(f'extension_map["{folder_name}"] must be a list.')
        for ext in extensions:
            lookup[_normalize_ext(ext)] = folder_name
    config["extension_lookup"] = lookup

    config["fallback_folder"] = config.get("fallback_folder", "Others")
    _check_folder_name(config["fallback_folder"])

    config["ignored_extensions"] = {
        _normalize_ext(e)
        for e in config.get("ignored_extensions", DEFAULT_IGNORED_EXTENSIONS)
    }
    config["ignored_filenames"] = {
        str(n).lower()
        for n in config.get("ignored_filenames", DEFAULT_IGNORED_FILENAMES)
    }

    stability = dict(DEFAULT_STABILITY)
    stability.update(config.get("stability", {}))
    for key, value in stability.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ConfigError(f'stability["{key}"] must be a positive number.')
    config["stability"] = stability

    config["log_file"] = config.get("log_file", "organizer.log")
    return config


def load_config(path):
    """Read config.json from disk and validate it."""
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raise ConfigError(f"Config file not found: {path}")
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Config file is not valid JSON ({path}): {exc}")
    return validate_config(raw)


def default_protected_paths():
    """Paths of our own files. They are never moved."""
    return [APP_DIR / name for name in APP_FILES]


def _norm(path):
    """Normalised absolute path, used to compare paths reliably."""
    return os.path.normcase(os.path.abspath(os.fsdecode(path)))


# --------------------------------------------------------------------------
# The Organizer
# --------------------------------------------------------------------------

class Organizer:
    """Decides where one file belongs and moves it (or reports the plan)."""

    def __init__(self, config, logger, mode=None, dry_run=False,
                 protected_paths=None):
        self.config = config
        self.logger = logger
        self.mode = mode or config["mode"]
        if self.mode not in VALID_MODES:
            raise ConfigError(f"Unknown mode: {self.mode!r}")
        self.dry_run = dry_run
        self.downloads = config["downloads_folder"]

        self._downloads_key = _norm(self.downloads)
        paths = default_protected_paths() + list(protected_paths or [])
        self._protected = {_norm(p) for p in paths}

        self.stop_event = threading.Event()   # set when the app is shutting down
        self._lock = threading.Lock()
        self._claimed = set()                 # files currently being handled

    # ---- small decisions ---------------------------------------------------

    def is_top_level(self, path):
        """True if `path` sits directly inside the Downloads folder."""
        return _norm(os.path.dirname(os.path.abspath(path))) == self._downloads_key

    def skip_reason(self, path):
        """Return why a path must be ignored, or None if it should be handled."""
        name = os.path.basename(path)
        if os.path.isdir(path):
            return "is a directory"
        if _norm(path) in self._protected:
            return "protected application file"
        if (name.startswith(".") or name.startswith("~$")
                or name.lower() in self.config["ignored_filenames"]):
            return "hidden or system file"
        if file_handler.has_ignored_extension(path, self.config["ignored_extensions"]):
            return "temporary or incomplete download"
        return None

    def category_for(self, path):
        """Mode 1: the folder name for this file's extension (case-insensitive)."""
        ext = file_handler.get_extension(path)
        return self.config["extension_lookup"].get(ext, self.config["fallback_folder"])

    def destination_folder(self, path):
        """The folder the file should be moved into, based on the mode."""
        if self.mode == "extension":
            return Path(self.downloads) / self.category_for(path)
        return Path(self.downloads) / file_handler.get_date_folder(path)

    def _display(self, path):
        """Path relative to Downloads, for short log lines."""
        try:
            return os.path.relpath(path, self.downloads)
        except ValueError:  # e.g. different drive on Windows
            return str(path)

    # ---- the main entry point ---------------------------------------------

    def handle_path(self, path):
        """Organize one file and return an outcome string.

        Safe to call from several threads and several times for the same file:
        the first call claims the file, the others return DUPLICATE.
        """
        path = os.path.abspath(os.fsdecode(path))
        key = _norm(path)

        with self._lock:
            if key in self._claimed:
                self.logger.debug("Duplicate event ignored: %s", path)
                return DUPLICATE
            self._claimed.add(key)

        keep_claim = False
        try:
            outcome = self._process(path)
            # In dry-run the file stays where it is, so keep the claim; otherwise
            # every new event for it would print the same plan again.
            keep_claim = outcome == PLANNED
            return outcome
        except Exception as exc:  # last safety net: never crash the watcher
            self.logger.error("ERROR: unexpected problem with %s: %s", path, exc)
            return ERROR
        finally:
            if not keep_claim:
                with self._lock:
                    self._claimed.discard(key)

    def _process(self, path):
        name = os.path.basename(path)

        reason = self.skip_reason(path)
        if reason:
            self.logger.info("SKIPPED: %s (%s)", name, reason)
            return SKIPPED

        # Step 5: wait for the download/copy to finish.
        stab = self.config["stability"]
        status = file_handler.wait_until_stable(
            path,
            interval=stab["check_interval_seconds"],
            required_checks=int(stab["required_stable_checks"]),
            timeout=stab["timeout_seconds"],
            stop_event=self.stop_event,
        )
        if status == file_handler.MISSING:
            self.logger.info("SKIPPED: %s (no longer exists, already moved or deleted)", name)
            return MISSING
        if status == file_handler.TIMEOUT:
            self.logger.warning("SKIPPED: %s (still changing after %ss, left untouched)",
                                name, stab["timeout_seconds"])
            return SKIPPED
        if status == file_handler.STOPPED:
            self.logger.info("SKIPPED: %s (application is stopping, left untouched)", name)
            return SKIPPED

        # Decide the destination and move (or just plan the move).
        try:
            folder = self.destination_folder(path)
            destination = file_handler.move_file(
                path, folder,
                dry_run=self.dry_run,
                retries=int(stab["move_retries"]),
                retry_delay=stab["retry_delay_seconds"],
            )
        except FileNotFoundError:
            self.logger.info("SKIPPED: %s (disappeared before it could be moved)", name)
            return MISSING
        except PermissionError as exc:
            self.logger.error("ERROR: cannot move %s (permission denied or file in use): %s",
                              name, exc)
            return ERROR
        except OSError as exc:
            self.logger.error("ERROR: cannot move %s: %s", name, exc)
            return ERROR

        if self.dry_run:
            self.logger.info("[DRY RUN] Would move: %s -> %s",
                             name, self._display(destination))
            return PLANNED
        self.logger.info("MOVED: %s -> %s", name, self._display(destination))
        return MOVED


# --------------------------------------------------------------------------
# watchdog integration
# --------------------------------------------------------------------------

class DownloadsHandler(FileSystemEventHandler):
    """Turns watchdog events into calls to Organizer.handle_path.

    * Only top-level files in Downloads are considered (non-recursive).
    * Directory events are ignored.
    * Browsers download into 'file.crdownload' and RENAME it when finished,
      so rename events are handled too (using the new name).
    * Our own moves go from Downloads into a subfolder; the destination is not
      top-level, so they are ignored and cannot trigger a loop.
    """

    def __init__(self, organizer, executor):
        super().__init__()
        self.organizer = organizer
        self.executor = executor

    def on_created(self, event):
        if not event.is_directory:
            self._submit(event.src_path)

    def on_moved(self, event):
        if not event.is_directory:
            self._submit(event.dest_path)

    def _submit(self, path):
        path = os.fsdecode(path)
        if not self.organizer.is_top_level(path):
            return
        try:
            # Run in a worker thread so waiting for one big download does not
            # block events for other files.
            self.executor.submit(self.organizer.handle_path, path)
        except RuntimeError:
            pass  # the executor is already shut down (application is stopping)


def scan_existing_files(organizer, executor):
    """Queue the files already in Downloads (used by --scan-existing)."""
    try:
        with os.scandir(organizer.downloads) as entries:
            files = sorted((e for e in entries if e.is_file(follow_symlinks=False)),
                           key=lambda e: e.name)
    except OSError as exc:
        organizer.logger.error("ERROR: cannot list %s: %s", organizer.downloads, exc)
        return []
    return [executor.submit(organizer.handle_path, e.path) for e in files]
