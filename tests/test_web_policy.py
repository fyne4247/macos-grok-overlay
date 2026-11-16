import os
import tempfile
import unittest

from macos_grok_overlay.web_policy import (
    always_on_top_enabled,
    is_grok_origin,
    is_internal_navigation,
    macos_major_version,
    safari_user_agent,
    unique_download_path,
)


class WebPolicyTests(unittest.TestCase):
    def test_safari_user_agent_tracks_the_running_release(self):
        agent = safari_user_agent("27.2.1")
        self.assertIn("Version/27.2 Safari/605.1.15", agent)
        self.assertIn("Mac OS X 10_15_7", agent)
        self.assertNotIn("Version/17.0", agent)

    def test_safari_user_agent_fills_a_minor_version(self):
        self.assertIn("Version/26.0 ", safari_user_agent("26"))

    def test_always_on_top_stays_on_until_the_user_turns_it_off(self):
        self.assertTrue(always_on_top_enabled(None))
        self.assertTrue(always_on_top_enabled(True))
        self.assertFalse(always_on_top_enabled(False))

    def test_major_version(self):
        self.assertEqual(27, macos_major_version("27.2.1"))
        self.assertEqual(0, macos_major_version(""))
        self.assertEqual(0, macos_major_version("Tahoe"))

    def test_grok_and_login_hosts_stay_in_the_overlay(self):
        self.assertTrue(is_internal_navigation("grok.com", "/"))
        self.assertTrue(is_internal_navigation("assets.grok.com", "/app"))
        self.assertTrue(is_internal_navigation("accounts.x.ai", "/"))
        self.assertTrue(is_internal_navigation("accounts.google.com", "/o/oauth2"))
        self.assertTrue(is_internal_navigation("appleid.apple.com", "/auth"))
        self.assertTrue(is_internal_navigation("idmsa.apple.com", "/appleauth"))
        self.assertTrue(is_internal_navigation("x.com", "/i/oauth2/authorize"))
        self.assertTrue(is_internal_navigation("api.twitter.com", "/oauth/authenticate"))

    def test_ordinary_links_leave_the_overlay(self):
        self.assertFalse(is_internal_navigation("example.com", "/"))
        self.assertFalse(is_internal_navigation("notgrok.com", "/"))
        self.assertFalse(is_internal_navigation("x.com", "/some_user/status/1"))
        self.assertFalse(is_internal_navigation("grok.com.evil.com", "/"))
        self.assertFalse(is_grok_origin("notgrok.com"))
        self.assertTrue(is_grok_origin("voice.grok.com"))

    def test_download_names_are_basename_only_and_do_not_clobber(self):
        with tempfile.TemporaryDirectory() as directory:
            first = unique_download_path(directory, "../../notes.txt")
            self.assertEqual(os.path.join(directory, "notes.txt"), first)
            with open(first, "w", encoding="utf-8") as handle:
                handle.write("kept")
            second = unique_download_path(directory, "notes.txt")
            self.assertEqual(os.path.join(directory, "notes 2.txt"), second)
            with open(second, "w", encoding="utf-8") as handle:
                handle.write("new")
            third = unique_download_path(directory, "notes.txt")
            self.assertEqual(os.path.join(directory, "notes 3.txt"), third)


if __name__ == "__main__":
    unittest.main()
