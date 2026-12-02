import sqlite3
import string
from contextlib import closing
from unittest.mock import patch

import storage
import test_mailboxes


class AccountCredentialsTests(test_mailboxes.MailboxTestCase):
    def test_persistent_distinct_credentials_and_no_mail_password_exposure(self):
        storage.import_accounts("one@example.com:mail-secret\ntwo@example.com:other-secret")
        first = self.client.get("/api/mailboxes/1/account")
        second = self.client.get("/api/mailboxes/2/account")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers["cache-control"], "no-store")
        account = first.json()
        self.assertEqual(account["mailbox_id"], 1)
        self.assertEqual(account["email"], "one@example.com")
        self.assertNotEqual(account["username"], second.json()["username"])
        self.assertNotEqual(account["password"], second.json()["password"])
        self.assertNotIn("mail-secret", first.text)
        self.assertRegex(account["username"], r"^[a-z]{9}_[a-f0-9]{8}$")
        self.assertEqual(len(account["password"]), 24)
        for alphabet in (string.ascii_lowercase, string.ascii_uppercase, string.digits, "!@#$%&*+-_?"):
            self.assertTrue(any(char in alphabet for char in account["password"]))
        # Reopen SQLite connections and run startup/import again, without generating replacements.
        with patch("storage.random_credentials", side_effect=AssertionError("Must not regenerate")):
            storage.ensure_account_credentials()
            storage.import_accounts("one@example.com:changed-mail-password")
            self.assertEqual(self.client.get("/api/mailboxes/1/account").json(), account)
        listing = self.client.get("/api/mailboxes").text
        self.assertNotIn(account["password"], listing)
        self.assertEqual(storage.get_account(1)["password"], "changed-mail-password")

    def test_backfill_existing_database_preserves_mail_credentials(self):
        with closing(sqlite3.connect(storage.DB_PATH)) as db:
            with db:
                db.execute("CREATE TABLE mailboxes (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, password TEXT NOT NULL)")
                db.execute("INSERT INTO mailboxes VALUES (7, 'existing@example.com', 'original-mail-secret')")
        self.assertEqual(storage.ensure_account_credentials(), 1)
        self.assertEqual(storage.ensure_account_credentials(), 0)
        self.assertEqual(storage.get_account(7)["password"], "original-mail-secret")
        self.assertEqual(self.client.get("/api/mailboxes/7/account").json()["mailbox_id"], 7)

    def test_unknown_id(self):
        self.assertEqual(self.client.get("/api/mailboxes/999/account").status_code, 404)

    def test_username_collision_is_retried(self):
        with patch("storage.random_credentials", return_value=("same_name", "generated-one")):
            storage.import_accounts("one@example.com:mail-one")
        with patch("storage.random_credentials", side_effect=[
            ("same_name", "generated-two"), ("unique_name", "generated-two")
        ]):
            storage.import_accounts("two@example.com:mail-two")
        self.assertEqual(storage.get_account_credentials(1)["username"], "same_name")
        self.assertEqual(storage.get_account_credentials(2)["username"], "unique_name")
