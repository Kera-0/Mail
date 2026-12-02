from unittest.mock import patch
from datetime import date
import time

import registration_store as jobs
import storage
import test_mailboxes
from ea_registration_worker import fresh_ea_code


class RegistrationTests(test_mailboxes.MailboxTestCase):
    def test_random_profile_is_saved_and_does_not_change_credentials(self):
        storage.import_accounts("owner@example.com:mail-secret")
        before = storage.get_account_credentials(1, "ea")
        profile = jobs.profile(1)
        self.assertEqual(date.fromisoformat(profile["birth_date"]).year, 2000)
        self.assertIn(profile["country"], jobs.COUNTRIES)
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
