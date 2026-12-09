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


class Auth0SessionCookieTests(Rig):
    """Finding 1: Auth0's own session cookies carry across the form steps, and nothing else ever does."""

    def test_the_login_carries_only_auth0_cookies_and_only_on_the_form_steps(self):
        self.run_for(60)
        self.assertIn("details", self.cloud.calls)  # the fake refuses a form step without its auth0 cookie
        seen = dict(self.cloud.cookies_seen[:4])
        for step in ("identifier", "password", "resume"):
            self.assertIn("auth0=", seen[step] or "", step)
        for step, header in self.cloud.cookies_seen:
            self.assertNotIn("tracker=", header or "")
            self.assertNotIn("other=", header or "")
        self.run_for(3 * H)  # refreshes
        tokens = [h for step, h in self.cloud.cookies_seen if step == "token"]
        self.assertGreaterEqual(len(tokens), 3)
        self.assertEqual(set(tokens), {None})  # the code exchange and every refresh carry no cookie

    def _custom_prompt(self, step, calls):
        self.cloud.custom_prompt = step
        self.run_for(60)
        auth = [c for c in self.cloud.calls if c in ("authorize", "identifier", "password", "resume", "token")]
        self.assertEqual(auth, calls)  # the custom-prompt redirect is never followed
        self.assertLessEqual(self.cloud.calls.count("password"), 1)  # the password is never replayed
        self.assertEqual(self.conn.gate.block["reason"], "unexpected")
        self.run_for(23 * H)
        self.assertEqual([c for c in self.cloud.calls if c == "authorize"], ["authorize"])  # held a day
        # ...then the hub tries again by itself, as the sign-in copy says (no settings change needed).
        self.cloud.custom_prompt = None
        self.run_for(2 * H)
        self.assertEqual(self.cloud.calls.count("authorize"), 2)
        self.assertIn("details", self.cloud.calls)

    def test_a_custom_prompt_after_the_email_stops_the_sign_in(self):
        self._custom_prompt("identifier", ["authorize", "identifier"])

    def test_a_custom_prompt_after_the_password_stops_the_sign_in(self):
        self._custom_prompt("password", ["authorize", "identifier", "password"])

    def test_a_callback_that_isnt_exactly_ours_stops_before_the_token_step(self):
        from generac.connector import client

        self.cloud.callback = client.REDIRECT_URI + "x"
        self.run_for(60)
        self.assertNotIn("token", self.cloud.calls)
        self.assertEqual(self.conn.gate.block["reason"], "unexpected")


class TokenStepCookieTests(Rig):
    """Auth0 sets did/did_compat on every answer, the token endpoint's use_dpop_nonce 400 included.

    The code exchange's nonce retry and every refresh must still go out without a Cookie header
    (0.1.0b1 sent them back on the retry and its own guard refused it: no live sign-in ever worked).
    """

    def test_login_and_refresh_succeed_and_no_token_step_carries_a_cookie(self):
        self.assertTrue(self.cloud.device_cookies and self.cloud.rotate_nonce)  # the vendor's behaviour
        self.run_for(60)
        self.assertEqual(self.cloud.calls.count("authorize"), 1)
        self.assertIn("details", self.cloud.calls)
        self.assertGreaterEqual(self.cloud.nonce_challenges, 1)  # the retry path ran, after a cookie-setting 400
        challenges = self.cloud.nonce_challenges
        # The device cookies were stored and carried on the form steps, so the jar did hold them.
        forms = [h for step, h in self.cloud.cookies_seen if step != "token"]
        self.assertTrue(forms and all("did=" in (h or "") for h in forms))
        self.run_for(4 * H)  # hourly refreshes, each against a rotated nonce
        self.assertEqual(self.cloud.calls.count("authorize"), 1, "a refresh failed and forced a new sign-in")
        self.assertGreater(self.cloud.nonce_challenges, challenges)
        tokens = [h for step, h in self.cloud.cookies_seen if step == "token"]
        self.assertGreaterEqual(len(tokens), 2 * 4)
        self.assertEqual(set(tokens), {None})
        before = self.cloud.calls.count("details")
        self.run_for(H)
        self.assertGreater(self.cloud.calls.count("details"), before)

    def test_refresh_alone_never_sends_a_cookie_even_with_one_left_in_the_jar(self):
        from generac.connector import client

        self.run_for(60)
        t = self.conn.gate.transport
        # A cookie Auth0 set on an earlier answer is still in the jar when a refresh starts.
        t.session.cookies.set("did", "left-over", domain=client.AUTH_HOST, path="/")
        rt = next(iter(self.cloud.refresh_tokens))
        tokens = client.refresh(t, rt, self.conn.gate.key, now=self.clock())
        self.assertTrue(tokens.access_token)
        self.assertEqual({h for step, h in self.cloud.cookies_seen if step == "token"}, {None})

    def test_mobile_link_cookies_are_never_stored_or_sent(self):
        self.assertTrue(self.cloud.ml_cookies)
        self.run_for(3 * H)
        self.assertGreater(len(self.cloud.ml_cookies_seen), 10)
        self.assertEqual(set(self.cloud.ml_cookies_seen), {None})

    def test_a_failed_sign_in_logs_the_class_status_and_detail_word(self):
        from unittest import mock

        from generac.connector import client

        with mock.patch.object(client, "AUTH_HEADERS", client.AUTH_HEADERS - {"dpop"}), \
                self.assertLogs("generac.connector.session", level=logging.WARNING) as cm:
            self.run_for(60)
        line = next(m for m in cm.output if "sign-in failed" in m)
        self.assertIn("ForbiddenRequest header", line)
        for secret in (self.cloud.password, self.cloud.email):
            self.assertNotIn(secret, "\n".join(cm.output))


