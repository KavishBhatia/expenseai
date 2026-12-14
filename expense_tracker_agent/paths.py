"""Where the SQLite databases live.

They used to be opened relative to the working directory, so starting the app from another
folder silently created a second, empty database. They are now anchored to the project
folder, and can be moved with an environment variable (also settable in .env):

    EXPENSE_DB_PATH   path of expenses.db
    TRIPS_DB_PATH     path of trips.db

Backups (scripts/backup_db.py and the Backup page share these rules):

    EXPENSE_BACKUP_DIR   folder of the dated backups
    EXPENSE_BACKUP_LOG   log file the backup script writes
"""
import os
import sys
from pathlib import Path
from typing import Mapping, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def resolve_db_path(env_var: str, filename: str,
                    environ: Optional[Mapping[str, str]] = None) -> Path:
    """The override from `env_var` if set (and not blank), else `<project root>/<filename>`."""
    environ = os.environ if environ is None else environ
    override = (environ.get(env_var) or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return PROJECT_ROOT / filename


def _override(var: str, environ: Mapping[str, str]) -> Optional[Path]:
    value = (environ.get(var) or "").strip()
    return Path(value).expanduser().resolve() if value else None


# Written by scripts/backup_db.py after a fully successful nightly run (local copies and Drive uploads).
BACKUP_SUCCESS_MARKER = "last_success.txt"


def backup_dir(environ: Optional[Mapping[str, str]] = None, platform: Optional[str] = None) -> Path:
    """Where dated backups are written: EXPENSE_BACKUP_DIR, else the platform default."""
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    override = _override("EXPENSE_BACKUP_DIR", environ)
    if override:
        return override
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ExpenseTracker" / "backups"
    return Path.home() / ".local" / "share" / "expense_tracker" / "backups"


def backup_log_file(environ: Optional[Mapping[str, str]] = None, platform: Optional[str] = None) -> Path:
    """The backup script's log file: EXPENSE_BACKUP_LOG, else the platform default."""
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    override = _override("EXPENSE_BACKUP_LOG", environ)
    if override:
        return override
    if platform == "darwin":
        return Path.home() / "Library" / "Logs" / "expense_tracker_backup.log"
    return Path.home() / ".local" / "state" / "expense_tracker" / "backup.log"
