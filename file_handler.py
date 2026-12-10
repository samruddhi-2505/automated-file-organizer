"""
file_handler.py
---------------
Low-level file helpers used by the organizer.

This module only deals with files. It knows nothing about watchdog, the
config file or logging, which keeps it small and easy to test.

What lives here:
    * extension helpers (case-insensitive)
    * building the Year/Month folder name for "sort by date" mode
    * waiting until a file has finished downloading (size stops changing)
    * choosing a name that never overwrites an existing file
    * moving a file safely (with a dry-run mode)
"""

import os
import time
from datetime import datetime
from pathlib import Path

# Month names are written out here instead of using strftime("%B"), because
# strftime depends on the computer's language settings.
MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]

# Possible results of wait_until_stable()
STABLE = "stable"      # size stopped changing: safe to move
MISSING = "missing"    # file disappeared while we were waiting
TIMEOUT = "timeout"    # file kept changing for too long: give up
STOPPED = "stopped"    # the application is shutting down


# --------------------------------------------------------------------------
# Extensions and date folders
# --------------------------------------------------------------------------

def get_extension(path):
    """Return the lowercase extension with its dot, e.g. 'Photo.JPG' -> '.jpg'."""
    return Path(path).suffix.lower()


def has_ignored_extension(path, ignored_extensions):
    """True if the file has a temporary/incomplete-download extension.

    `ignored_extensions` must already be a set of lowercase extensions
    (organizer.validate_config takes care of that).
    """
    return get_extension(path) in ignored_extensions


def get_date_folder(path):
    """Return a relative folder like Path('2026/12-December').

    The year and month come from the file's LAST MODIFIED time, so they are
    generated automatically and never hardcoded.
    """
    modified = datetime.fromtimestamp(os.path.getmtime(path))
    month_name = MONTH_NAMES[modified.month - 1]
    return Path(str(modified.year)) / f"{modified.month:02d}-{month_name}"


# --------------------------------------------------------------------------
# Waiting for a download to finish
# --------------------------------------------------------------------------

def wait_until_stable(path, interval=1.0, required_checks=3, timeout=300.0,
                      stop_event=None):
    """Wait until the file size stays the same for `required_checks` checks.

    A file that is still being downloaded or copied keeps growing, so moving
    it early would break it. We look at the size every `interval` seconds and
    only return STABLE after the size has been identical several times in a row.

    Returns one of: STABLE, MISSING, TIMEOUT, STOPPED.
    """
    deadline = time.monotonic() + timeout
    last_size = None
    stable_checks = 0

    while True:
        try:
            size = os.path.getsize(path)
        except FileNotFoundError:
            return MISSING
        except OSError:
            size = None  # cannot read the size right now; treat as "not stable yet"

        if size is not None and size == last_size:
            stable_checks += 1
        else:
            stable_checks = 0
            last_size = size

        if stable_checks >= required_checks:
            return STABLE
        if time.monotonic() >= deadline:
            return TIMEOUT

        # Sleep, but wake up immediately if the application is shutting down.
        if stop_event is not None:
            if stop_event.wait(interval):
                return STOPPED
        else:
            time.sleep(interval)


# --------------------------------------------------------------------------
# Duplicate-safe names and moving
# --------------------------------------------------------------------------

def _split_name(filename):
    """Split 'report.pdf' -> ('report', '.pdf'); keep '.tar.gz' together."""
    stem, suffix = os.path.splitext(filename)
    if stem.lower().endswith(".tar"):
        stem, suffix = stem[:-4], ".tar" + suffix
    return stem, suffix


def unique_destination(dest_dir, filename, reserve=False):
    """Return a path inside `dest_dir` that does not exist yet.

    report.pdf exists -> try report_1.pdf, then report_2.pdf, and so on.

    reserve=False  only looks (used by dry-run, touches nothing).
    reserve=True   also creates an empty placeholder file with an exclusive
                   "create" call. That call fails if the name is taken, so
                   the name is claimed atomically and nothing can be
                   overwritten, even if two files race for the same name.
    """
    dest_dir = Path(dest_dir)
    stem, suffix = _split_name(filename)
    counter = 0

    while True:
        name = filename if counter == 0 else f"{stem}_{counter}{suffix}"
        candidate = dest_dir / name

        if reserve:
            try:
                with open(candidate, "xb"):  # "x" = fail if it already exists
                    return candidate
            except FileExistsError:
                pass  # name taken: try the next number
        elif not os.path.lexists(candidate):
            return candidate

        counter += 1


def _remove_placeholder(path):
    """Delete the empty placeholder created by unique_destination(reserve=True)."""
    try:
        if os.path.getsize(path) == 0:
            os.remove(path)
    except OSError:
        pass


def move_file(src, dest_dir, dry_run=False, retries=3, retry_delay=2.0):
    """Move `src` into `dest_dir` without ever overwriting anything.

    Returns the final destination path.
    In dry-run mode nothing is created or moved; the returned path is only
    the planned destination.

    Raises FileNotFoundError, PermissionError or OSError. The caller
    (organizer.py) catches them so the application never crashes.
    """
    src = Path(src)
    dest_dir = Path(dest_dir)

    if dry_run:
        return unique_destination(dest_dir, src.name, reserve=False)

    dest_dir.mkdir(parents=True, exist_ok=True)
    destination = unique_destination(dest_dir, src.name, reserve=True)

    try:
        attempts = max(1, retries)
        for attempt in range(1, attempts + 1):
            try:
                # os.replace is atomic on one drive. It replaces only our own
                # empty placeholder, never somebody else's file.
                os.replace(src, destination)
                return destination
            except PermissionError:
                # On Windows this usually means "another program is using it".
                if attempt == attempts:
                    raise
                time.sleep(retry_delay)
    except BaseException:
        _remove_placeholder(destination)  # do not leave an empty file behind
        raise
