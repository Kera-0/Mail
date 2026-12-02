"""Persistent registration profiles and single-browser job state."""

from datetime import date, timedelta
import secrets
import json
import time
import uuid

import storage

TERMINAL = ("completed", "failed", "cancelled")
COUNTRIES = ("NL", "DE", "FR", "GB", "US", "CA", "AU")


class RegistrationConflict(Exception):
    pass


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ea_registration_profiles (
        mailbox_id INTEGER PRIMARY KEY REFERENCES mailboxes(id),
        birth_date TEXT NOT NULL, country TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS ea_registration_jobs (
        job_id TEXT PRIMARY KEY, mailbox_id INTEGER NOT NULL REFERENCES mailboxes(id),
        state TEXT NOT NULL, detail TEXT NOT NULL,
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
        terms_accepted_at INTEGER, last_letter_id TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS ea_registration_diagnostics (
        job_id TEXT PRIMARY KEY REFERENCES ea_registration_jobs(job_id),
        snapshot TEXT NOT NULL, updated_at INTEGER NOT NULL)""")


def save_diagnostics(job_id: str, snapshot: dict):
    with storage.connection() as db:
        schema(db)
        db.execute("""INSERT INTO ea_registration_diagnostics VALUES (?,?,?)
            ON CONFLICT(job_id) DO UPDATE SET snapshot=excluded.snapshot,updated_at=excluded.updated_at""",
            (job_id, json.dumps(snapshot, ensure_ascii=False), int(time.time())))


def get_diagnostics(job_id: str) -> dict | None:
    with storage.connection() as db:
        schema(db)
        row = db.execute("SELECT snapshot FROM ea_registration_diagnostics WHERE job_id=?", (job_id,)).fetchone()
        return json.loads(row["snapshot"]) if row else None


def profile(mailbox_id: int) -> dict | None:
    with storage.connection() as db:
        schema(db)
        if not db.execute("SELECT 1 FROM mailboxes WHERE id=?", (mailbox_id,)).fetchone():
            return None
        row = db.execute("SELECT birth_date, country FROM ea_registration_profiles WHERE mailbox_id=?", (mailbox_id,)).fetchone()
        if row:
            return dict(row)
        birthday = date(2000, 1, 1) + timedelta(days=secrets.randbelow(366))
        db.execute("""INSERT INTO ea_registration_profiles VALUES (?, ?, ?)
            ON CONFLICT(mailbox_id) DO NOTHING""",
            (mailbox_id, birthday.isoformat(), secrets.choice(COUNTRIES)))
        return dict(db.execute("SELECT birth_date, country FROM ea_registration_profiles WHERE mailbox_id=?", (mailbox_id,)).fetchone())


def create_job(mailbox_id: int) -> dict:
    now = int(time.time())
    with storage.connection() as db:
        schema(db)
        db.execute("BEGIN IMMEDIATE")
        # A stopped worker must not leave the UI permanently busy.
        db.execute("""UPDATE ea_registration_jobs SET state='failed', detail=?, updated_at=?
            WHERE state NOT IN ('completed','failed','cancelled') AND updated_at < ?""",
            ("Предыдущая задача прервана: нет сигнала от браузера.", now, now - 120))
        if db.execute("SELECT 1 FROM ea_registration_jobs WHERE mailbox_id=? AND state='completed'", (mailbox_id,)).fetchone():
            raise RegistrationConflict("Для этой почты уже завершена регистрация EA.")
        active = db.execute("SELECT 1 FROM ea_registration_jobs WHERE state NOT IN ('completed','failed','cancelled')").fetchone()
        if active:
            raise RegistrationConflict("Уже открыта регистрация. Завершите её или отмените перед следующим запуском.")
        job_id = uuid.uuid4().hex
        db.execute("INSERT INTO ea_registration_jobs(job_id,mailbox_id,state,detail,created_at,updated_at) VALUES (?,?,?,?,?,?)",
            (job_id, mailbox_id, "starting", "Открывается браузер EA.", now, now))
        return dict(db.execute("SELECT * FROM ea_registration_jobs WHERE job_id=?", (job_id,)).fetchone())


def get_job(job_id: str) -> dict | None:
    with storage.connection() as db:
        schema(db)
        row = db.execute("SELECT * FROM ea_registration_jobs WHERE job_id=?", (job_id,)).fetchone()
        return dict(row) if row else None


def latest_job(mailbox_id: int) -> dict | None:
    with storage.connection() as db:
        schema(db)
        row = db.execute("""SELECT * FROM ea_registration_jobs
            WHERE mailbox_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1""", (mailbox_id,)).fetchone()
        return dict(row) if row else None


def update_job(job_id: str, state: str, detail: str, *, terms_accepted_at=None, last_letter_id=None):
    with storage.connection() as db:
        schema(db)
        db.execute("""UPDATE ea_registration_jobs SET state=?,detail=?,updated_at=?,
            terms_accepted_at=COALESCE(?,terms_accepted_at),last_letter_id=COALESCE(?,last_letter_id)
            WHERE job_id=? AND state NOT IN ('completed','failed','cancelled')""",
            (state, detail, int(time.time()), terms_accepted_at, last_letter_id, job_id))


def cancel_job(job_id: str) -> dict | None:
    update_job(job_id, "cancelled", "Регистрация отменена пользователем.")
    return get_job(job_id)
