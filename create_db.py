"""Create (or upgrade) the database at the path in $DATABASE.

With --check, only try the upgrade on a copy in memory and change nothing.

The app also does this automatically on startup, so running this script is optional.
"""
import os
import sqlite3
import sys
from dotenv import load_dotenv
from db import check_migration, init_db


def create_tables(db):
    init_db(db)


if __name__ == "__main__":
    load_dotenv()
    path = os.getenv("DATABASE")
    if not path:
        raise SystemExit("Set DATABASE in your .env first")
    if "--check" in sys.argv:
        result = check_migration(path) if os.path.exists(path) else None
        print(f"Upgrade to cents is safe: {result}" if result else "No upgrade needed")
        raise SystemExit
    con = sqlite3.connect(path)
    create_tables(con)
    con.close()
    print(f"Database ready at {path}")
