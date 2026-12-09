"""The Mobile Link client: the only module that sends bytes to Generac.

Read-only by construction. Two transports, each a ``requests.Session`` whose
``HTTPAdapter.send`` checks the final prepared request before anything leaves
(plan §1.2):

- :class:`MobileLinkTransport` (``app.mobilelinkgen.com``): ``GET`` on pinned
  routes only, no body, fixed headers, redirects never followed. Every write and
  ``exerciseNow`` (a GET that starts the engine) fail the check before I/O.
- :class:`AuthTransport` (``auth.ecobee.com``): a fixed Auth0 sign-in state
  machine. Each request must be the step the flow expects; each redirect is
  validated before the next step is sent; the password goes only in the body of
  ``POST /u/login/password`` and the refresh token only to ``POST /oauth/token``.

The Auth0 flow, the DPoP key and the API routes are derived from
binarydev/ha-generac (MIT License, Copyright (c) 2025 binarydev; v0.5.7 is
what Sun Peaks runs, checked against 38f73c3 / VERSION 0.6.1), rewritten for
``requests`` and narrowed: no MFA code entry, no custom-prompt auto-accept, no
retries of a sign-in step. See ``knowledge/THIRD_PARTY.md`` for the licence.

Errors carry only a class and an HTTP status, never a body, URL query, token
or password.
"""

from __future__ import annotations

import base64
import email.utils
import hashlib
import http.cookiejar
import json
import logging
import math
import re
import secrets as _random
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from requests.adapters import HTTPAdapter

log = logging.getLogger(__name__)

ML_HOST = "app.mobilelinkgen.com"
AUTH_HOST = "auth.ecobee.com"
TIMEOUT_S = 20

CLIENT_ID = "eyjSuHZLjX3JC1lNmougLa8rjUw666TN"
CALLBACK_PREFIX = "com.generac.mobilelink.auth0://auth.ecobee.com/ios/com.generac.mobilelink/callback"
REDIRECT_URI = CALLBACK_PREFIX
SCOPE = "openid email offline_access invoke:api"
AUDIENCE = "https://prod.ecobee.com/api/v1"
TOKEN_URL = f"https://{AUTH_HOST}/oauth/token"
USER_AGENT_API = "mobilelink/86535 CFNetwork/3860.500.112 Darwin/25.4.0"
USER_AGENT_WEB = ("Mozilla/5.0 (iPhone; CPU iPhone OS 26_4 like Mac OS X) "
                  "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148")
_AUTH0_CLIENT = base64.urlsafe_b64encode(json.dumps(
    {"env": {"swift": "6.x", "iOS": "26.4"}, "version": "2.16.2", "name": "Auth0.swift"},
    separators=(",", ":")).encode()).rstrip(b"=").decode()

#: Generac apparatus types the connector serves (0 = generator; 2 is a propane tank monitor).
GENERATOR_TYPE = 0


# -- errors ---------------------------------------------------------------------------------------

class GeneracError(Exception):
    """Base error. ``str()`` is the class name plus the HTTP status, nothing else."""

    def __init__(self, status=None, detail=""):
        self.status = status
        # ``detail`` is a fixed word chosen here (never vendor text), for logs.
        self.detail = detail
        super().__init__(" ".join(x for x in (type(self).__name__, str(status or ""), detail) if x))


class ForbiddenRequest(GeneracError):
    """A request the transport refuses to send (a write, another host, an unpinned route...)."""


class UnexpectedRedirect(GeneracError):
    """Mobile Link answered with a redirect; it is never followed."""


class UnexpectedAuthFlow(GeneracError):
    """Auth0 led somewhere the fixed sign-in flow doesn't go (treated as Blocked)."""


class InvalidCredentials(GeneracError):
    """The email or password was refused."""


class MfaRequired(GeneracError):
    """Auth0 asked for a verification code, which the hub can't enter."""


class Blocked(GeneracError):
    """Auth0 is refusing sign-ins for now (rate limit, lock, too many attempts).

    ``retry_after`` is Auth0's ``Retry-After`` in seconds when it sent one (a 429), else None.
    """

    def __init__(self, status=None, detail="", retry_after=None):
        self.retry_after = retry_after
        super().__init__(status, detail)


class InvalidGrant(GeneracError):
    """The refresh token is revoked or expired: a password sign-in is needed."""


class RateLimited(GeneracError):
    """429 (or 503 with Retry-After). ``retry_after`` is seconds, or None without the header."""

    def __init__(self, status, retry_after=None):
        self.retry_after = retry_after
        super().__init__(status)


class NotAuthorized(GeneracError):
    """401 that survived one token refresh."""


class EndpointRefused(GeneracError):
    """403 or 404 on a route: that endpoint is turned off for a while."""


