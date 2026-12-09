"""A fake Mobile Link + Auth0 behind the real guarded transports (tests and the ``sample`` data source).

:class:`FakeCloud` answers ``deliver(prepared_request)`` for both hosts, so the
transport checks, the sign-in state machine, DPoP proofs and the parsers all
run exactly as against Generac. Nothing here touches the network.

The generator it serves is synthetic (``knowledge/fixtures/details_ready.json``):
apparatus 100001, model ``TEST-MODEL-1``. Its state is a script: a list of
``(from_epoch, {field: value})`` changes, or :meth:`FakeCloud.sample_status`
for the ``sample`` source (Ready, plus a 12-minute exercise every Sunday at
12:02 site time).

Like a real controller, the fake runs its exercise at the schedule's ``timeUtc``
read as wall time in the site zone (``tz``): despite its name, that field is
the controller's local clock, not UTC.
"""

import base64
import copy
import datetime as dt
import http.client
import io
import json
import time
import urllib.parse
from pathlib import Path

import requests
from requests.structures import CaseInsensitiveDict

from . import client

FIXTURES = Path(__file__).resolve().parent / "knowledge" / "fixtures"
SAMPLE_EMAIL = "sample@example.invalid"
SAMPLE_PASSWORD = "sample-password-not-real"
EXERCISE_MIN = 12
#: The sample generator's controller clock: Sundays at 12:02 site time, like the Sun Peaks unit.
SAMPLE_WALL_TIME = "12:02"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class _Raw:
    """Just enough of a urllib3 response for requests to store ``Set-Cookie`` in the session's jar."""

    def __init__(self, cookies):
        self.cookies = tuple(cookies)
        text = "".join(f"Set-Cookie: {c}\r\n" for c in cookies) + "\r\n"
        self._original_response = type("Orig", (), {"msg": http.client.parse_headers(io.BytesIO(text.encode()))})()


def _resp(request, status, body=None, headers=None, cookies=()):
    r = requests.Response()
    if cookies:
        r.raw = _Raw(cookies)
    r.status_code = status
    r.request = request
    r.url = request.url
    r.headers = CaseInsensitiveDict(headers or {})
    if body is None:
        r._content = b""
    elif isinstance(body, (dict, list)):
        r._content = json.dumps(body).encode()
        r.headers.setdefault("Content-Type", "application/json")
    else:
        r._content = body.encode() if isinstance(body, str) else body
    return r


def _add_cookies(resp, cookies):
    """Add ``Set-Cookie`` lines to a fake answer, keeping any the step set itself (by name)."""
    own = getattr(resp.raw, "cookies", ())
    names = {c.split("=", 1)[0] for c in own}
    resp.raw = _Raw(own + tuple(c for c in cookies if c.split("=", 1)[0] not in names))


