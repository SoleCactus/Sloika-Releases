"""Create a consistent SQLite backup and send it to the founder in Telegram.

Run independently from bot.py: python backup.py
Can be scheduled every 12 hours using cron or the hosting panel.
"""
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import telebot
import sloikaToken
from db_config import DB_PATH


def create_backup(destination: Path) -> None:
    # Do not accidentally create and send a brand-new, empty database.
    if not DB_PATH.is_file():
        raise FileNotFoundError(f"Database does not exist: {DB_PATH}")

    # Read-only source + SQLite Online Backup API = consistent snapshot.
    with closing(sqlite3.connect(DB_PATH.as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(destination)) as target:
            source.backup(target)

    # Fail the scheduled task if the resulting database is corrupt.
    with closing(sqlite3.connect(destination)) as check:
        if check.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("SQLite backup integrity check failed")


def main() -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S")
    with TemporaryDirectory(prefix="sloyka_backup_", dir=DB_PATH.parent) as directory:
        backup_file = Path(directory) / f"sloyka_{stamp}_UTC.db"
        create_backup(backup_file)

        bot = telebot.TeleBot(sloikaToken.TOKEN)
        with backup_file.open("rb") as db_file:
            bot.send_document(
                chat_id=int(sloikaToken.founder),
                document=db_file,
                caption=f"🥐 Sloyka SQLite backup · {stamp} UTC",
            )

    print(f"Backup sent successfully at {stamp} UTC")


if __name__ == "__main__":
    main()