class RouteRefused(EndpointRefused):
    """A 401 on an optional route (history, schedule) with the token the core reads use.

    The account may simply not be allowed that route (a free plan, say): the route is turned
    off for a while; the session is neither refreshed nor signed in again because of it.
    """


class Unavailable(GeneracError):
    """Network error, timeout, 5xx or an unreadable answer: try again later."""


#: Sign-in failures that stop password sign-ins until something changes (plan §6).
DEFINITIVE_AUTH = (InvalidCredentials, MfaRequired, Blocked, UnexpectedAuthFlow)


# -- the guarded adapter --------------------------------------------------------------------------

class GuardedAdapter(HTTPAdapter):
    """An HTTPAdapter that runs ``check(prepared_request)`` before every send.

    ``deliver`` (tests, the fixture backend) answers instead of the network; it
    is called only after the check passes, exactly like the real send.
    """

    def __init__(self, check, deliver=None):
        super().__init__(max_retries=0)
        self._check = check
        self._deliver = deliver

    def send(self, request, **kwargs):
        self._check(request)
        if self._deliver is not None:
            return self._deliver(request)
        return super().send(request, **kwargs)


def _session(check, deliver):
    s = requests.Session()
    s.headers.clear()
    # Every call passes allow_redirects=False; requests still prepares the next hop (``_next``) and
    # raises TooManyRedirects on any 3xx when this is 0, so it must be at least 1. Nothing follows it.
    s.max_redirects = 1
    adapter = GuardedAdapter(check, deliver)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s


def _origin_ok(parts, host):
    return (parts.scheme == "https" and parts.hostname == host and parts.port is None
            and parts.username is None and parts.password is None and parts.netloc == host
            and not parts.fragment)


def _body_text(body):
    if body is None:
        return ""
    if isinstance(body, bytes):
        return body.decode("utf-8", "replace")
    return str(body)


# -- Mobile Link ----------------------------------------------------------------------------------

def _int_in(lo, hi):
    def ok(value):
        return bool(re.fullmatch(r"[0-9]{1,3}", value)) and lo <= int(value) <= hi
    return ok


#: Pinned routes: name -> (path regex, {query param: validator}). Core routes are always on.
ROUTES = {
    "list": (re.compile(r"/api/v5/Apparatus/list"), {}),
    "details": (re.compile(r"/api/v5/Apparatus/details/[0-9]{1,12}"), {}),
    "history": (re.compile(r"/api/v1/Apparatus/statusHistory/[0-9]{1,12}"),
                {"pageNumber": _int_in(1, 50), "pageSize": _int_in(1, 50)}),
    "schedule": (re.compile(r"/api/v1/Apparatus/exercise/[0-9]{1,12}"), {}),
}
CORE = ("list", "details")
OPTIONAL = ("history", "schedule")
ML_HEADERS = frozenset({"authorization", "accept", "user-agent", "accept-language"})


def check_mobilelink(request, enabled=None):
    """Raise ForbiddenRequest unless ``request`` is a GET of an enabled pinned route (plan §1.2)."""
    enabled = set(CORE) | set(enabled or ())
    try:
        parts = urllib.parse.urlsplit(request.url or "")
    except ValueError:
        raise ForbiddenRequest(detail="malformed url") from None
    if not _origin_ok(parts, ML_HOST):
        raise ForbiddenRequest(detail="origin")
    if request.method != "GET":
        raise ForbiddenRequest(detail="method")
    if request.body not in (None, b"", ""):
        raise ForbiddenRequest(detail="body")
    for name in request.headers:
        if name.lower() not in ML_HEADERS:
            raise ForbiddenRequest(detail="header")
    for name in enabled:
        pattern, params = ROUTES[name]
        if not pattern.fullmatch(parts.path):
            continue
        try:
            query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True, strict_parsing=bool(parts.query))
        except ValueError:
            raise ForbiddenRequest(detail="query") from None
        names = [k for k, _ in query]
        if sorted(names) != sorted(params) or len(set(names)) != len(names):
            raise ForbiddenRequest(detail="query")
        if not all(params[k](v) for k, v in query):
            raise ForbiddenRequest(detail="query")
        return name
    raise ForbiddenRequest(detail="route")


class MobileLinkTransport:
    """GETs to Mobile Link through the guarded adapter. ``enabled`` holds the optional routes in use."""

    def __init__(self, deliver=None, timeout=TIMEOUT_S):
        self.enabled = set(OPTIONAL)
        self.timeout = timeout
        self.session = _session(lambda req: check_mobilelink(req, self.enabled), deliver)
        # The API is bearer-only: a cookie it sets (a load balancer's, say) is never stored or sent back.
        self.session.cookies.set_policy(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))

    def get(self, path, params=None, headers=None):
        if not path.startswith("/api/"):
            raise ForbiddenRequest(detail="route")
        url = f"https://{ML_HOST}{path}"
        try:
            return self.session.request("GET", url, params=params, headers=headers or {},
                                        allow_redirects=False, timeout=self.timeout)
        except GeneracError:
            raise
        except (requests.RequestException, OSError) as exc:
            raise Unavailable(detail=type(exc).__name__) from None


