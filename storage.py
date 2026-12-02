"""Local mailbox store. Credentials never appear in mailbox list responses."""

import os
import secrets
import sqlite3
import string
from contextlib import contextmanager, closing
from pathlib import Path

DB_PATH = Path(os.getenv("MAIL_DB_PATH", str(Path(__file__).parent / "data" / "mailboxes.sqlite3")))
TABLES = {"steam": "account_credentials", "ea": "ea_account_credentials"}


@contextmanager
def connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS mailboxes (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE, password TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS account_credentials (
                mailbox_id INTEGER PRIMARY KEY REFERENCES mailboxes(id),
                username TEXT NOT NULL UNIQUE,
                password TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS ea_account_credentials (
                mailbox_id INTEGER PRIMARY KEY REFERENCES mailboxes(id),
                username TEXT NOT NULL UNIQUE,
                password TEXT NOT NULL
            )""")
            yield db


def random_credentials() -> tuple[str, str]:
    syllables = ("nyx", "vex", "qor", "zyr", "xel", "kae", "vor", "ith",
                 "ryn", "aex", "uln", "ozh", "pha", "isk", "dra", "qun")
    username = "".join(secrets.choice(syllables) for _ in range(3)) + "_" + secrets.token_hex(4)
    groups = (string.ascii_lowercase, string.ascii_uppercase, string.digits, "!@#$%&*+-_?")
    password = [secrets.choice(group) for group in groups]
    password.extend(secrets.choice("".join(groups)) for _ in range(20))
    secrets.SystemRandom().shuffle(password)
    return username, "".join(password)


def random_ea_credentials() -> tuple[str, str]:
    syllables = ("nyx", "vex", "qor", "zyr", "xel", "kae", "vor", "ith",
                 "ryn", "aex", "uln", "ozh", "pha", "isk", "dra", "qun")
    # 6 letters + 8 hex characters = 14 ASCII alphanumeric characters (EA: 4–16).
    username = "".join(secrets.choice(syllables) for _ in range(2)) + secrets.token_hex(4)
    groups = (string.ascii_lowercase, string.ascii_uppercase, string.digits)
    password = [secrets.choice(group) for group in groups]
    password.extend(secrets.choice("".join(groups)) for _ in range(21))
    secrets.SystemRandom().shuffle(password)
    return username, "".join(password)


def _ensure_credentials(db, mailbox_id: int, platform: str = "steam") -> None:
    table = TABLES[platform]  # Only fixed, internal table names are interpolated.
    if db.execute(f"SELECT 1 FROM {table} WHERE mailbox_id=?", (mailbox_id,)).fetchone():
        return
    for _ in range(16):
        username, password = random_ea_credentials() if platform == "ea" else random_credentials()
        try:
            db.execute(
                f"INSERT INTO {table}(mailbox_id, username, password) VALUES (?, ?, ?) ON CONFLICT(mailbox_id) DO NOTHING",
                (mailbox_id, username, password),
            )
            return
        except sqlite3.IntegrityError as exc:
            if f"{table}.username" not in str(exc):
                raise
    raise RuntimeError("Could not generate a unique account name")


def _backfill_credentials(db, platform: str = "steam") -> int:
    table = TABLES[platform]
    missing = db.execute(f"""SELECT m.id FROM mailboxes m LEFT JOIN {table} c
        ON c.mailbox_id=m.id WHERE c.mailbox_id IS NULL""").fetchall()
    for mailbox in missing:
        _ensure_credentials(db, mailbox["id"], platform)
    return len(missing)


def ensure_account_credentials(platform: str = "steam") -> int:
    with connection() as db:
        return _backfill_credentials(db, platform)


def get_account_credentials(mailbox_id: int, platform: str = "steam") -> dict | None:
    table = TABLES[platform]
    with connection() as db:
        if not db.execute("SELECT 1 FROM mailboxes WHERE id=?", (mailbox_id,)).fetchone():
            return None
        _ensure_credentials(db, mailbox_id, platform)
        row = db.execute(f"""SELECT m.id AS mailbox_id, m.email, c.username, c.password
            FROM mailboxes m JOIN {table} c ON c.mailbox_id=m.id
            WHERE m.id=?""", (mailbox_id,)).fetchone()
        return dict(row)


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
        _backfill_credentials(db)
        _backfill_credentials(db, "ea")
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
