"""Create the SQLite database file and all tables.

Safe to re-run: uses ``CREATE TABLE IF NOT EXISTS`` semantics via
SQLAlchemy's ``Base.metadata.create_all``. Existing data is preserved.

Usage:
    python -m scripts.init_db
"""

from __future__ import annotations

import sys

from app import models  # noqa: F401  (register models on Base.metadata)
from app.database import Base, engine


def main() -> int:
    print(f"Initialising database at: {engine.url}")
    Base.metadata.create_all(bind=engine)
    print("Done. Tables ensured.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