def parse_retry_after(value, now=None):
    """Seconds from a Retry-After header (seconds or an HTTP date); None when absent or unreadable."""
    if value is None:
        return None
    value = str(value).strip()
    if re.fullmatch(r"[0-9]{1,7}", value):
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    return max(0.0, when.timestamp() - (now if now is not None else time.time()))


class MobileLinkApi:
    """The four reads. ``tokens`` has ``access_token()`` and ``unauthorized(token)`` (one refresh)."""

    def __init__(self, transport, tokens):
        self.transport = transport
        self.tokens = tokens

    def _get(self, path, params=None, optional=False):
        for attempt in (0, 1):
            token = self.tokens.access_token()
            resp = self.transport.get(path, params, {"Authorization": f"Bearer {token}",
                                                     "Accept": "application/json",
                                                     "User-Agent": USER_AGENT_API})
            status = resp.status_code
            if 300 <= status < 400:
                raise UnexpectedRedirect(status)
            if status == 401:
                if optional:
                    # The token is the one the core reads use; a 401 here is this route refusing the
                    # account, not the session ending. No refresh, no sign-in: the caller turns it off.
                    raise RouteRefused(status, "optional route")
                if attempt == 0:
                    self.tokens.unauthorized(token)
                    continue
                raise NotAuthorized(status)
            retry = parse_retry_after(resp.headers.get("Retry-After"))
            if status == 429 or (status == 503 and retry is not None):
                raise RateLimited(status, retry)
            if status in (403, 404):
                raise EndpointRefused(status)
            if status == 204:
                return None
            if status != 200:
                raise Unavailable(status)
            try:
                return resp.json()
            except ValueError:
                raise Unavailable(status, "json") from None
        raise NotAuthorized(401)  # pragma: no cover - the loop returns or raises

    def apparatus_list(self):
        data = self._get("/api/v5/Apparatus/list")
        if not isinstance(data, list):
            raise Unavailable(200, "list shape")
        return data

    def details(self, apparatus_id):
        return self._get(f"/api/v5/Apparatus/details/{int(apparatus_id)}")

    def history(self, apparatus_id, page=1, size=20):
        return self._get(f"/api/v1/Apparatus/statusHistory/{int(apparatus_id)}",
                         {"pageNumber": str(int(page)), "pageSize": str(int(size))}, optional=True)

    def schedule(self, apparatus_id):
        return self._get(f"/api/v1/Apparatus/exercise/{int(apparatus_id)}", optional=True)


# -- DPoP and PKCE --------------------------------------------------------------------------------

def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


