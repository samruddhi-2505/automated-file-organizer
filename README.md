# Automated File Organizer (Windows)

A small Python program that watches your Downloads folder and automatically moves
new files into tidy subfolders, either **by file type** or **by date**.
Written for Windows 10/11, and it also runs on macOS and Linux.

## Features

- **Two modes**
  - `extension`: `Images`, `Documents`, `Videos`, `Audio`, `Archives`, `Code`, `Installers`, `Others`
  - `date`: `Downloads\2026\12-December\` (year and month come from the file's last-modified time)
- **Live monitoring** with `watchdog` (top-level files only, not recursive)
- **Waits for downloads to finish**: a file is moved only after its size stops changing
- **Safe by design**
  - never overwrites: `report.pdf` becomes `report_1.pdf`, `report_2.pdf`, ...
  - ignores `.crdownload` (Chrome/Edge), `.part` (Firefox), `.tmp` and similar files
  - ignores folders, hidden/system files (`desktop.ini`, `Thumbs.db`, `~$` Office lock files),
    `config.json`, `organizer.log` and the program's own files
  - handles permission errors, vanished files and files in use without crashing
  - extensions are case-insensitive (`.JPG` = `.jpg`)
  - the same file is never processed twice
- **Everything is configurable** in `config.json`, with no code changes
- **Dry run** (`--dry-run`): see what would happen without touching anything
- **Logging** with timestamps to `organizer.log`

## Installation (Windows)

Requires Python 3.10 or newer (check with `py --version`; get it from python.org and tick
"Add python.exe to PATH" / keep the `py` launcher).

Open **Command Prompt** or **PowerShell**:

```bat
cd path\to\automated-file-organizer

py -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
```

> **PowerShell says "running scripts is disabled"?** Either use Command Prompt (`cmd`), or run
> `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` once in that window and then
> run `.venv\Scripts\Activate.ps1`. This only affects the current window.

Every time you open a new terminal, activate the environment again with
`.venv\Scripts\activate` before running the program.

## Project structure

```
automated-file-organizer\
    main.py            command-line options, startup, safe shutdown
    organizer.py       config loading, the Organizer (decisions) and the watchdog handler
    file_handler.py    file helpers: stability check, duplicate names, safe move, date folders
    logger.py          logging setup (console + organizer.log)
    config.json        all settings
    requirements.txt   watchdog
    README.md
    tests\
        test_organizer.py
