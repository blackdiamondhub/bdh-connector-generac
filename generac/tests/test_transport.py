"""The transport guards: only the four pinned GETs reach Mobile Link, only the sign-in steps reach Auth0."""

import unittest

import requests

from generac.connector import client, execute, fake
from generac.tests.rig import Rig


def prepared(method, url, headers=None, body=None):
    return requests.Request(method, url, headers=headers or {}, data=body).prepare()


ML = f"https://{client.ML_HOST}"


class MobileLinkGuardTests(unittest.TestCase):
    def ok(self, url, **kw):
        return client.check_mobilelink(prepared("GET", url, **kw), client.OPTIONAL)

    def refused(self, method, url, enabled=client.OPTIONAL, **kw):
        with self.assertRaises(client.ForbiddenRequest):
            client.check_mobilelink(prepared(method, url, **kw), enabled)

    def test_the_four_reads_pass(self):
        self.assertEqual(self.ok(f"{ML}/api/v5/Apparatus/list"), "list")
        self.assertEqual(self.ok(f"{ML}/api/v5/Apparatus/details/100001"), "details")
        self.assertEqual(self.ok(f"{ML}/api/v1/Apparatus/exercise/100001"), "schedule")
        self.assertEqual(self.ok(f"{ML}/api/v1/Apparatus/statusHistory/100001?pageNumber=1&pageSize=20"),
                         "history")

    def test_exercise_now_and_every_write_are_refused(self):
        for path in ("/api/v1/Apparatus/exerciseNow/100001", "/api/v2/Apparatus/exerciseNow/100001",
                     "/api/v1/Apparatus/exercise/100001/set", "/api/v1/Apparatus/remoteStart/100001",
                     "/api/v5/Apparatus/details/100001/../exerciseNow"):
            self.refused("GET", ML + path)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.refused(method, f"{ML}/api/v1/Apparatus/exercise/100001", body=b"{}")
            self.refused(method, f"{ML}/api/v5/Apparatus/details/100001")

    def test_other_hosts_schemes_and_ports_are_refused(self):
        for url in ("https://evil.example/api/v5/Apparatus/list", f"http://{client.ML_HOST}/api/v5/Apparatus/list",
                    f"https://{client.ML_HOST}:444/api/v5/Apparatus/list",
                    f"https://user@{client.ML_HOST}/api/v5/Apparatus/list",
                    f"https://{client.AUTH_HOST}/api/v5/Apparatus/list"):
            self.refused("GET", url)

    def test_extra_headers_queries_and_bodies_are_refused(self):
        self.refused("GET", f"{ML}/api/v5/Apparatus/list", headers={"Cookie": "x=1"})
        self.refused("GET", f"{ML}/api/v5/Apparatus/list", headers={"X-Forwarded-For": "1.2.3.4"})
        self.refused("GET", f"{ML}/api/v5/Apparatus/list?debug=1")
        self.refused("GET", f"{ML}/api/v1/Apparatus/statusHistory/100001?pageNumber=1&pageSize=500")
        self.refused("GET", f"{ML}/api/v1/Apparatus/statusHistory/100001?pageNumber=1")
        self.refused("GET", f"{ML}/api/v5/Apparatus/list", body=b"x")

    def test_a_disabled_optional_route_is_refused(self):
        self.refused("GET", f"{ML}/api/v1/Apparatus/exercise/100001", enabled=())
        self.assertEqual(client.check_mobilelink(prepared("GET", f"{ML}/api/v5/Apparatus/list"), ()), "list")

    def test_the_guard_runs_before_any_send(self):
        sent = []
        t = client.MobileLinkTransport(deliver=lambda req: sent.append(req))
        with self.assertRaises(client.ForbiddenRequest):
            t.get("/api/v1/Apparatus/exerciseNow/100001")
        with self.assertRaises(client.ForbiddenRequest):
            t.get("https://evil.example/x")
        self.assertEqual(sent, [])


