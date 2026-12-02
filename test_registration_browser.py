"""Exercise the browser worker against local fixtures, never EA's live signup."""

from pathlib import Path
import time
import unittest
from types import SimpleNamespace
from urllib.parse import urlsplit, parse_qs
from unittest.mock import MagicMock, patch

from playwright.sync_api import sync_playwright

import ea_registration_worker as worker
import registration_store as jobs
import storage
import test_mailboxes


@unittest.skipUnless(Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe").exists(),
                     "Local browser fixture test requires Microsoft Edge")
class BrowserRegistrationTests(test_mailboxes.MailboxTestCase):
    def test_registration_fills_saved_data_terms_and_fresh_code(self):
        storage.import_accounts("owner@example.com:mail-secret")
        job = jobs.create_job(1)
        submitted = {}

        def form(action, fields, button):
            return f'<form method="post" action="{action}">{fields}<button id="{button}" type="submit">Next</button></form>'

        def select(name, values):
            return '<select name="' + name + '">' + ''.join(
                f'<option value="{x}">{x}</option>' for x in values) + '</select>'

        def route(request):
            path = urlsplit(request.request.url).path
            submitted[path] = parse_qs(request.request.post_data or "")
            if path == "/cp-ui/aboutme/index":
                html = '<input id="email"><a href="https://signin.ea.com/country">Create account</a>'
            elif path == "/country":
                html = form("/email", select("country", jobs.COUNTRIES) +
                    select("dobYear", ["2000"]) + select("dobMonth", range(1,13)) +
                    select("dobDay", range(1,32)), "countryDobNextBtn")
            elif path == "/email":
                html = form("/credentials", '<input id="email" name="email">', "basicInfoNextBtn")
            elif path == "/credentials":
                html = form("/verify", '<input id="originId" name="username"><input id="password" name="password" type="password">'
                    '<input id="readAccept" name="terms" type="checkbox" required>'
                    '<input id="contactMe" name="marketing" type="checkbox" checked>', "createAccountBtn")
            elif path == "/verify":
                html = form("https://myaccount.ea.com/success", '<input id="emailVerifyCode" name="code">', "emailVerifyBtn")
            elif path == "/success":
                html = "<h1>Account Information</h1><p>owner@example.com</p>"
            else:
                request.abort()
                return
            request.fulfill(status=200, content_type="text/html", body=html)

        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            context = browser.new_context()
            context.route("**/*", route)
            manager = MagicMock()
            manager.__enter__.return_value = SimpleNamespace(
                chromium=SimpleNamespace(launch=lambda **kwargs: browser))
            fresh = {"id": "fresh", "sender": "EA@e.ea.com", "date": int(time.time()),
                     "letter": {"text": "Je verificatiecode: 001234"}}
            with patch.object(worker, "sync_playwright", return_value=manager), \
                 patch.object(browser, "new_context", return_value=context), \
                 patch.object(worker, "fetch_letters", side_effect=[[], [fresh]]):
                worker.run(job["job_id"], 60)
            self.assertEqual(jobs.get_job(job["job_id"])["state"], "completed")
            self.assertEqual(submitted["/credentials"]["email"], ["owner@example.com"])
            account = storage.get_account_credentials(1, "ea")
            self.assertEqual(submitted["/verify"]["username"], [account["username"]])
            self.assertEqual(submitted["/verify"]["password"], [account["password"]])
            self.assertIn("terms", submitted["/verify"])
            self.assertNotIn("marketing", submitted["/verify"])
            self.assertEqual(submitted["/success"]["code"], ["001234"])
            self.assertEqual(submitted["/email"]["dobYear"], ["2000"])
