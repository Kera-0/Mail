"""Local mailbox store. Credentials never appear in mailbox list responses."""

import os
import sqlite3
from contextlib import contextmanager, closing
from pathlib import Path

DB_PATH = Path(os.getenv("MAIL_DB_PATH", str(Path(__file__).parent / "data" / "mailboxes.sqlite3")))


@contextmanager
def connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS mailboxes (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE, password TEXT NOT NULL)")
            yield db


def import_accounts(text: str) -> dict:
    accounts = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        email, separator, password = line.strip().partition(":")
        email = email.strip()
        if not separator or "@" not in email or any(c.isspace() for c in email) or not password:
            raise ValueError(f"Строка {number}: ожидается email:password")
        accounts.append((email, password))
    if not accounts:
        raise ValueError("Список почт пуст")
    with connection() as db:
        db.executemany("INSERT INTO mailboxes(email, password) VALUES (?, ?) ON CONFLICT(email) DO UPDATE SET password=excluded.password", accounts)
        total = db.execute("SELECT count(*) FROM mailboxes").fetchone()[0]
    return {"processed": len(accounts), "total": total}


def list_accounts() -> list[dict]:
    with connection() as db:
        return [dict(row) for row in db.execute("SELECT id, email FROM mailboxes ORDER BY id")]


def get_account(mailbox_id: int) -> dict | None:
    with connection() as db:
        row = db.execute("SELECT id, email, password FROM mailboxes WHERE id=?", (mailbox_id,)).fetchone()
        return dict(row) if row else None


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Import a local email:password file into SQLite")
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    result = import_accounts(args.file.read_text(encoding="utf-8-sig"))
    print(f"Processed: {result['processed']}; total mailboxes: {result['total']}")