class AuthGuardTests(unittest.TestCase):
    def setUp(self):
        self.t = client.AuthTransport(deliver=lambda req: None)

    def check(self, step, method, url, **kw):
        self.t.expect = step
        try:
            self.t.check(prepared(method, url, **kw))
        finally:
            self.t.expect = None

    def test_only_the_expected_step(self):
        with self.assertRaises(client.ForbiddenRequest):
            self.check("authorize", "POST", f"https://{client.AUTH_HOST}/oauth/token")
        with self.assertRaises(client.ForbiddenRequest):
            self.check(None, "GET", f"https://{client.AUTH_HOST}/authorize")
        with self.assertRaises(client.ForbiddenRequest):
            self.check("authorize", "GET", "https://evil.example/authorize")

    def test_the_password_goes_only_in_the_password_body(self):
        self.t.guard("hunter2-secret", "password")
        url = f"https://{client.AUTH_HOST}/u/login/password?state=s"
        self.check("password", "POST", url, body=b"password=hunter2-secret")
        with self.assertRaises(client.ForbiddenRequest):
            self.check("password", "POST", url + "&p=hunter2-secret", body=b"x")
        with self.assertRaises(client.ForbiddenRequest):
            self.check("password", "POST", url, headers={"Referer": "hunter2-secret"}, body=b"x")
        with self.assertRaises(client.ForbiddenRequest):
            self.check("identifier", "POST", f"https://{client.AUTH_HOST}/u/login/identifier?state=s",
                       body=b"username=hunter2-secret")
        with self.assertRaises(client.ForbiddenRequest):
            self.check("token", "POST", f"https://{client.AUTH_HOST}/oauth/token", body=b'{"x":"hunter2-secret"}')

    def _jar(self, *cookies):
        import http.cookiejar as cj
        for name, value, domain in cookies:
            self.t.session.cookies.set_cookie(cj.Cookie(0, name, value, None, False, domain, False, False, "/",
                                                        True, True, None, False, None, None, {}))

    def test_only_auth0_session_cookies_on_the_form_steps(self):
        self._jar(("auth0", "a1", client.AUTH_HOST), ("did", "d1", client.AUTH_HOST))
        form = f"https://{client.AUTH_HOST}/u/login/identifier?state=s"
        self.check("identifier", "POST", form, headers={"Cookie": "auth0=a1; did=d1"}, body=b"x")
        self.check("resume", "GET", f"https://{client.AUTH_HOST}/authorize/resume?state=s",
                   headers={"Cookie": "auth0=a1"})
        refused = (
            ("identifier", "POST", form, "auth0=a1; other=o1"),     # a name outside the allowlist
            ("identifier", "POST", form, "auth0=forged"),           # a value the jar doesn't hold
            ("identifier", "POST", form, "auth0"),                  # malformed
            ("token", "POST", f"https://{client.AUTH_HOST}/oauth/token", "auth0=a1"),  # never on the token step
            ("authorize", "GET", f"https://{client.AUTH_HOST}/authorize", "auth0=a1"),
        )
        for step, method, url, cookie in refused:
            with self.assertRaises(client.ForbiddenRequest, msg=(step, cookie)):
                self.check(step, method, url, headers={"Cookie": cookie}, body=b"x" if method == "POST" else None)

    def test_the_jar_keeps_only_host_only_auth0_cookies(self):
        policy = self.t.session.cookies._policy
        import http.cookiejar as cj
        req = type("R", (), {"get_full_url": lambda s: f"https://{client.AUTH_HOST}/authorize",
                             "get_host": lambda s: client.AUTH_HOST, "unverifiable": False,
                             "get_type": lambda s: "https", "type": "https", "host": client.AUTH_HOST,
                             "is_unverifiable": lambda s: False})()

        def ck(name, domain, specified=False):
            return cj.Cookie(0, name, "v", None, False, domain, specified, domain.startswith("."), "/", True,
                             True, None, False, None, None, {})
        self.assertTrue(policy.set_ok(ck("auth0", client.AUTH_HOST), req))
        self.assertFalse(policy.set_ok(ck("tracker", client.AUTH_HOST), req))
        self.assertFalse(policy.set_ok(ck("auth0", ".ecobee.com", True), req))


class CallbackTests(unittest.TestCase):
    def loc(self, location):
        resp = requests.Response()
        resp.status_code = 302
        resp.headers["Location"] = location
        return client._location(resp, "resume")

    def test_only_the_exact_callback(self):
        self.assertEqual(self.loc(f"{client.REDIRECT_URI}?code=c&state=s"), ("callback", {"code": "c", "state": "s"}))
        for bad in (f"{client.REDIRECT_URI}x?code=c&state=s", f"{client.REDIRECT_URI}/../x?code=c&state=s",
                    f"{client.REDIRECT_URI}?code=c&state=s#f", f"{client.REDIRECT_URI}?code=c&state=s&extra=1",
                    f"{client.REDIRECT_URI}?error=access_denied&state=s", f"{client.REDIRECT_URI}?code=c",
                    "com.generac.mobilelink.auth0://evil.example/ios/com.generac.mobilelink/callback?code=c&state=s",
                    "evil://auth.ecobee.com/ios/com.generac.mobilelink/callback?code=c&state=s",
                    "http://auth.ecobee.com/authorize/resume?state=s"):
            with self.assertRaises(client.UnexpectedAuthFlow, msg=bad):
                self.loc(bad)


class FakeCloudTests(Rig):
    def test_a_normal_run_only_uses_allowed_steps_and_routes(self):
        self.settings["exercise_mode"] = "unavailable"
        self.connect()
        self.run_for(8 * 86400)
        allowed = set(client.ROUTES) | set(client.AUTH_STEPS)
        self.assertLessEqual(set(self.cloud.calls), allowed)
        self.assertIn("details", self.cloud.calls)


class ExecuteTests(unittest.TestCase):
    def test_every_command_is_refused(self):
        for cmd in ({"op": "set", "key": "mode", "value": "off"}, {"op": "exerciseNow"}, {}):
            r = execute.execute("generac-100001", cmd)
            self.assertEqual(type(r).__name__, "Refused")


class SampleSourceTests(unittest.TestCase):
    def test_the_sample_account_is_not_real(self):
        self.assertTrue(fake.SAMPLE_EMAIL.endswith("@example.invalid"))
