from unittest.mock import AsyncMock, patch

import storage
import test_mailboxes
from ea_mail import code_from_text, extract_ea_code


class EAMailTests(test_mailboxes.MailboxTestCase):
    def request_code(self, letters):
        storage.import_accounts("owner@example.com:mail-secret")
        mock = AsyncMock(return_value={"data": {"letters": letters}})
        with patch("main.upstream", mock):
            response = self.client.get("/api/mailboxes/1/ea-code",
                headers={"Authorization": "Bearer test-token"})
        return response, mock

    def test_latest_date_and_dutch_code_with_leading_zero(self):
        response, mock = self.request_code([
            {"id": "old", "sender": "EA@e.ea.com", "date": 10,
             "letter": {"text": "Your verification code: 123456"}},
            {"id": "new", "sender": "EA <EA@e.ea.com>", "date": "20",
             "letter": {"text": "Je verificatiecode:" + " " * 2000 + "001234"}},
            {"id": "fake", "sender": "ea@e.ea.com.evil.example", "date": 30,
             "letter": {"text": "Your verification code: 999999"}},
        ])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json()["code"], "001234")
        self.assertEqual(response.json()["letter_id"], "new")
        self.assertEqual(response.json()["type"], "code")
        self.assertEqual(response.json()["mailbox"]["id"], 1)
        self.assertNotIn("mail-secret", response.text)
        self.assertEqual(mock.await_args.args[2], {"email": "owner@example.com", "password": "mail-secret"})

    def test_html_russian_and_split_digits(self):
        code = extract_ea_code({"letter": {"html": """
            <head><style>.x {color:#123456}</style></head>
            <p>Ваш код подтверждения:</p><div>
            <span>0</span> <span>1</span> <span>2</span> <span>3</span> <span>4</span> <span>5</span>
            </div><a href="https://example.com/999999">Help</a>"""}})
        self.assertEqual(code, "012345")

    def test_english_and_other_numbers(self):
        self.assertEqual(code_from_text("Account 7654321. Your security code is: 654321. Copyright 2026"), "654321")
        for text in ["Your verification code: https://example.com/123456",
                     "Your verification code: 1234567",
                     "Your verification code: 123 456 7",
                     "Your verification code expires in 10 minutes. Call 123456",
                     "Invoice number: 123456",
                     "Your verification code: x123456y"]:
            with self.subTest(text=text):
                self.assertIsNone(code_from_text(text))

    def test_latest_message_without_code_does_not_use_old_code(self):
        response, _ = self.request_code([
            {"sender": "EA@e.ea.com", "date": 10, "letter": {"text": "Your verification code: 123456"}},
            {"sender": "EA@e.ea.com", "date": 20, "letter": {"text": "Welcome to EA!"}},
        ])
        self.assertEqual(response.json()["type"], "not_found")
        self.assertIsNone(response.json()["code"])

    def test_missing_ea_message_and_mailbox(self):
        response, _ = self.request_code([
            {"sender": "noreply@steampowered.com", "subject": "EA", "date": 30}])
        self.assertEqual(response.status_code, 404)
        response = self.client.get("/api/mailboxes/999/ea-code",
            headers={"Authorization": "Bearer test-token"})
        self.assertEqual(response.status_code, 404)

    def test_missing_token(self):
        self.assertEqual(self.client.get("/api/mailboxes/1/ea-code").status_code, 401)