@dataclass
class DPoPKey:
    """An ES256 (P-256) key, its JWK and RFC 7638 thumbprint."""

    private_key: object
    jwk: dict
    thumbprint: str

    @classmethod
    def generate(cls):
        return cls._from_private(ec.generate_private_key(ec.SECP256R1()))

    @classmethod
    def from_pem(cls, pem: str):
        priv = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
        if not isinstance(priv, ec.EllipticCurvePrivateKey):
            raise ValueError("expected an EC private key")
        return cls._from_private(priv)

    @classmethod
    def _from_private(cls, priv):
        nums = priv.public_key().public_numbers()
        jwk = {"crv": "P-256", "kty": "EC", "x": b64url(nums.x.to_bytes(32, "big")),
               "y": b64url(nums.y.to_bytes(32, "big"))}
        canonical = json.dumps(jwk, separators=(",", ":"), sort_keys=True).encode()
        return cls(priv, jwk, b64url(hashlib.sha256(canonical).digest()))

    def to_pem(self) -> str:
        return self.private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()).decode("ascii")

    def sign_proof(self, htm, htu, nonce=None, now=None):
        header = {"alg": "ES256", "typ": "dpop+jwt", "jwk": self.jwk}
        payload = {"jti": str(uuid.uuid4()), "htm": htm.upper(), "htu": htu,
                   "iat": int(now if now is not None else time.time())}
        if nonce is not None:
            payload["nonce"] = nonce
        signing_input = (b64url(json.dumps(header, separators=(",", ":")).encode()) + "."
                         + b64url(json.dumps(payload, separators=(",", ":")).encode())).encode("ascii")
        r, s = decode_dss_signature(self.private_key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
        return signing_input.decode("ascii") + "." + b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def make_pkce():
    verifier = b64url(_random.token_bytes(32))
    return verifier, b64url(hashlib.sha256(verifier.encode("ascii")).digest())


# -- Auth0 ----------------------------------------------------------------------------------------

AUTH_STEPS = {
    "authorize": ("GET", "/authorize"),
    "identifier": ("POST", "/u/login/identifier"),
    "password": ("POST", "/u/login/password"),
    "resume": ("GET", "/authorize/resume"),
    "token": ("POST", "/oauth/token"),
}
AUTH_HEADERS = frozenset({"user-agent", "accept", "content-type", "origin", "referer", "dpop",
                          "content-length", "accept-language"})
#: Auth0 Universal Login's own cookies (transaction, device, MFA remember, and the Cloudflare pair in
#: front of it). The jar stores only these, only host-only on AUTH_HOST, and they go back only on the
#: form steps; the token exchange and refresh carry none.
AUTH_COOKIES = frozenset({"auth0", "auth0_compat", "did", "did_compat", "auth0-mf", "auth0-mf_compat",
                          "__cf_bm", "_cfuvid"})
COOKIE_STEPS = frozenset({"identifier", "password", "resume"})
_MIN_SECRET = 6


class _AuthCookiePolicy(http.cookiejar.DefaultCookiePolicy):
    """Stores only :data:`AUTH_COOKIES` set by AUTH_HOST for itself (never a parent-domain cookie)."""

    def __init__(self):
        super().__init__(allowed_domains=[AUTH_HOST])

    def set_ok(self, cookie, request):
        return (cookie.name in AUTH_COOKIES and cookie.domain == AUTH_HOST and not cookie.domain_specified
                and super().set_ok(cookie, request))


def _cookie_pairs(header):
    out = []
    for part in header.split(";"):
        name, sep, value = part.strip().partition("=")
        if not sep or not name:
            raise ForbiddenRequest(detail="cookie")
        out.append((name, value))
    return out


class AuthTransport:
    """Requests to Auth0. Each must be the step the flow set in ``expect``; secrets go only where allowed."""

    def __init__(self, deliver=None, timeout=TIMEOUT_S):
        self.deliver = deliver
        self.timeout = timeout
        self.expect = None
        # secret -> the only step whose body may carry it.
        self._secrets = {}
        self.session = None
        self.new_session()

    def new_session(self):
        """A fresh cookie jar (one per sign-in; refreshes need none)."""
        if self.session is not None:
            self.session.close()
        self.session = _session(self.check, self.deliver)
        self.session.cookies.set_policy(_AuthCookiePolicy())

    def drop_cookies(self):
        self.session.cookies.clear()

    def _check_cookies(self, step, header):
        if step not in COOKIE_STEPS:
            raise ForbiddenRequest(detail="cookie step")
        jar = {(c.name, c.value) for c in self.session.cookies if c.domain == AUTH_HOST}
        for name, value in _cookie_pairs(header):
            if name not in AUTH_COOKIES or (name, value) not in jar:
                raise ForbiddenRequest(detail="cookie")

    def guard(self, secret, step):
        if secret and len(secret) >= _MIN_SECRET:
            self._secrets[secret] = step

    def forget(self):
        self._secrets.clear()

    def check(self, request):
        try:
            parts = urllib.parse.urlsplit(request.url or "")
        except ValueError:
            raise ForbiddenRequest(detail="malformed url") from None
        if not _origin_ok(parts, AUTH_HOST):
            raise ForbiddenRequest(detail="origin")
        step = self.expect
        if step is None or (request.method, parts.path) != AUTH_STEPS[step]:
            raise ForbiddenRequest(detail="step")
        for name, value in request.headers.items():
            if name.lower() == "cookie":
                self._check_cookies(step, value)
            elif name.lower() not in AUTH_HEADERS:
                raise ForbiddenRequest(detail="header")
        body = _body_text(request.body)
        where = " ".join((request.url or "", body, " ".join(str(v) for v in request.headers.values())))
        for secret, allowed in self._secrets.items():
            forms = {secret, urllib.parse.quote_plus(secret), urllib.parse.quote(secret, safe="")}
            if any(f in where for f in forms):
                in_body_only = not any(f in (request.url or "") for f in forms) and \
                    not any(f in " ".join(str(v) for v in request.headers.values()) for f in forms)
                if step != allowed or not in_body_only:
                    raise ForbiddenRequest(detail="secret placement")

    def send(self, step, url, **kwargs):
        if step not in COOKIE_STEPS:
            # Auth0 sets its device cookies (did, did_compat) on every answer, the token endpoint's
            # use_dpop_nonce 400 included. Steps outside the form flow (the authorize start, the code
            # exchange, its nonce retry and every refresh) start from an empty jar, so they never
            # carry one; the guard still refuses any Cookie header on them.
            self.drop_cookies()
        self.expect = step
        try:
            return self.session.request(AUTH_STEPS[step][0], url, allow_redirects=False,
                                        timeout=self.timeout, **kwargs)
        except GeneracError:
            raise
        except (requests.RequestException, OSError) as exc:
            raise Unavailable(detail=type(exc).__name__) from None
        finally:
            self.expect = None


@dataclass
class Tokens:
    access_token: str
    expires_at: float
    refresh_token: str | None = None
    nonce: str | None = None


def _location(resp, step):
    """The validated redirect target of a sign-in step: (path, query dict) on auth.ecobee.com, or the callback."""
    if resp.status_code not in (302, 303):
        return None
    loc = resp.headers.get("Location", "")
    if "://" in loc and not loc.lower().startswith("https://"):
        # Only the app's own callback, exactly: scheme, host and path, a code and a state, nothing else.
        try:
            parts = urllib.parse.urlsplit(loc)
            query = urllib.parse.parse_qsl(parts.query, strict_parsing=True)
        except ValueError:
            raise UnexpectedAuthFlow(resp.status_code, f"{step} callback") from None
        base = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        if base != REDIRECT_URI or parts.fragment or sorted(k for k, _ in query) != ["code", "state"]:
            raise UnexpectedAuthFlow(resp.status_code, f"{step} callback")
        return ("callback", dict(query))
    target = urllib.parse.urlsplit(urllib.parse.urljoin(f"https://{AUTH_HOST}/", loc))
    if not _origin_ok(target, AUTH_HOST):
        raise UnexpectedAuthFlow(resp.status_code, f"{step} redirect origin")
    return (target.path, dict(urllib.parse.parse_qsl(target.query)))


_CRED_CODES = ("password", "credential", "user", "email")
_BLOCK_CODES = ("block", "lock", "many-attempts", "many_attempts", "too-many", "suspicious")


def _retry_after(resp):
    return parse_retry_after(resp.headers.get("Retry-After"))


def _form_failure(resp, step):
    """Classify a non-redirect answer to a sign-in form. Raises."""
    status = resp.status_code
    if status == 429:
        raise Blocked(status, "rate limited", _retry_after(resp))
    if status >= 500:
        raise Unavailable(status)
    m = re.search(r'data-error-code="([^"]+)"', resp.text or "")
    code = (m.group(1) if m else "").lower()
    if any(s in code for s in _BLOCK_CODES):
        raise Blocked(status, "auth0 block")
    if any(s in code for s in _CRED_CODES):
        raise InvalidCredentials(status)
    if status == 400 and step == "password":
        raise InvalidCredentials(status)
    raise UnexpectedAuthFlow(status, f"{step} page")


def _form(transport, step, state, fields):
    url = f"https://{AUTH_HOST}{AUTH_STEPS[step][1]}"
    headers = {"User-Agent": USER_AGENT_WEB, "Content-Type": "application/x-www-form-urlencoded",
               "Accept": "text/html,*/*", "Origin": f"https://{AUTH_HOST}"}
    resp = transport.send(step, url, params={"state": state}, data=urllib.parse.urlencode(fields),
                          headers=headers)
    target = _location(resp, step)
    if target is None:
        _form_failure(resp, step)
    return target


def _token_post(transport, key, body, now):
    nonce = None
    for _ in (0, 1):
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "DPoP": key.sign_proof("POST", TOKEN_URL, nonce=nonce, now=now), "User-Agent": USER_AGENT_API}
        resp = transport.send("token", TOKEN_URL, data=json.dumps(body), headers=headers)
        try:
            payload = resp.json()
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if resp.status_code == 400 and payload.get("error") == "use_dpop_nonce" and \
                resp.headers.get("DPoP-Nonce") and nonce is None:
            nonce = resp.headers.get("DPoP-Nonce")
            continue
        return resp, payload, resp.headers.get("DPoP-Nonce") or nonce
    return resp, payload, nonce


