"""Sign-in and session handling (plan §5-§6): one attempt per problem, never a loop, never a secret leak."""

import logging

from generac.connector import copy as words
from generac.connector import session
from generac.tests.rig import Rig

H = 3600


class SignInTests(Rig):
    def logins(self):
        return self.cloud.calls.count("authorize")

    def test_wrong_password_is_tried_once_with_one_note_until_it_changes(self):
        self.vault.values["password"] = "wrong-password-123"
        self.run_for(3 * 24 * H)
        self.assertEqual(self.logins(), 1)
        self.assertEqual(self.cloud.calls.count("password"), 1)
        notes = [n for n in self.phone.sent if n["title"] == words.T_SIGNIN]
        self.assertEqual(len(notes), 1)
        self.assertIn("email or password was refused", notes[0]["body"])
        # A restart doesn't retry or note it again.
        self.restart()
        self.run_for(H)
        self.assertEqual(self.logins(), 1)
        self.assertEqual(len([n for n in self.phone.sent if n["title"] == words.T_SIGNIN]), 1)
        # Saving the right password releases the block straight away.
        self.vault.values["password"] = self.cloud.password
        self.run_for(60)
        self.assertEqual(self.logins(), 2)
        self.assertIn("details", self.cloud.calls)
        self.assertIsNone(self.vault.get(session.AUTH_BLOCK))

    def test_mfa_is_one_attempt_and_one_note(self):
        self.cloud.mfa = True
        self.run_for(2 * 24 * H)
        self.assertEqual(self.logins(), 1)
        notes = [n for n in self.phone.sent if n["title"] == words.T_SIGNIN]
        self.assertEqual(len(notes), 1)
        self.assertIn("verification code", notes[0]["body"])
        self.assertNotIn("details", self.cloud.calls)

    def test_a_rate_limited_sign_in_waits_a_day(self):
        self.cloud.blocked = True
        self.run_for(23 * H)
        self.assertEqual(self.logins(), 1)
        notes = [n for n in self.phone.sent if n["title"] == words.T_SIGNIN]
        self.assertEqual(len(notes), 1)
        self.assertIn("tries again by itself", notes[0]["body"])
        self.cloud.blocked = False
        self.run_for(2 * H)
        self.assertEqual(self.logins(), 2)
        self.assertIn("details", self.cloud.calls)

    def test_a_server_error_backs_off_and_never_notes(self):
        self.cloud.fail["authorize"] = 503
        self.cloud.sticky.add("authorize")
        self.run_for(12 * H)
        # 15 min, 30 min, 1 h, then every 6 h: no more than 6 tries in 12 h.
        self.assertLessEqual(self.logins(), 6)
        self.assertGreaterEqual(self.logins(), 3)
        self.assertFalse([n for n in self.phone.sent if n["title"] == words.T_SIGNIN])

    def test_hourly_tokens_refresh_without_a_new_sign_in(self):
        self.run_for(8 * H)
        self.assertEqual(self.logins(), 1)
        self.assertGreaterEqual(self.cloud.calls.count("token"), 1 + 7)
        # The rotated refresh token is the one saved.
        import json
        saved = json.loads(self.vault.get(session.SESSION))
        self.assertIn(saved["refresh_token"], self.cloud.refresh_tokens)

    def test_a_restart_reuses_the_saved_session(self):
        self.run_for(H)
        self.restart()
        self.run_for(H)
        self.assertEqual(self.logins(), 1)

    def test_a_revoked_session_signs_in_again_with_a_growing_backoff(self):
        self.run_for(H)
        self.assertEqual(self.logins(), 1)
        self.cloud.revoked = True
        self.run_for(24 * H)
        # Every new token is refused too: 15 min, 30 min, 1 h, then 6-hourly - never a loop.
        self.assertLessEqual(self.logins(), 1 + 7)
        self.assertGreaterEqual(self.logins(), 2)
        self.cloud.revoked = False
        self.run_for(7 * H)
        before = self.cloud.calls.count("details")
        self.run_for(H)
        self.assertGreater(self.cloud.calls.count("details"), before)

    def test_a_vault_outage_means_no_io_and_no_lost_session(self):
        self.run_for(H)
        calls = len(self.cloud.calls)
        self.vault.fail = True
        self.run_for(2 * H)
        self.assertEqual(len(self.cloud.calls), calls)
        self.vault.fail = False
        self.run_for(H)
        self.assertEqual(self.logins(), 1)


class AccountChangeTests(Rig):
    def test_a_new_account_fences_queued_notes_and_old_tokens(self):
        self.connect()
        self.phone.up = False
        self.cloud.at(self.clock.t + 60, apparatusStatus=2, statusLabel="Running")
        self.run_for(10 * 60)
        self.assertFalse(self.phone.sent)  # the "running" note is queued, not delivered
        old_tokens = set(self.cloud.access_tokens)
        # The admin switches to another account (same fake generator).
        self.cloud.email = "other@example.invalid"
        self.vault._email = "other@example.invalid"
        self.phone.up = True
        self.run_for(10 * 60)
        self.assertEqual(self.cloud.calls.count("authorize"), 2)
        self.assertNotIn(words.T_RUNNING, [n["title"] for n in self.phone.sent])
        self.assertNotIn(words.T_STOPPED, [n["title"] for n in self.phone.sent])
        # Nothing after the switch used a token from the old sign-in.
        self.assertTrue(set(self.cloud.access_tokens) - old_tokens)

    def test_removing_the_password_drops_the_session(self):
        self.run_for(H)
        self.vault.values.pop("password")
        self.run_for(H)
        self.assertIsNone(self.vault.get(session.SESSION))
        calls = len(self.cloud.calls)
        self.run_for(H)
        self.assertEqual(len(self.cloud.calls), calls)


class RateLimitTests(Rig):
    def test_retry_after_is_honoured_and_the_cadence_widens_for_a_day(self):
        self.connect()
        self.run_for(H)
        self.cloud.retry_after = 1800
        self.cloud.fail["details"] = 429
        times = []
        orig = self.cloud._mobilelink

        def spy(req, parts):
            if "/details/" in req.url:
                times.append(self.clock.t)
            return orig(req, parts)

        self.cloud._mobilelink = spy
        self.run_for(10 * H)
        first = times[0]
        self.assertGreaterEqual(times[1] - first, 1800)
        gaps = [b - a for a, b in zip(times[1:], times[2:])]
        self.assertTrue(gaps)
        self.assertGreaterEqual(min(gaps), 540)

    def test_no_secret_reaches_the_log(self):
        with self.assertLogs("generac", level=logging.DEBUG) as cm:
            logging.getLogger("generac").debug("start")
            self.vault.values["password"] = "wrong-password-123"
            self.run_for(H)
            self.vault.values["password"] = self.cloud.password
            self.run_for(2 * H)
        text = "\n".join(cm.output)
        for secret in (self.cloud.password, "wrong-password-123", *self.cloud.refresh_tokens,
                       *self.cloud.access_tokens):
            self.assertNotIn(secret, text)
