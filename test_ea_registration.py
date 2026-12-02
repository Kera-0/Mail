from unittest.mock import patch
from datetime import date
import time

import registration_store as jobs
import storage
import test_mailboxes
from ea_registration_worker import fresh_ea_code
from registration_proxy import configured_proxy_country


class RegistrationTests(test_mailboxes.MailboxTestCase):
    def test_random_profile_is_saved_and_does_not_change_credentials(self):
        storage.import_accounts("owner@example.com:mail-secret")
        before = storage.get_account_credentials(1, "ea")
        profile = jobs.profile(1)
        self.assertEqual(date.fromisoformat(profile["birth_date"]).year, 2000)
        self.assertEqual(profile["country"], configured_proxy_country() or "")
        self.assertEqual(jobs.profile(1), profile)
        self.assertEqual(storage.get_account_credentials(1, "ea"), before)

    def test_job_lifecycle_and_duplicate_start(self):
        storage.import_accounts("owner@example.com:mail-secret\nother@example.com:other-secret")
        self.assertIsNone(self.client.get("/api/mailboxes/1/ea-registration").json())
        with patch("ea_registration.launch_worker") as launch:
            response = self.client.post("/api/mailboxes/1/ea-register",
                headers={"Authorization": "Bearer service-token"}, json={"timeout_seconds": 60})
            self.assertEqual(response.status_code, 202)
            job = response.json()
            self.assertEqual(self.client.get("/api/mailboxes/1/ea-registration").json()["job_id"], job["job_id"])
            launch.assert_called_once_with(job["job_id"], "service-token", 60)
            self.assertNotIn("service-token", response.text)
            self.assertNotIn("mail-secret", response.text)
            second = self.client.post("/api/mailboxes/2/ea-register",
                headers={"Authorization": "Bearer service-token"})
            self.assertEqual(second.status_code, 409)
            self.assertEqual(self.client.get("/api/ea-registrations/" + job["job_id"]).json()["state"], "starting")
            jobs.update_job(job["job_id"], "waiting_for_user", "CAPTCHA")
            self.assertEqual(self.client.delete("/api/ea-registrations/" + job["job_id"]).json()["state"], "cancelled")
            jobs.update_job(job["job_id"], "completed", "Late worker event")
            self.assertEqual(jobs.get_job(job["job_id"])["state"], "cancelled")
            next_job = jobs.create_job(1)
            self.assertEqual(self.client.get("/api/mailboxes/1/ea-registration").json()["job_id"], next_job["job_id"])

    def test_failed_spawn_and_unknown_mailbox(self):
        storage.import_accounts("owner@example.com:mail-secret")
        with patch("ea_registration.launch_worker", side_effect=OSError):
            response = self.client.post("/api/mailboxes/1/ea-register",
                headers={"Authorization": "Bearer service-token"})
            self.assertEqual(response.status_code, 503)
        self.assertEqual(self.client.post("/api/mailboxes/999/ea-register",
            headers={"Authorization": "Bearer service-token"}).status_code, 404)
        self.assertEqual(self.client.post("/api/mailboxes/1/ea-register").status_code, 401)
        self.assertEqual(self.client.get("/api/ea-registrations/unknown").status_code, 404)
        self.assertEqual(self.client.get("/api/mailboxes/999/ea-registration").status_code, 404)

    def test_completed_registration_not_started_again(self):
        storage.import_accounts("owner@example.com:mail-secret")
        job = jobs.create_job(1)
        jobs.update_job(job["job_id"], "completed", "EA confirmed")
        with self.assertRaises(jobs.RegistrationConflict):
            jobs.create_job(1)
        original = jobs.profile(1)
        other_country = "DE" if original["country"] != "DE" else "BG"
        with self.assertRaises(ValueError):
            jobs.profile(1, country=other_country)
        self.assertEqual(jobs.profile(1), original)

    def test_network_check_visible_in_status_and_country_update_preserves_identity(self):
        storage.import_accounts("owner@example.com:mail-secret")
        before = jobs.profile(1)
        credentials = storage.get_account_credentials(1, "ea")
        job = jobs.create_job(1)
        jobs.save_network(job["job_id"], "BG", {"ip": "198.51.100.8", "country": "BG"})
        updated = jobs.profile(1, country="BG")
        self.assertEqual(updated["birth_date"], before["birth_date"])
        self.assertEqual(storage.get_account_credentials(1, "ea"), credentials)
        result = self.client.get("/api/mailboxes/1/ea-registration").json()
        self.assertEqual(result["observed_exit_country"], "BG")
        self.assertEqual(result["observed_exit_ip"], "198.51.100.8")
        self.assertEqual(result["expected_proxy_country"], "BG")

    def test_fresh_code_only_after_start_and_not_from_baseline(self):
        now = int(time.time())
        old = {"id": "old", "sender": "EA@e.ea.com", "date": now-1000,
               "letter": {"text": "Your verification code: 123456"}}
        new = {"id": "new", "sender": "EA@e.ea.com", "date": now,
               "letter": {"text": "Je verificatiecode: 001234"}}
        self.assertIsNone(fresh_ea_code([old], set(), now))
        self.assertIsNone(fresh_ea_code([new], {"new"}, now))
        self.assertEqual(fresh_ea_code([old,new], {"old"}, now), ("new", "001234"))
        self.assertIsNone(fresh_ea_code([dict(new, id=None)], set(), now))