def _tokens(payload, nonce, now):
    access = payload.get("access_token")
    if not isinstance(access, str) or not access:
        raise Unavailable(200, "token shape")
    try:
        life = float(payload.get("expires_in") or 0)
    except (TypeError, ValueError):
        life = 0.0
    rt = payload.get("refresh_token")
    return Tokens(access, now + (life if math.isfinite(life) and life > 0 else 300.0),
                  rt if isinstance(rt, str) and rt else None, nonce)


def login(transport, email_addr, password, key, now=None):
    """One password sign-in, start to token. Returns Tokens with a refresh token. Never retries a step."""
    now = time.time() if now is None else now
    email_addr = email_addr.strip()
    transport.new_session()
    transport.forget()
    transport.guard(password, "password")
    try:
        state = b64url(_random.token_bytes(32))
        verifier, challenge = make_pkce()
        params = {"response_type": "code", "code_challenge": challenge, "code_challenge_method": "S256",
                  "redirect_uri": REDIRECT_URI, "scope": SCOPE, "audience": AUDIENCE, "state": state,
                  "dpop_jkt": key.thumbprint, "client_id": CLIENT_ID, "prompt": "login", "login_hint": "",
                  "auth0Client": _AUTH0_CLIENT}
        resp = transport.send("authorize", f"https://{AUTH_HOST}/authorize", params=params,
                              headers={"User-Agent": USER_AGENT_WEB, "Accept": "text/html,*/*"})
        target = _location(resp, "authorize")
        if target is None:
            if resp.status_code == 429:
                raise Blocked(429, "rate limited", _retry_after(resp))
            if resp.status_code >= 500:
                raise Unavailable(resp.status_code)
            raise UnexpectedAuthFlow(resp.status_code, "authorize")
        if target[0] != "/u/login/identifier" or not target[1].get("state"):
            raise UnexpectedAuthFlow(resp.status_code, "authorize target")
        path, qs = _form(transport, "identifier", target[1]["state"], {
            "state": target[1]["state"], "username": email_addr, "js-available": "true",
            "webauthn-available": "true", "is-brave": "false", "webauthn-platform-available": "true",
            "action": "default"})
        if path == "/u/login/identifier":
            raise InvalidCredentials(302, "email")
        if path != "/u/login/password" or not qs.get("state"):
            raise UnexpectedAuthFlow(302, "identifier target")
        path, qs = _form(transport, "password", qs["state"], {
            "state": qs["state"], "username": email_addr, "password": password, "action": "default"})
        if path in ("/u/login/password", "/u/login/identifier"):
            raise InvalidCredentials(302, "password")
        if path != "/authorize/resume" or not qs.get("state"):
            raise UnexpectedAuthFlow(302, "password target")
        resp = transport.send("resume", f"https://{AUTH_HOST}/authorize/resume", params={"state": qs["state"]},
                              headers={"User-Agent": USER_AGENT_WEB, "Accept": "text/html,*/*"})
        target = _location(resp, "resume")
        if target is None:
            if resp.status_code == 429:
                raise Blocked(429, "rate limited", _retry_after(resp))
            if resp.status_code >= 500:
                raise Unavailable(resp.status_code)
            raise UnexpectedAuthFlow(resp.status_code, "resume")
        path, qs = target
        if path.startswith("/u/mfa-"):
            raise MfaRequired(302)
        if path != "callback":
            raise UnexpectedAuthFlow(302, "resume target")
        # The callback is the app's own URI: never fetched, only read.
        if qs.get("state") != state or not qs.get("code"):
            raise UnexpectedAuthFlow(302, "callback state")
        transport.drop_cookies()  # the sign-in pages are done; the token exchange carries no cookie
        transport.guard(qs["code"], "token")
        transport.guard(verifier, "token")
        resp, payload, nonce = _token_post(transport, key, {
            "grant_type": "authorization_code", "client_id": CLIENT_ID, "code": qs["code"],
            "code_verifier": verifier, "redirect_uri": REDIRECT_URI}, now)
        if resp.status_code != 200:
            if resp.status_code == 429:
                raise Blocked(429, "rate limited", _retry_after(resp))
            if resp.status_code >= 500:
                raise Unavailable(resp.status_code)
            raise UnexpectedAuthFlow(resp.status_code, "code exchange")
        tokens = _tokens(payload, nonce, now)
        if not tokens.refresh_token:
            raise UnexpectedAuthFlow(200, "no refresh token")
        return tokens
    finally:
        transport.forget()
        transport.new_session()


