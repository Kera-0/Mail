import json
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from playwright.sync_api import sync_playwright

import browser_sessions as sessions
import storage
import test_mailboxes


STATE = {
    "cookies": [{"name": "own-session", "value": "test-private-cookie", "domain": "session.example.test",
                 "path": "/", "expires": -1, "httpOnly": True, "secure": True, "sameSite": "Lax"}],
    "origins": [{"origin": "https://session.example.test",
                 "localStorage": [{"name": "own-token", "value": "test-private-local"}]}],
}


class SessionTests(test_mailboxes.MailboxTestCase):
    def test_state_is_saved_and_loaded_only_for_same_mailbox(self):
        context = MagicMock()
        context.storage_state.return_value = STATE
        self.assertTrue(sessions.save_state(context, 1))
        context.storage_state.assert_called_once_with(indexed_db=True)
        browser = MagicMock()
        sessions.create_context(browser, 1)
        self.assertEqual(browser.new_context.call_args.kwargs["storage_state"], STATE)
        sessions.create_context(browser, 2)
        self.assertNotIn("storage_state", browser.new_context.call_args.kwargs)

    def test_status_returns_only_counts(self):
        storage.import_accounts("owner@example.com:mail-secret")
        self.assertFalse(self.client.get("/api/mailboxes/1/ea-session").json()["saved"])
        context = MagicMock()
        context.storage_state.return_value = STATE
        sessions.save_state(context, 1)
        response = self.client.get("/api/mailboxes/1/ea-session")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json()["cookies_count"], 1)
        self.assertEqual(response.json()["origins_count"], 1)
        self.assertNotIn("test-private-cookie", response.text)
        self.assertNotIn("test-private-local", response.text)
        self.assertEqual(self.client.get("/api/mailboxes/999/ea-session").status_code, 404)

    def test_corrupted_state_not_silently_removed(self):
        storage.import_accounts("owner@example.com:mail-secret")
        path = sessions.state_path(1)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("invalid-state", encoding="utf-8")
        with self.assertRaises(sessions.SessionStateError):
            sessions.create_context(MagicMock(), 1)
        self.assertEqual(self.client.get("/api/mailboxes/1/ea-session").status_code, 409)
        self.assertEqual(path.read_text(encoding="utf-8"), "invalid-state")

    def test_failed_atomic_write_keeps_previous_state(self):
        context = MagicMock()
        context.storage_state.return_value = STATE
        sessions.save_state(context, 1)
        original = sessions.state_path(1).read_bytes()
        context.storage_state.return_value = {"cookies": [], "origins": []}
        with patch("browser_sessions.os.replace", side_effect=OSError):
            with self.assertRaises(sessions.SessionStateError):
                sessions.save_state(context, 1)
        self.assertEqual(sessions.state_path(1).read_bytes(), original)
        self.assertEqual(list(sessions.state_path(1).parent.glob("*.tmp")), [])


@unittest.skipUnless(Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe").exists(),
                     "Local browser test requires Microsoft Edge")
class BrowserStateTests(test_mailboxes.MailboxTestCase):
    def test_cookie_local_storage_and_indexed_db_survive_new_context(self):
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            try:
                context = sessions.create_context(browser, 1)
                context.route("https://session.example.test/**",
                              lambda route: route.fulfill(content_type="text/html", body="<p>Own test page</p>"))
                context.add_cookies(STATE["cookies"])
                page = context.new_page()
                page.goto("https://session.example.test/")
                page.evaluate("localStorage.setItem('own-token', 'test-private-local')")
                page.evaluate("""() => new Promise((resolve,reject)=>{
                    const r=indexedDB.open('own-test-db',1);
                    r.onupgradeneeded=()=>r.result.createObjectStore('tokens');
                    r.onerror=()=>reject(r.error);
                    r.onsuccess=()=>{
                        const db=r.result, tx=db.transaction('tokens','readwrite');
                        tx.objectStore('tokens').put('own-idb-value','key');
                        tx.oncomplete=()=>{db.close();resolve(true)};
                        tx.onerror=()=>reject(tx.error);
                    };
                })""")
                sessions.save_state(context, 1)
                context.close()
                restored = sessions.create_context(browser, 1)
                restored.route("https://session.example.test/**",
                               lambda route: route.fulfill(content_type="text/html", body="<p>Own test page</p>"))
                page = restored.new_page()
                page.goto("https://session.example.test/")
                self.assertEqual(restored.cookies()[0]["value"], "test-private-cookie")
                self.assertEqual(page.evaluate("localStorage.getItem('own-token')"), "test-private-local")
                value = page.evaluate("""() => new Promise((resolve,reject)=>{
                    const r=indexedDB.open('own-test-db');
                    r.onerror=()=>reject(r.error);
                    r.onsuccess=()=>{
                        const db=r.result, request=db.transaction('tokens').objectStore('tokens').get('key');
                        request.onsuccess=()=>{db.close();resolve(request.result)};
                        request.onerror=()=>reject(request.error);
                    };
                })""")
                self.assertEqual(value, "own-idb-value")
                restored.close()
                unrelated = sessions.create_context(browser, 2)
                self.assertEqual(unrelated.cookies(), [])
                unrelated.close()
            finally:
                browser.close()
