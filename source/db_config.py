"""Portable SQLite database location for Sloyka.

Override SLOYKA_DB_PATH when hosting on a platform with persistent storage.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# Default on Windows, macOS and Linux: <project>/data/sloyka.db
path_value = os.environ.get("SLOYKA_DB_PATH", "").strip()
DB_PATH = Path(path_value).expanduser() if path_value else BASE_DIR / "data" / "sloyka.db"

# If a relative path is provided, interpret it relative to the project.
if not DB_PATH.is_absolute():
    DB_PATH = BASE_DIR / DB_PATH

DB_PATH = DB_PATH.resolve()
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
