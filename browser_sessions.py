"""Mailbox-specific browser state created only by this application's own browser."""

import json
import os
from pathlib import Path
import uuid

from playwright.sync_api import Error as BrowserError

import storage


class SessionStateError(Exception):
    pass


def state_path(mailbox_id: int) -> Path:
    if not isinstance(mailbox_id, int) or isinstance(mailbox_id, bool) or mailbox_id < 1:
        raise ValueError("Invalid mailbox ID")
    return storage.DB_PATH.parent / "browser_sessions" / f"ea-mailbox-{mailbox_id}.json"


def load_state(mailbox_id: int) -> dict | None:
    path = state_path(mailbox_id)
    if not path.exists():
        return None
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or not isinstance(state.get("cookies"), list) or not isinstance(state.get("origins"), list):
            raise ValueError("Invalid browser state")
        return state
    except (OSError, ValueError):
        raise SessionStateError("Сохранённая сессия недоступна или повреждена. Исходный файл сохранён.") from None


def create_context(browser, mailbox_id: int):
    state = load_state(mailbox_id)
    options = {"locale": "en-US"}
    if state is not None:
        options["storage_state"] = state
    return browser.new_context(**options)


def save_state(context, mailbox_id: int) -> bool:
    try:
        state = context.storage_state(indexed_db=True)
    except BrowserError:
        # If the user already closed the browser, keep the last intact checkpoint.
        return False
    path = state_path(mailbox_id)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with temporary.open("x", encoding="utf-8") as file:
            os.chmod(temporary, 0o600)
            json.dump(state, file, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        return True
    except OSError:
        raise SessionStateError("Не удалось сохранить сессию браузера на диск.") from None
    finally:
        if temporary.exists():
            temporary.unlink()


def metadata(mailbox_id: int) -> dict:
    state = load_state(mailbox_id)
    return {
        "mailbox_id": mailbox_id,
        "saved": state is not None,
        "cookies_count": len(state["cookies"]) if state else 0,
        "origins_count": len(state["origins"]) if state else 0,
        "updated_at": int(state_path(mailbox_id).stat().st_mtime) if state else None,
    }
