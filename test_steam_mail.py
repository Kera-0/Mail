from unittest.mock import AsyncMock, patch

import test_mailboxes
from steam_mail import extract_steam_details, latest_steam_letter
import storage


class SteamMailTests(test_mailboxes.MailboxTestCase):
    def request_code(self, letters):
        storage.import_accounts("owner@example.com:test-password")
        mock = AsyncMock(return_value={"data": {"letters": letters}})
        with patch("main.upstream", mock):
            response = self.client.get("/api/mailboxes/1/steam-code",
                headers={"Authorization": "Bearer test-token"})
        return response, mock

    def test_latest_date_not_array_order(self):
        response, mock = self.request_code([
            {"id": "old", "sender": "noreply@steampowered.com", "date": 10,
             "letter": {"text": "Your Steam Guard code: OLD12"}},
            {"id": "new", "sender": "Steam <noreply@steampowered.com>", "date": 20,
             "letter": {"html": "<style>.STYLE{color:RED}</style><p>Код доступа:</p><div>AB7D2</div>"}},
            {"id": "fake", "sender": "steam@steampowered.com.evil.example", "date": 30,
             "letter": {"text": "Steam Guard code: FAKE2"}},
        ])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["code"], "AB7D2")
        self.assertEqual(response.json()["letter_id"], "new")
        self.assertNotIn("test-password", response.text)
        self.assertEqual(mock.await_args.args[2], {"email": "owner@example.com", "password": "test-password"})

    def test_latest_link_does_not_return_old_code(self):
        response, _ = self.request_code([
            {"id": "old", "sender": "noreply@steampowered.com", "date": 10,
             "letter": {"text": "Steam Guard code: OLD12"}},
            {"id": "new", "sender": "noreply@steampowered.com", "date": 20,
             "letter": {"html": '<a href="https://store.steampowered.com/account/newaccountverification?stoken=test&amp;creationid=123">Подтвердить</a>'}},
        ])
        self.assertEqual(response.json()["type"], "verification_link")
        self.assertIsNone(response.json()["code"])
        self.assertIn("&creationid=123", response.json()["verification_url"])

    def test_no_steam_mail(self):
        response, _ = self.request_code([
            {"sender": "noreply@other.example", "subject": "Steam", "date": 30}])
        self.assertEqual(response.status_code, 404)

    def test_missing_mailbox(self):
        response = self.client.get("/api/mailboxes/999/steam-code",
            headers={"Authorization": "Bearer test-token"})
        self.assertEqual(response.status_code, 404)

    def test_no_code_does_not_fall_back_to_old_message(self):
        response, _ = self.request_code([
            {"sender": "noreply@steampowered.com", "date": 10,
             "letter": {"text": "Steam Guard code: OLD12"}},
            {"sender": "noreply@steampowered.com", "date": 20,
             "letter": {"text": "Распродажа! Пять игр со скидкой"}},
        ])
        self.assertEqual(response.json()["type"], "not_found")
        self.assertIsNone(response.json()["code"])

    def test_code_and_url_false_positives(self):
        self.assertIsNone(extract_steam_details({"letter": {
            "html": '<style>AB123</style><a href="https://evil.example/account/newaccountverification?stoken=AB123">Link</a>',
            "text": "Steam Guard: https://example.com/AB123"
        }})["code"])
        self.assertIsNone(extract_steam_details({"letter": {
            "html": '<a href="https://store.steampowered.com.evil.example/account/newaccountverification">Link</a>'
        }})["verification_url"])
        self.assertEqual(extract_steam_details({"letter": {
            "text": "Ваш код подтверждения: QWERT"
        }})["code"], "QWERT")
        self.assertIsNone(latest_steam_letter([{"sender": "Steam <noreply@fake.example>"}]))
