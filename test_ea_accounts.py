from contextlib import closing
import sqlite3
import string
from unittest.mock import patch

import storage
import test_mailboxes


class EAAccountTests(test_mailboxes.MailboxTestCase):
    def test_ea_constraints_and_independent_steam_credentials(self):
        storage.import_accounts("owner@example.com:mail-secret\nother@example.com:mail-other")
        steam = self.client.get("/api/mailboxes/1/account").json()
        response = self.client.get("/api/mailboxes/1/ea-account")
        ea = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(ea["mailbox_id"], 1)
        self.assertEqual(ea["email"], "owner@example.com")
        self.assertRegex(ea["username"], r"^[a-zA-Z0-9]{4,16}$")
        self.assertEqual(len(ea["username"]), 14)
        self.assertEqual(len(ea["password"]), 24)
        self.assertTrue(ea["password"].isascii() and ea["password"].isalnum())
        for alphabet in (string.ascii_lowercase, string.ascii_uppercase, string.digits):
            self.assertTrue(any(c in alphabet for c in ea["password"]))
        self.assertNotEqual(ea["username"], steam["username"])
        self.assertNotEqual(ea["password"], steam["password"])
        self.assertNotIn("mail-secret", response.text)
        self.assertNotEqual(ea["username"], self.client.get("/api/mailboxes/2/ea-account").json()["username"])

    def test_no_regeneration_on_restart_or_reimport(self):
        storage.import_accounts("owner@example.com:mail-secret")
        steam = self.client.get("/api/mailboxes/1/account").json()
        ea = self.client.get("/api/mailboxes/1/ea-account").json()
        with patch("storage.random_credentials", side_effect=AssertionError("Steam changed")), \
             patch("storage.random_ea_credentials", side_effect=AssertionError("EA changed")):
            storage.ensure_account_credentials()
            storage.ensure_account_credentials("ea")
            storage.import_accounts("owner@example.com:new-mail-secret")
            self.assertEqual(self.client.get("/api/mailboxes/1/account").json(), steam)
            self.assertEqual(self.client.get("/api/mailboxes/1/ea-account").json(), ea)

    def test_legacy_steam_data_preserved_during_ea_migration(self):
        with closing(sqlite3.connect(storage.DB_PATH)) as db:
            with db:
                db.execute("CREATE TABLE mailboxes (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, password TEXT NOT NULL)")
                db.execute("CREATE TABLE account_credentials (mailbox_id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, password TEXT NOT NULL)")
                db.execute("INSERT INTO mailboxes VALUES (1, 'owner@example.com', 'mail-secret')")
                db.execute("INSERT INTO account_credentials VALUES (1, 'existing_steam_name', 'existing-steam-password')")
        self.assertEqual(storage.ensure_account_credentials("ea"), 1)
        self.assertEqual(storage.ensure_account_credentials("ea"), 0)
        steam = self.client.get("/api/mailboxes/1/account").json()
        self.assertEqual(steam["username"], "existing_steam_name")
        self.assertEqual(steam["password"], "existing-steam-password")
        self.assertEqual(len(self.client.get("/api/mailboxes/1/ea-account").json()["username"]), 14)

    def test_missing_mailbox(self):
        self.assertEqual(self.client.get("/api/mailboxes/999/ea-account").status_code, 404)
