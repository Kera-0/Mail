import os
import unittest
from unittest.mock import patch

from registration_proxy import browser_options


class ProxyConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {
            "EA_PROXY_SERVER": "", "EA_PROXY_USERNAME": "", "EA_PROXY_PASSWORD": ""})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_empty_configuration_preserves_direct_mode(self):
        self.assertEqual(browser_options("msedge"),
                         {"headless": False, "channel": "msedge"})

    def test_authenticated_proxy_is_passed_separately(self):
        with patch.dict(os.environ, {"EA_PROXY_SERVER": "http://proxy.example:8080",
                                    "EA_PROXY_USERNAME": "test-user", "EA_PROXY_PASSWORD": "test-secret"}):
            options = browser_options("msedge")
            self.assertEqual(options["proxy"], {"server": "http://proxy.example:8080",
                                               "username": "test-user", "password": "test-secret"})
            self.assertNotIn("test-secret", options["proxy"]["server"])

    def test_partial_configuration_never_silently_disables_proxy(self):
        with patch.dict(os.environ, {"EA_PROXY_USERNAME": "test-user"}):
            with self.assertRaises(ValueError):
                browser_options("msedge")
        with patch.dict(os.environ, {"EA_PROXY_SERVER": "http://proxy.example:8080", "EA_PROXY_USERNAME": "test-user"}):
            with self.assertRaises(ValueError):
                browser_options("msedge")

    def test_invalid_urls_do_not_leak_secrets_in_error(self):
        for server in ("http://user:secret@proxy.example:8080", "socks5://proxy.example:8080",
                       "http://proxy.example:8080/path", "http://proxy.example:bad"):
            with self.subTest(server=server), patch.dict(os.environ, {"EA_PROXY_SERVER": server}):
                with self.assertRaises(ValueError) as error:
                    browser_options("msedge")
                self.assertNotIn("secret", str(error.exception))
