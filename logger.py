"""
logger.py
---------
Sets up logging for the whole application.

Every message gets a date and time, for example:
    2026-12-05 14:03:21 | INFO    | MOVED: photo.jpg -> Images/photo.jpg

Messages go to the console and (normally) to organizer.log.
"""

import logging
from pathlib import Path

LOGGER_NAME = "file_organizer"
LOG_FORMAT = "%(asctime)s | %(levelname)-7s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def setup_logger(log_path, file_logging=True, console=True):
    """Create and return the application logger.

    log_path      where organizer.log should be written
    file_logging  False in dry-run mode, so a dry run writes no files at all
    console       False in the tests, to keep the output quiet
    """
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    shutdown_logger(logger)  # remove old handlers so lines are never duplicated
    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)

    if file_logging:
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    if console:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    if not logger.handlers:
        logger.addHandler(logging.NullHandler())

    return logger


def shutdown_logger(logger):
    """Close and remove every handler (releases the log file)."""
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)
