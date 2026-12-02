import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

import main
import storage


class MailboxTestCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = patch.object(storage, "DB_PATH", Path(self.directory.name) / "test.sqlite3")
        self.db.start()
        self.env = patch.dict(os.environ, {"NOTLETTERS_TOKEN": ""})
        self.env.start()
        self.client = TestClient(main.app)

    def tearDown(self):
        self.client.close()
        self.env.stop()
        self.db.stop()
        self.directory.cleanup()


class MailboxTests(MailboxTestCase):
    def test_import_idempotent_and_passwords_not_listed(self):
        payload = {"accounts": "one@example.com:secret:with*symbols!\ntwo@example.com:other"}
        self.assertEqual(self.client.post("/api/mailboxes/import", json=payload).json()["total"], 2)
        first = self.client.get("/api/mailboxes").json()
        self.client.post("/api/mailboxes/import", json=payload)
        self.assertEqual(self.client.get("/api/mailboxes").json(), first)
        self.assertEqual(set(first[0]), {"id", "email"})

    def test_invalid_import_is_atomic(self):
        result = self.client.post("/api/mailboxes/import", json={"accounts": "ok@example.com:secret\nbad-line"})
        self.assertEqual(result.status_code, 422)
        self.assertNotIn("secret", result.text)
        self.assertEqual(self.client.get("/api/mailboxes").json(), [])

    def test_missing_service_token_explained(self):
        result = self.client.post("/api/mailboxes/1/letters", json={})
        self.assertEqual(result.status_code, 401)
        self.assertIn("Authorize", result.json()["detail"])

    def test_saved_credentials_filters_and_recipient(self):
        storage.import_accounts("one@example.com:secret:with*symbols!")
        mailbox = storage.list_accounts()[0]
        mock = AsyncMock(return_value={"data": {"letters": [{"subject": "Hello"}]}})
        with patch.object(main, "upstream", mock):
            result = self.client.post(f"/api/mailboxes/{mailbox['id']}/letters",
                                      headers={"Authorization": "Bearer test-token"},
                                      json={"filters": {"star": False}})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["mailbox"], mailbox)
        self.assertNotIn("secret", result.text)
        mock.assert_awaited_once_with("POST", "/v1/letters",
            {"email": "one@example.com", "password": "secret:with*symbols!", "filters": {"star": False}},
            api_token="test-token")
        self.assertEqual(self.client.post("/api/mailboxes/999/letters",
            headers={"Authorization": "Bearer test-token"}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