```

### How the pieces work together

1. `main.py` reads the command-line options and `config.json`, sets up logging, starts a
   watchdog observer on the Downloads folder and waits.
2. When a file appears (or a browser renames `x.pdf.crdownload` to `x.pdf`), the watchdog handler in
   `organizer.py` hands the path to a small pool of worker threads. Waiting for one big download
   therefore never blocks other files.
3. `Organizer.handle_path()` first claims the file (so duplicate events for it are ignored),
   skips anything that must not be touched, and waits until the file size is stable.
4. It picks the destination folder (by extension from `config.json`, or by modified date).
5. `file_handler.move_file()` reserves a free file name (adding `_1`, `_2`, ... if needed),
   then moves the file atomically. If Windows reports the file as in use, it retries a few times.
6. Every outcome (moved, skipped, error) is written to the console and `organizer.log`.

## Configuration

Edit `config.json`; no Python changes needed.

| Key | Meaning |
|---|---|
| `downloads_folder` | Folder to watch. `~/Downloads` means your Downloads folder. Windows variables work too, e.g. `%USERPROFILE%\\Downloads` |
| `mode` | Default mode: `"extension"` or `"date"` |
| `log_file` | Log file name, created next to `config.json` |
| `fallback_folder` | Folder for unknown extensions (default `Others`) |
| `extension_map` | `{"FolderName": [".ext", ...]}`: add or change categories freely |
| `ignored_extensions` | Temporary extensions that are never moved |
| `ignored_filenames` | File names that are never moved |
| `stability.check_interval_seconds` | Seconds between size checks |
| `stability.required_stable_checks` | Identical size checks in a row before moving |
| `stability.timeout_seconds` | Give up on a file that keeps changing this long |
| `stability.move_retries` / `retry_delay_seconds` | Retries when a file is locked ("in use") |

**Windows path tip:** in JSON a backslash must be doubled: `"C:\\Users\\Sam\\Downloads"`.
Forward slashes also work: `"C:/Users/Sam/Downloads"`.

**OneDrive tip:** if your Downloads folder is redirected into OneDrive, `~/Downloads` may not be
the real location. Check in File Explorer (right-click Downloads, Properties, Location) and put
that exact path in `config.json`.

Command-line options override `mode`; everything else comes from the file.

## How to run

```bat
python main.py                         :: use settings from config.json
python main.py --mode extension        :: sort by file type
python main.py --mode date             :: sort by modified date
python main.py --dry-run               :: only show what would be moved
```

### Command-line examples

```bat
python main.py --mode extension --dry-run     :: preview type-based sorting
python main.py --mode date --dry-run          :: preview date-based sorting
python main.py --dry-run --scan-existing      :: preview what would happen to files already there
python main.py --mode date --scan-existing    :: also organize files already in the folder
python main.py --config C:\path\to\other.json :: use a different config file
```

| Option | Meaning |
|---|---|
| `--mode extension\|date` | Sorting mode (default: from `config.json`) |
| `--dry-run` | Print planned moves; move nothing; write no log file |
| `--scan-existing` | Also handle files already in the folder at startup (default: only **new** files) |
| `--config PATH` | Use another config file |

**Recommended first run:** `python main.py --dry-run --scan-existing`, read the plan, then
decide. Without `--scan-existing` the program only reacts to files that appear after it starts.

To try it on a throw-away folder first, copy `config.json` to `test-config.json`, set
`downloads_folder` to something like `C:\\Users\\YourName\\Desktop\\test-downloads`, create that
folder, and run `python main.py --config test-config.json`.

### Stopping safely

Press **Ctrl+C** in the terminal window that is running the program. It stops watching, tells files
that are still "waiting for their download to finish" to give up (they stay untouched where they
are), lets any move in progress complete, and exits with `Stopped cleanly.`

Avoid closing the console window with the X button or ending `python.exe` in Task Manager while a
move is in progress. Press Ctrl+C first and wait for the message.

## Testing

All tests use temporary folders with dummy files. Your real Downloads folder is never touched.

```bat
python -m unittest discover -s tests -v
```

They cover: different/upper/lowercase extensions, both modes, duplicate names, incomplete
downloads, files still being written, a file that never stabilizes, dry-run, permission errors,
missing files, repeated events for one file, protected files, folders, the watchdog event
handler and config validation.

## Known limitations

- **Timing:** a file is only moved after it has been unchanged for about
  `check_interval_seconds x required_stable_checks` seconds (3 s by default).
- **Only top-level files** are handled. Files inside subfolders are never touched.
- **Date mode uses the last-modified time**, which for copied files may be older than the day you
  downloaded them.
- **Downloads that pause longer than the stability window** while the file has no temporary
  extension could be moved early. Browsers use `.crdownload`/`.part`, which avoids this.
  Increase `required_stable_checks` for flaky networks.
- **Files held open by another program** (or briefly locked by antivirus) may fail to move. They
  are retried, then logged as errors and left in place; they are not retried until a new event
  for the file arrives.
- **Hidden files** (names starting with `.` or `~$`) and system files like `desktop.ini` are
  ignored on purpose.
- **Shortcuts (`.lnk`)** and other unknown types go to `Others`.
- Moves stay inside the Downloads folder (same drive), so they are fast and atomic.
- Network drives and some cloud-synced folders may not deliver reliable file-system events.
- Windows paths longer than 260 characters can fail; those errors are logged, not fatal.
- There is no undo. Use `--dry-run` first.
- The test suite and a live run were verified on Linux. The code uses only cross-platform calls
  (`os.replace`, `pathlib`, watchdog's native Windows backend), but run the tests once on your PC
  to confirm everything passes there.