def refresh(transport, refresh_token, key, nonce=None, now=None):
    """A new access token from the refresh token (DPoP-bound). Tokens.refresh_token is set only if rotated."""
    now = time.time() if now is None else now
    transport.forget()
    transport.guard(refresh_token, "token")
    try:
        body = {"grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": refresh_token}
        resp, payload, nonce = _token_post(transport, key, body, now)
        status = resp.status_code
        if status == 200:
            tokens = _tokens(payload, nonce, now)
            if tokens.refresh_token == refresh_token:
                tokens.refresh_token = None
            return tokens
        if payload.get("error") == "invalid_grant" or status in (401, 403):
            raise InvalidGrant(status)
        if status == 429:
            raise RateLimited(status, parse_retry_after(resp.headers.get("Retry-After"), now))
        raise Unavailable(status)
    finally:
        transport.forget()


# -- parsing --------------------------------------------------------------------------------------

# Detail property type codes (binarydev sensor.py; plan §1.3).
PROP_BATTERY_V = 70
PROP_RUN_HOURS = 71
PROP_PROTECTION_HOURS = 32
PROP_EXERCISE_MINUTES = 95
_PROP_NAMES = {PROP_BATTERY_V: ("batteryvoltage",), PROP_RUN_HOURS: ("runhours", "enginehours"),
               PROP_PROTECTION_HOURS: ("protectiontime", "protectionhours"),
               PROP_EXERCISE_MINUTES: ("exerciseduration", "exerciseminutes")}

#: Mobile Link subscription ``type`` the web app treats as the free plan (app.js ``freeSubscriptionType``).
FREE_SUBSCRIPTION_TYPE = 1

_logged_once = set()