def _iso(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class FakeCloud:
    """Knobs are plain attributes; counters record every request by step or route."""

    def __init__(self, clock=time.time, *, email=SAMPLE_EMAIL, password=SAMPLE_PASSWORD, sample=False,
                 tz=dt.timezone.utc):
        self.clock = clock
        self.email = email
        self.password = password
        self.sample = sample
        self.tz = tz  # the site zone (a tzinfo, or a callable returning one): the controller's clock
        self.details = fixture("details_ready.json")
        self.listing = fixture("apparatus_list.json")
        self.schedule = fixture("exercise_schedule.json")
        if sample:
            self.schedule["timeUtc"] = SAMPLE_WALL_TIME
        self.history = []  # newest first, raw entries
        self.script = []  # (from_epoch, {field: value}) applied in order
        # Knobs.
        self.mfa = False
        self.blocked = False
        self.dpop_nonce = "fake-nonce-1"
        self.rotate_refresh = True
        self.access_life = 3600
        self.revoked = False
        self.fail = {}  # route/step -> status (one-shot unless sticky)
        self.sticky = set()
        self.retry_after = None
        self.custom_prompt = None  # "identifier" or "password": that step redirects to /u/custom-prompt
        self.callback = None  # override the callback URI the resume step redirects to
        self.schedule_status = 200
        self.history_status = 200
        self.history_shape = None  # f(entries) -> the body to send instead of {"statusHistory": entries}
        self.latency = 0.0  # seconds each Mobile Link request takes on the fake clock (needs Clock.advance)
        # Vendor behaviour seen live (2026-12-09): Auth0 sets its device cookies (did, did_compat) on
        # every answer, the token endpoint's use_dpop_nonce 400 included, and hands out a new DPoP
        # nonce with each token; a load balancer in front of an API may set its own cookie.
        self.device_cookies = True
        self.rotate_nonce = True
        self.ml_cookies = True
        # State.
        self.calls = []
        self.cookies_seen = []  # (step, Cookie header) for each Auth0 request after authorize
        self.ml_cookies_seen = []  # Cookie header of each Mobile Link request
        self.nonce_challenges = 0  # use_dpop_nonce answers sent
        self.nonces_issued = 0
        self.refresh_tokens = set()
        self.access_tokens = {}
        self.codes = {}
        self.states = {}
        self._n = 0
        self._dev = 0

    # -- the generator ---------------------------------------------------------------------------

    def at(self, ts, **fields):
        self.script.append((ts, fields))
        self.script.sort(key=lambda x: x[0])

    def current(self):
        now = self.clock()
        d = copy.deepcopy(self.details)
        d["lastSeen"] = _iso(now - 3600)
        if self.sample:
            d.update(self.sample_status(now))
        for ts, fields in self.script:
            if ts <= now:
                for k, v in fields.items():
                    if k == "battery":
                        self._prop(d, client.PROP_BATTERY_V, f"{v}")
                    elif k == "run_hours":
                        self._prop(d, client.PROP_RUN_HOURS, f"{v}")
                    elif k == "lastSeen":
                        d["lastSeen"] = _iso(v) if isinstance(v, (int, float)) else v
                    else:
                        d[k] = v
        return d

    @staticmethod
    def _prop(d, code, value):
        for p in d.get("properties", []):
            if p.get("type") == code:
                p["value"] = value
                return
        d.setdefault("properties", []).append({"name": str(code), "value": value, "type": code})

    def _zone(self):
        return self.tz() if callable(self.tz) else self.tz

    def _last_start(self, now):
        """The latest exercise start at or before ``now``: the schedule's day and wall time on the
        controller's clock, which is site time (so the run's UTC instant follows the site zone)."""
        h, m = (int(x) for x in str(self.schedule.get("timeUtc", "12:02")).split(":")[:2])
        day = (int(self.schedule.get("day", 0)) - 1) % 7  # vendor 0 = Sunday -> Python weekday 6
        tz = self._zone()
        local = dt.datetime.fromtimestamp(now, tz).date()
        d = local - dt.timedelta(days=(local.weekday() - day) % 7)
        start = dt.datetime(d.year, d.month, d.day, h, m, tzinfo=tz)
        if start.timestamp() > now:
            d -= dt.timedelta(days=7)
            start = dt.datetime(d.year, d.month, d.day, h, m, tzinfo=tz)
        return start.timestamp()

    def sample_status(self, now):
        start = self._last_start(now)
        if start <= now < start + EXERCISE_MIN * 60:
            return {"apparatusStatus": 3, "statusLabel": "Exercising", "statusText": "Running exercise"}
        return {}

    def sample_history(self, now):
        out = []
        last = dt.datetime.fromtimestamp(self._last_start(now), self._zone())
        for week in range(4):
            d = last.date() - dt.timedelta(days=7 * week)
            s = dt.datetime(d.year, d.month, d.day, last.hour, last.minute, tzinfo=self._zone()).timestamp()
            e = s + EXERCISE_MIN * 60
            if e <= now:
                out.append({"type": 1, "message": "Ready to run", "eventOccurred": _iso(e)})
            if s <= now:
                out.append({"type": 3, "message": "Exercising", "eventOccurred": _iso(s)})
        return out

    def add_history(self, ts, status, message=""):
        self.history.insert(0, {"type": status, "message": message, "eventOccurred": _iso(ts)})
        self.history.sort(key=lambda e: e["eventOccurred"], reverse=True)

    # -- transport -------------------------------------------------------------------------------

    def _id(self, prefix):
        self._n += 1
        return f"{prefix}-{self._n:06d}-fake"

    def _fail(self, name, request):
        status = self.fail.get(name)
        if status is None:
            return None
        if name not in self.sticky:
            del self.fail[name]
        headers = {"Retry-After": str(self.retry_after)} if self.retry_after is not None else {}
        return _resp(request, status, {"detail": "fake"}, headers)

    def deliver(self, request):
        parts = urllib.parse.urlsplit(request.url)
        if parts.hostname == client.ML_HOST:
            return self._mobilelink(request, parts)
        if parts.hostname == client.AUTH_HOST:
            return self._auth(request, parts)
        raise AssertionError(f"unexpected host {parts.hostname}")

    def _mobilelink(self, request, parts):
        r = self._mobilelink_answer(request, parts)
        if self.ml_cookies:
            _add_cookies(r, (f"ARRAffinity=lb-{self._n}; Path=/; HttpOnly; Secure",
                             f"ARRAffinitySameSite=lb-{self._n}; Path=/; HttpOnly; Secure; SameSite=None"))
        return r

    def _mobilelink_answer(self, request, parts):
        route = client.check_mobilelink(request, client.OPTIONAL)
        self.calls.append(route)
        self.ml_cookies_seen.append(request.headers.get("Cookie"))
        if self.latency and hasattr(self.clock, "advance"):
            self.clock.advance(self.latency)
        failed = self._fail(route, request)
        if failed is not None:
            return failed
        auth = request.headers.get("Authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else ""
        if token not in self.access_tokens or self.access_tokens[token] < self.clock() or self.revoked:
            return _resp(request, 401)
        aid = parts.path.rsplit("/", 1)[-1]
        if route == "list":
            return _resp(request, 200, self.listing)
        if aid != str(self.details["apparatusId"]):
            return _resp(request, 404)
        if route == "details":
            return _resp(request, 200, self.current())
        if route == "schedule":
            if self.schedule_status != 200:
                return _resp(request, self.schedule_status)
            return _resp(request, 200, self.schedule)
        if self.history_status != 200:
            return _resp(request, self.history_status)
        q = dict(urllib.parse.parse_qsl(parts.query))
        page, size = int(q["pageNumber"]), int(q["pageSize"])
        entries = self.sample_history(self.clock()) if self.sample else self.history
        entries = [e for e in entries if client.parse_time(e["eventOccurred"]) <= self.clock()]
        if self.history_shape is not None:
            return _resp(request, 200, self.history_shape(entries[(page - 1) * size:page * size]))
        return _resp(request, 200, {"statusHistory": entries[(page - 1) * size:page * size]})

    def _auth(self, request, parts):
        r = self._auth_answer(request, parts)
        if self.device_cookies:
            self._dev += 1
            _add_cookies(r, (f"did=dev-{self._dev}; Path=/; Secure; HttpOnly; SameSite=None",
                             f"did_compat=dev-{self._dev}; Path=/; Secure; HttpOnly"))
        return r

    def _auth_answer(self, request, parts):
        step = next(k for k, v in client.AUTH_STEPS.items() if v == (request.method, parts.path))
        self.calls.append(step)
        failed = self._fail(step, request)
        if failed is not None:
            return failed
        q = dict(urllib.parse.parse_qsl(parts.query))
        body = client._body_text(request.body)
        if step == "authorize":
            if self.blocked:
                return _resp(request, 429, headers={"Retry-After": str(self.retry_after)}
                             if self.retry_after is not None else None)
            s = self._id("st")
            sess = self._id("ck")
            self.states[s] = {"app_state": q["state"], "jkt": q["dpop_jkt"], "challenge": q["code_challenge"],
                              "cookie": sess}
            # Like Auth0: the transaction cookie (needed by every later form step), a device cookie, and
            # two the connector must never store or send back (a parent-domain one and an unknown name).
            return _resp(request, 302, headers={"Location": f"/u/login/identifier?state={s}"}, cookies=(
                f"auth0={sess}; Path=/; Secure; HttpOnly; SameSite=None",
                f"did=d-{sess}; Path=/; Secure; HttpOnly",
                "tracker=t1; Domain=ecobee.com; Path=/; Secure",
                "other=o1; Path=/; Secure"))
        form = dict(urllib.parse.parse_qsl(body))
        s = q.get("state")
        flow = self.states.get(s)
        if flow is None and step != "token":
            return _resp(request, 400, '<div data-error-code="invalid-state"></div>')
        if step != "token":
            self.cookies_seen.append((step, request.headers.get("Cookie")))
            if f"auth0={flow['cookie']}" not in (request.headers.get("Cookie") or ""):
                return _resp(request, 400, '<div data-error-code="invalid-state"></div>')
        else:
            self.cookies_seen.append((step, request.headers.get("Cookie")))
        if self.custom_prompt == step:
            return _resp(request, 302, headers={"Location": f"/u/custom-prompt/1234?state={s}"})
        if step == "identifier":
            return _resp(request, 302, headers={"Location": f"/u/login/password?state={s}"})
        if step == "password":
            if form.get("password") != self.password or form.get("username", "").lower() != self.email.lower():
                return _resp(request, 400, '<div data-error-code="wrong-email-credentials"></div>')
            return _resp(request, 302, headers={"Location": f"/authorize/resume?state={s}"})
        if step == "resume":
            if self.mfa:
                return _resp(request, 302, headers={"Location": f"/u/mfa-otp-challenge?state={s}"})
            code = self._id("code")
            self.codes[code] = flow
            return _resp(request, 302, headers={
                "Location": f"{self.callback or client.REDIRECT_URI}?code={code}&state={flow['app_state']}"})
        return self._token(request, json.loads(body))

    def _token(self, request, body):
        proof = request.headers.get("DPoP", "")
        claims = json.loads(base64.urlsafe_b64decode(proof.split(".")[1] + "=="))
        if self.dpop_nonce and claims.get("nonce") != self.dpop_nonce:
            self.nonce_challenges += 1
            return _resp(request, 400, {"error": "use_dpop_nonce"}, {"DPoP-Nonce": self.dpop_nonce})
        if self.dpop_nonce and self.rotate_nonce:
            self.nonces_issued += 1
            self.dpop_nonce = f"fake-nonce-{self.nonces_issued + 1}"
        grant = body.get("grant_type")
        if grant == "authorization_code":
            if self.codes.pop(body.get("code"), None) is None:
                return _resp(request, 400, {"error": "invalid_grant"})
            rt = None
        elif grant == "refresh_token":
            rt = body.get("refresh_token")
            if rt not in self.refresh_tokens or self.revoked:
                return _resp(request, 403, {"error": "invalid_grant"})
        else:
            return _resp(request, 400, {"error": "unsupported_grant_type"})
        access = self._id("at")
        self.access_tokens[access] = self.clock() + self.access_life
        out = {"access_token": access, "expires_in": self.access_life, "token_type": "DPoP"}
        if rt is None or self.rotate_refresh:
            if rt is not None:
                self.refresh_tokens.discard(rt)
            new = self._id("rt")
            self.refresh_tokens.add(new)
            out["refresh_token"] = new
        return _resp(request, 200, out, {"DPoP-Nonce": self.dpop_nonce} if self.dpop_nonce else {})


class MemoryVault:
    """The :class:`~generac.connector.session.Vault` shape, in memory (the sample source and tests)."""

    def __init__(self, email=SAMPLE_EMAIL, password=SAMPLE_PASSWORD):
        self.values = {"password": password}
        self._email = email
        self.fail = False

    def _up(self):
        if self.fail:
            from .session import VaultError

            raise VaultError("fake")

    def get(self, name):
        self._up()
        return self.values.get(name) or None

    def set(self, name, value):
        self._up()
        self.values[name] = value

    def delete(self, name):
        self._up()
        self.values.pop(name, None)

    def email(self):
        self._up()
        return self._email