class Auth0RetryAfterTests(Rig):
    """Finding 5: Auth0's Retry-After is honoured across steps and restarts."""

    def test_a_sign_in_retry_after_outlasts_the_day_hold_and_a_restart(self):
        self.cloud.blocked = True
        self.cloud.retry_after = 3 * 86400
        self.run_for(60)
        self.assertEqual(self.cloud.calls.count("authorize"), 1)
        self.cloud.blocked = False
        self.restart()
        self.run_for(2 * 86400)
        self.assertEqual(self.cloud.calls.count("authorize"), 1)  # the 24 h hold alone would have retried
        self.run_for(int(1.5 * 86400))
        self.assertEqual(self.cloud.calls.count("authorize"), 2)
        self.assertIn("details", self.cloud.calls)

    def test_a_resume_429_is_held_for_its_retry_after_across_a_restart(self):
        self.cloud.fail["resume"] = 429
        self.cloud.retry_after = 3 * 86400
        self.run_for(60)
        self.assertEqual(self.cloud.calls.count("authorize"), 1)
        self.assertEqual(self.conn.gate.block["reason"], "blocked")  # a throttle, not an unexpected page
        self.restart()
        self.run_for(2 * 86400)
        self.assertEqual(self.cloud.calls.count("authorize"), 1)  # the 24 h hold alone would have retried
        self.run_for(int(1.5 * 86400))
        self.assertEqual(self.cloud.calls.count("authorize"), 2)
        self.assertIn("details", self.cloud.calls)

    def test_a_refresh_retry_after_stops_auth0_and_mobile_link(self):
        self.run_for(H)
        stamps = []
        orig_auth, orig_ml = self.cloud._auth, self.cloud._mobilelink

        def auth(req, parts):
            stamps.append(self.clock.t)
            return orig_auth(req, parts)

        def ml(req, parts):
            stamps.append(self.clock.t)
            return orig_ml(req, parts)

        self.cloud._auth, self.cloud._mobilelink = auth, ml
        self.cloud.retry_after = 7200
        self.cloud.fail["token"] = 429
        # Run until that refresh is refused (bounded, so a broken sign-in fails here instead of hanging).
        refused_at = self.clock.t
        for _ in range(500):
            if "token" not in self.cloud.fail:
                break
            refused_at = self.clock.t
            self.clock.advance(self.conn.pass_once())
        self.assertNotIn("token", self.cloud.fail, "the refresh was never attempted")
        before = len(stamps)
        self.restart()
        self.run_for(refused_at + 7200 - 60 - self.clock.t)
        self.assertEqual(len(stamps), before, "no Auth0 or Mobile Link request inside the Retry-After")
        self.run_for(3600)
        self.assertGreater(len(stamps), before)
        self.assertGreaterEqual(min(stamps[before:]) - refused_at, 7200)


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
