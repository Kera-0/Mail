"""Exercise the browser worker against local fixtures, never EA's live signup."""

from pathlib import Path
import json
import time
import unittest
from types import SimpleNamespace
from urllib.parse import urlsplit, parse_qs
from unittest.mock import MagicMock, patch

from playwright.sync_api import sync_playwright

import ea_registration_worker as worker
import registration_store as jobs
import storage
import browser_sessions
import test_mailboxes


@unittest.skipUnless(Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe").exists(),
                     "Local browser fixture test requires Microsoft Edge")
class BrowserRegistrationTests(test_mailboxes.MailboxTestCase):
    def test_registration_fills_saved_data_terms_and_fresh_code(self):
        self.exercise_flow()

    def test_six_code_boxes_and_automatic_navigation(self):
        self.exercise_flow(split_code=True)

    def test_service_limit_stops_before_submitting_more_forms(self):
        self.exercise_flow(service_limit=True)

    def test_country_mismatch_stops_before_ea_form(self):
        self.exercise_flow(country_mismatch=True)

    def test_missing_geolocation_stops_before_ea_form(self):
        self.exercise_flow(location_failure=True)

    def exercise_flow(self, split_code=False, service_limit=False, country_mismatch=False, location_failure=False):
        storage.import_accounts("owner@example.com:mail-secret")
        job = jobs.create_job(1)
        submitted = {}

        def form(action, fields, button):
            return f'<form method="post" action="{action}">{fields}<button id="{button}" type="submit">Next</button></form>'

        def select(name, values):
            return '<select name="' + name + '">' + ''.join(
                f'<option value="{x}">{x}</option>' for x in values) + '</select>'

        def route(request):
            if urlsplit(request.request.url).hostname == "ipinfo.io":
                request.fulfill(status=503 if location_failure else 200, content_type="application/json",
                    body=json.dumps({"ip": "198.51.100.8", "country": "BG"}))
                return
            path = urlsplit(request.request.url).path
            submitted[path] = parse_qs(request.request.post_data or "")
            if path == "/cp-ui/aboutme/index":
                html = '<input id="email"><a href="https://signin.ea.com/country">Create account</a>'
            elif path == "/country":
                html = form("/email", select("country", jobs.COUNTRIES) +
                    select("dobYear", ["2000"]) + select("dobMonth", range(1,13)) +
                    select("dobDay", range(1,32)), "changed-country-id")
            elif path == "/email":
                html = form("/credentials", '<input id="email" name="email" onkeyup="document.querySelector(\'button\').disabled=false">', "changed-email-id")
                html = html.replace('type="submit"', 'type="submit" disabled')
            elif path == "/credentials":
                html = form("/verify", '<input id="originId" name="username"><input id="password" name="password" type="password">'
                    '<div style="position:relative"><input id="readAccept" name="terms" type="checkbox" required style="position:absolute;opacity:0;width:16px;height:16px">'
                    '<label for="readAccept" style="position:relative;display:block;padding:5px">I accept the User Agreement</label></div>'
                    '<input id="contactMe" name="marketing" type="checkbox" checked>', "changed-create-id")
                if service_limit:
                    html += '<p>Your request cannot be completed. Service limitations apply.</p>'
            elif path == "/verify":
                if split_code:
                    fields = ''.join(f'<input id="emailVerifyCode-{i}" name="digit{i}" maxlength="1">' for i in range(1,7))
                    html = form("https://myaccount.ea.com/success", fields, "changed-verify-id")
                    html += """<script>document.querySelectorAll('input').forEach(x=>x.onkeyup=()=>{
                        if(Array.from(document.querySelectorAll('input')).every(x=>x.value.length===1)) document.querySelector('form').submit();
                    });</script>"""
                else:
                    html = form("https://myaccount.ea.com/success", '<input id="emailVerifyCode" name="code" onkeyup="document.querySelector(\'button\').disabled=false">', "changed-verify-id")
                    html = html.replace('type="submit"', 'type="submit" disabled')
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
            launch_options = {}
            def launch(**kwargs):
                launch_options.update(kwargs)
                return browser
            manager.__enter__.return_value = SimpleNamespace(
                chromium=SimpleNamespace(launch=launch))
            fresh = {"id": "fresh", "sender": "EA@e.ea.com", "date": int(time.time()),
                     "letter": {"text": "Je verificatiecode: 001234"}}
            proxy_username = "proxy-user-country-de" if country_mismatch else "proxy-user-country-bg"
            with patch.object(worker, "sync_playwright", return_value=manager), \
                 patch.object(browser, "new_context", return_value=context), \
                 patch.object(worker, "fetch_letters", side_effect=[[], [fresh]]), \
                 patch.dict("os.environ", {"EA_PROXY_SERVER": "http://proxy.example:8080",
                                          "EA_PROXY_USERNAME": proxy_username, "EA_PROXY_PASSWORD": "proxy-secret"}):
                worker.run(job["job_id"], 60)
            self.assertEqual(launch_options["proxy"],
                {"server": "http://proxy.example:8080", "username": proxy_username, "password": "proxy-secret"})
            if country_mismatch or location_failure:
                self.assertEqual(jobs.get_job(job["job_id"])["state"], "failed")
                self.assertTrue(browser_sessions.metadata(1)["saved"])
                self.assertNotIn("/cp-ui/aboutme/index", submitted)
                self.assertNotIn("/email", submitted)
                return
            self.assertEqual(jobs.get_job(job["job_id"])["observed_exit_country"], "BG")
            if service_limit:
                self.assertEqual(jobs.get_job(job["job_id"])["state"], "failed")
                self.assertIn("Service limitations", jobs.get_job(job["job_id"])["detail"])
                self.assertNotIn("/verify", submitted)
                return
            self.assertEqual(jobs.get_job(job["job_id"])["state"], "completed")
            self.assertTrue(browser_sessions.metadata(1)["saved"])
            self.assertEqual(submitted["/credentials"]["email"], ["owner@example.com"])
            account = storage.get_account_credentials(1, "ea")
            self.assertEqual(submitted["/verify"]["username"], [account["username"]])
            self.assertEqual(submitted["/verify"]["password"], [account["password"]])
            self.assertIn("terms", submitted["/verify"])
            self.assertNotIn("marketing", submitted["/verify"])
            if split_code:
                self.assertEqual(''.join(submitted["/success"][f"digit{i}"][0] for i in range(1,7)), "001234")
            else:
                self.assertEqual(submitted["/success"]["code"], ["001234"])
            self.assertEqual(submitted["/email"]["dobYear"], ["2000"])
            self.assertEqual(submitted["/email"]["country"], ["BG"])
            self.assertEqual(jobs.profile(1)["country"], "BG")
            snapshot = jobs.get_diagnostics(job["job_id"])
            serialized = json.dumps(snapshot)
            self.assertNotIn(account["password"], serialized)
            self.assertNotIn("001234", serialized)
            self.assertNotIn("mail-secret", serialized)