def log_once(key, msg, *args):
    if key not in _logged_once:
        _logged_once.add(key)
        log.warning(msg, *args)


def _num(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().rstrip("%").strip()
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _bool(value):
    return value if isinstance(value, bool) else None


def _int(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,6}", value.strip()):
        return int(value)
    return None


def _text(value, limit=200):
    if not isinstance(value, str):
        return None
    value = re.sub(r"\s+", " ", value).strip()
    return value[:limit] or None


def parse_time(value):
    """Epoch seconds from a Mobile Link timestamp (ISO 8601; naive means UTC); None if unreadable."""
    import datetime as dt

    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    m = re.fullmatch(r"(.*T\d\d:\d\d:\d\d)(\.\d+)?(.*)", text)
    if m and m.group(2):  # Python < 3.11 can't read 7-digit fractions; keep microseconds.
        text = m.group(1) + m.group(2)[:7].ljust(7, "0")[:7] + m.group(3)
    try:
        when = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    return when.timestamp()


def _prop(props, code):
    """A detail property value by type code, with a name fallback; None when absent."""
    if not isinstance(props, list):
        return None
    for p in props:
        if isinstance(p, dict) and _int(p.get("type")) == code:
            return p.get("value")
    names = _PROP_NAMES.get(code, ())
    for p in props:
        if isinstance(p, dict) and re.sub(r"[^a-z]", "", str(p.get("name") or "").lower()) in names:
            log_once(f"prop-name-{code}", "Mobile Link property %s found by name only", code)
            return p.get("value")
    return None


@dataclass(frozen=True)
class Details:
    """One parsed details read. A missing or unreadable field is None, never a default."""

    apparatus_id: int
    name: str | None = None
    serial: str | None = None
    model: str | None = None
    panel_id: str | None = None
    status: int | None = None
    status_label: str | None = None
    status_text: str | None = None
    alarm_label: str | None = None
    is_connected: bool | None = None
    is_connecting: bool | None = None
    show_warning: bool | None = None
    maintenance: bool | None = None
    last_seen: float | None = None
    battery_v: float | None = None
    run_hours: float | None = None
    protection_hours: float | None = None
    exercise_set_minutes: float | None = None
    link: str | None = None
    subscription: str | None = None


LINKS = ("eth", "wifi", "lte", "cdma")


def parse_details(raw, apparatus_id=None):
    """A :class:`Details` from a details payload; None when it isn't one."""
    if not isinstance(raw, dict):
        return None
    aid = _int(raw.get("apparatusId"))
    if aid is None:
        aid = _int(apparatus_id)
    if aid is None:
        return None
    props = raw.get("properties")
    status = _int(raw.get("apparatusStatus"))
    if status is not None and not 0 <= status <= 8:
        log_once(f"status-{status}", "Mobile Link status code %s is unknown; treated as unknown", status)
        status = None
    link = raw.get("deviceType")
    if link is not None and link not in LINKS:
        log_once(f"link-{link}", "Mobile Link link type is unknown; reported as null")
        link = None
    sub = raw.get("subscription")
    plan = None
    if isinstance(sub, dict):
        if sub.get("isDunning") is True:
            plan = "dunning"
        elif _int(sub.get("type")) == FREE_SUBSCRIPTION_TYPE:
            plan = "basic"
        elif _int(sub.get("type")) is not None:
            plan = "premium"
    alarm = _text(raw.get("alarmEcodeLabel")) or _text(raw.get("eCodeLabel"))
    return Details(
        apparatus_id=aid, name=_text(raw.get("name"), 80), serial=_text(raw.get("serialNumber"), 64),
        model=_text(raw.get("modelNumber"), 64), panel_id=_text(str(raw["panelId"]) if raw.get("panelId")
                                                                 is not None else None, 16),
        status=status, status_label=_text(raw.get("statusLabel")), status_text=_text(raw.get("statusText")),
        alarm_label=alarm, is_connected=_bool(raw.get("isConnected")),
        is_connecting=_bool(raw.get("isConnecting")), show_warning=_bool(raw.get("showWarning")),
        maintenance=_bool(raw.get("hasMaintenanceAlert")), last_seen=parse_time(raw.get("lastSeen")),
        battery_v=_num(_prop(props, PROP_BATTERY_V)), run_hours=_num(_prop(props, PROP_RUN_HOURS)),
        protection_hours=_num(_prop(props, PROP_PROTECTION_HOURS)),
        exercise_set_minutes=_num(_prop(props, PROP_EXERCISE_MINUTES)), link=link, subscription=plan)


@dataclass(frozen=True)
class Apparatus:
    apparatus_id: int
    name: str | None
    serial: str | None
    model: str | None


def parse_list(raw):
    """The generators on the account (type 0), in a stable order."""
    out = []
    for item in raw if isinstance(raw, list) else ():
        if not isinstance(item, dict) or _int(item.get("type")) != GENERATOR_TYPE:
            continue
        aid = _int(item.get("apparatusId"))
        if aid is None:
            continue
        out.append(Apparatus(aid, _text(item.get("name"), 80), _text(item.get("serialNumber"), 64),
                             _text(item.get("modelNumber"), 64)))
    return sorted(out, key=lambda a: a.apparatus_id)


@dataclass(frozen=True)
class HistoryEntry:
    at: float
    status: int | None
    message: str | None


@dataclass(frozen=True)
class HistoryPage:
    """One validated ``statusHistory`` page: its entries (newest first) and how many items it held."""

    entries: tuple
    count: int


def known_status(value):
    """Mobile Link's status code when it has a meaning (1-8), else None.

    The one place every unknown form is folded: a missing or non-integer value, Mobile Link's own
    0 "Unknown", and any code it hasn't used before. Exercise evidence (details reads and history
    rows alike) goes through this, so an unknown status can never count as a known one.
    """
    v = _int(value)
    return v if v is not None and 1 <= v <= 8 else None


def parse_history_page(raw):
    """A :class:`HistoryPage` from ``{"statusHistory": [{type, message, eventOccurred}, ...]}``, else None.

    That envelope is the only one the web app reads (``resp.data.statusHistory``). Anything else -
    no envelope, another key, a non-list, an item that isn't an object or has no readable time - is
    None: the caller must treat it as a failed page, never as an empty (complete) one.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("statusHistory"), list):
        return None
    out = []
    for item in raw["statusHistory"]:
        if not isinstance(item, dict):
            return None
        at = parse_time(item.get("eventOccurred"))
        if at is None:
            return None
        out.append(HistoryEntry(at, known_status(item.get("type")), _text(item.get("message"))))
    return HistoryPage(tuple(sorted(out, key=lambda e: e.at, reverse=True)), len(raw["statusHistory"]))


def parse_history(raw):
    """History entries, newest first; [] for a page that isn't a valid ``statusHistory`` page."""
    page = parse_history_page(raw)
    return list(page.entries) if page is not None else []


@dataclass(frozen=True)
class Schedule:
    is_set: bool
    interval: int | None = None  # 0 weekly, 1 bi-weekly, 2 monthly
    day: int | None = None       # weekly: 0-6 Sunday-Saturday; monthly: 1-28
    # "HH:MM" on the controller's clock, i.e. site wall time. The vendor calls the field ``timeUtc``,
    # but it isn't UTC: Sun Peaks reads "12:02" and its exercises start at 19:02 UTC (12:02 MST).
    wall_time: str | None = None
    extra: dict = field(default_factory=dict)


def parse_schedule(raw):
    """A :class:`Schedule`, or None when the payload isn't a valid schedule read."""
    if not isinstance(raw, dict) or not isinstance(raw.get("scheduleIsSet"), bool):
        return None
    if not raw["scheduleIsSet"]:
        return Schedule(False)
    interval, day = _int(raw.get("interval")), _int(raw.get("day"))
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)(:[0-5]\d)?", str(raw.get("timeUtc") or "").strip())
    if interval not in (0, 1, 2) or day is None or not m:
        return None
    if (interval in (0, 1) and not 0 <= day <= 6) or (interval == 2 and not 1 <= day <= 28):
        return None
    return Schedule(True, interval, day, f"{m.group(1)}:{m.group(2)}")


