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


class FakeCloudTests(Rig):
    def test_a_normal_run_only_uses_allowed_steps_and_routes(self):
        self.settings["exercise_mode"] = "schedule"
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
