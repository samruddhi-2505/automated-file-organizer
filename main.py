"""
main.py
-------
Entry point: reads the command-line options and config.json, then watches the
Downloads folder until you press Ctrl+C.

Examples:
    python main.py                      # use the settings from config.json
    python main.py --mode date          # sort by modified date
    python main.py --mode extension --dry-run
    python main.py --dry-run --scan-existing
"""

import argparse
import signal
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from watchdog.observers import Observer

from logger import setup_logger, shutdown_logger
from organizer import (APP_DIR, ConfigError, DownloadsHandler, Organizer,
                       load_config, scan_existing_files)

WORKER_THREADS = 4  # how many files can wait for stability at the same time


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Automatically organize new files in your Downloads folder.")
    parser.add_argument("--mode", choices=["extension", "date"],
                        help="how to sort files (default: the 'mode' in config.json)")
    parser.add_argument("--dry-run", action="store_true",
                        help="only show what would be moved; change nothing")
    parser.add_argument("--config", default=str(APP_DIR / "config.json"),
                        help="path to the config file (default: config.json next to main.py)")
    parser.add_argument("--scan-existing", action="store_true",
                        help="also organize files already in the folder at startup "
                             "(by default only NEW files are handled)")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)

    # Windows consoles often use a legacy encoding. Make sure an unusual
    # character in a file name can never crash the program while logging.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

    # 1. Load settings. Command-line options override config.json.
    config_path = Path(args.config).expanduser().resolve()
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    downloads = Path(config["downloads_folder"])
    if not downloads.is_dir():
        print(f"Configuration error: downloads folder does not exist: {downloads}",
              file=sys.stderr)
        return 2

    mode = args.mode or config["mode"]

    # 2. Logging. The log file sits next to the config file.
    log_path = Path(config["log_file"]).expanduser()
    if not log_path.is_absolute():
        log_path = config_path.parent / log_path
    logger = setup_logger(log_path, file_logging=not args.dry_run)

    # 3. Build the organizer. Config and log are protected from being moved.
    organizer = Organizer(config, logger, mode=mode, dry_run=args.dry_run,
                          protected_paths=[config_path, log_path])
    executor = ThreadPoolExecutor(max_workers=WORKER_THREADS,
                                  thread_name_prefix="organizer")

    # 4. Start watching (non-recursive: only the top level of Downloads).
    observer = Observer()
    observer.schedule(DownloadsHandler(organizer, executor), str(downloads),
                      recursive=False)

    stop = threading.Event()

    def request_stop(signum, frame):
        stop.set()

    signal.signal(signal.SIGINT, request_stop)    # Ctrl+C
    signal.signal(signal.SIGTERM, request_stop)   # `kill <pid>`

    logger.info("Watching %s | mode=%s | dry_run=%s", downloads, mode, args.dry_run)
    if args.dry_run:
        logger.info("DRY RUN: no files will be moved and no log file is written.")
    observer.start()

    if args.scan_existing:
        scan_existing_files(organizer, executor)

    logger.info("Press Ctrl+C to stop.")
    try:
        while not stop.is_set():
            stop.wait(0.5)
    finally:
        # Safe shutdown: stop watching, tell waiting workers to give up
        # (their files stay untouched), let in-flight moves finish.
        logger.info("Stopping...")
        organizer.stop_event.set()
        observer.stop()
        observer.join()
        executor.shutdown(wait=True)
        logger.info("Stopped cleanly.")
        shutdown_logger(logger)
    return 0


if __name__ == "__main__":
    sys.exit(main())