# -- log redaction --------------------------------------------------------------------------------

_PATTERNS = (
    (re.compile(r"(?i)(bearer|dpop)\s+[A-Za-z0-9._~+/=-]+"), r"\1 [redacted]"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"), "[jwt]"),
    (re.compile(r"(?i)\b(code|state|code_verifier|refresh_token|access_token|password|session)=([^&\s]+)"),
     r"\1=[redacted]"),
    (re.compile(r"-----BEGIN [A-Z ]+-----.*?-----END [A-Z ]+-----", re.S), "[pem]"),
)


class Redact(logging.Filter):
    """Masks known secret values and token-shaped text in every record of the ``generac`` loggers."""

    def __init__(self):
        super().__init__()
        self.values = set()

    def add(self, *values):
        for v in values:
            if isinstance(v, str) and len(v) >= 4:
                self.values.add(v)

    def scrub(self, text):
        for v in sorted(self.values, key=len, reverse=True):
            text = text.replace(v, "[redacted]")
        for pattern, repl in _PATTERNS:
            text = pattern.sub(repl, text)
        return text

    def filter(self, record):
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - a broken record is still logged, without args
            msg = str(record.msg)
        record.msg, record.args = self.scrub(msg), ()
        if record.exc_info and record.exc_info[1] is not None:
            # Tracebacks may hold locals' reprs in some formatters: keep only the class.
            record.exc_text = type(record.exc_info[1]).__name__
            record.exc_info = None
        return True


redact = Redact()
