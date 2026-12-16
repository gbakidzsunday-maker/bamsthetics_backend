"""Command line helpers.

    python -m app.cli migrate        # apply migrations/*.sql in order (safe to re-run)
    python -m app.cli jobs hourly    # sessions, tokens, email retries, paid-without-order flags
    python -m app.cli jobs daily     # delete unused uploaded images
"""
import glob
import json
import logging
import os
import sys

from app.config import get_settings
from app.db import make_pool, run_migrations

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _migrate() -> int:
    pool = make_pool(get_settings().database_url, 1)
    pool.open(wait=True)
    for path in sorted(glob.glob(os.path.join(os.path.dirname(__file__), "..", "migrations", "*.sql"))):
        print("applying", os.path.basename(path))
        run_migrations(pool, path)
    pool.close()
    return 0


def _jobs(which: str) -> int:
    from app.emails import build_mailer
    from app.jobs import run_daily, run_hourly
    from app.storage import Storage

    settings = get_settings()
    pool = make_pool(settings.database_url, 2)
    pool.open(wait=True)
    try:
        with pool.connection() as conn:
            if which == "hourly":
                result = run_hourly(conn, build_mailer(settings))
            elif which == "daily":
                result = run_daily(conn, Storage(settings.supabase_url, settings.supabase_service_role_key), settings)
            else:
                print(__doc__)
                return 1
        print(json.dumps(result, indent=2))
        return 0
    finally:
        pool.close()


def main(argv: list[str]) -> int:
    if argv[:1] == ["migrate"]:
        return _migrate()
    if len(argv) == 2 and argv[0] == "jobs":
        return _jobs(argv[1])
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
