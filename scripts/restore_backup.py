"""Load a backup made by Tally into a new, empty database.

Usage: python -m scripts.restore_backup tally-20270103T022000Z.zip
Asks for the connection string at a hidden prompt, unless DATABASE_URL is set.
"""
import os
import sys
from getpass import getpass

import psycopg

from app import db
from app.backup import BackupError, restore


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    url = os.environ.get("DATABASE_URL") or getpass("Connection string of the new database (hidden): ")
    try:
        with open(sys.argv[1], "rb") as file, db.connect(url.strip()) as conn:
            db.migrate(conn)
            rows = restore(conn, file)
    except (BackupError, OSError) as problem:
        sys.exit(str(problem))
    except psycopg.Error as problem:  # the message can quote the password or listening data
        sys.exit(f"The database refused the restore ({type(problem).__name__}). Nothing was restored.")
    for table, count in rows.items():
        print(f"{table:15}{count:>10,}")
    print("Restored. Every count matches the backup.")


if __name__ == "__main__":
    main()
