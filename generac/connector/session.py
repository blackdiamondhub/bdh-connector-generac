"""The Auth0 session, bound to the configured account (plan §6).

One :class:`AuthGate` per process serialises every sign-in and refresh, keeps
the throttles and blocks across restarts (``auth_state.json``, no secrets)
and holds the vault records:

- ``session``: ``{v, refresh_token, dpop_key_pem, login_at, refreshed_at, gen, cred_mac, cred_salt, epoch}``,
  written with one ``secrets.set`` so the token, key and login time stay consistent;
- ``auth_block``: ``{reason, at, cred_mac, salt, noted}`` after a definitive sign-in failure.

``cred_mac`` is HMAC-SHA256(salt, email, password) and lives only in the vault.
Every pass starts with :meth:`AuthGate.check`, before any Generac I/O: a
session whose ``cred_mac`` doesn't match the saved email and password is
dropped (fenced), never used. A vault error means no I/O that pass; it is
never taken as "no session".
"""

import hashlib
import hmac
import json
import logging
import secrets as _random
import threading
import time

from . import client

log = logging.getLogger(__name__)

APP = "generac"
SESSION = "session"
AUTH_BLOCK = "auth_block"
PASSWORD = "password"

REFRESH_EARLY_S = 120
REFRESH_MIN_GAP_S = 60
LOGIN_BACKOFF_S = (15 * 60, 30 * 60, 60 * 60, 6 * 3600)
BLOCK_HOLD_S = 24 * 3600
SESSION_MAX_AGE_S = 85 * 86400
NO_HEADER_BACKOFF_S = (10 * 60, 20 * 60, 30 * 60)

REASONS = {client.InvalidCredentials: "refused", client.MfaRequired: "mfa", client.Blocked: "blocked",
           client.UnexpectedAuthFlow: "unexpected"}
#: Blocks the hub retries by itself after BLOCK_HOLD_S (or Auth0's Retry-After, if later). The others
#: (a refused password, a verification code) wait for the email or password in Settings to change.
TIMED_BLOCKS = ("blocked", "unexpected")


class VaultError(Exception):
    """The vault (or the saved settings) couldn't be read: do nothing this pass."""


class NeedsLogin(client.GeneracError):
    """No usable session right now (a sign-in is due, throttled or blocked)."""


class Vault:
    """The app's secrets, with backend failures raised as :class:`VaultError` (absent is None)."""

    def __init__(self, secrets_module=None, settings_reader=None):
        if secrets_module is None:
            from bdh_sdk import secrets as secrets_module
        self.secrets = secrets_module
        self._settings = settings_reader

    def get(self, name):
        try:
            value = self.secrets.get(name, app=APP)
        except Exception as exc:  # noqa: BLE001 - anything but "absent" is a vault failure
            raise VaultError(type(exc).__name__) from None
        return value or None

    def set(self, name, value):
        self.secrets.set(name, value, app=APP)

    def delete(self, name):
        self.secrets.delete(name, app=APP)

    def email(self):
        """The saved email, asked of the hub now: a cached value could belong to the previous account."""
        try:
            if self._settings is not None:
                value = self._settings("email")
            else:
                from bdh_sdk import settings as sdk_settings

                with sdk_settings.strict():
                    value = sdk_settings.app_setting(APP, "email", "")
        except Exception as exc:  # noqa: BLE001 - includes SettingsUnavailable: no I/O this pass
            raise VaultError(type(exc).__name__) from None
        return (value or "").strip() or None


def cred_mac(salt, email, password):
    msg = (email.strip().lower() + "\x00" + password).encode("utf-8")
    return hmac.new(bytes.fromhex(salt), msg, hashlib.sha256).hexdigest()


def _load_json(raw):
    try:
        doc = json.loads(raw) if raw else None
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


class Check:
    """What :meth:`AuthGate.check` found: ``status`` is ``ok``, ``absent``, ``vault_error``, ``blocked`` or ``wait``."""

    def __init__(self, status, epoch=None, fenced=False):
        self.status = status
        self.epoch = epoch
        self.fenced = fenced

    def __repr__(self):
        return f"Check({self.status!r}, fenced={self.fenced})"


class AuthGate:
    """Every refresh and sign-in, serialised and throttled; also the Mobile Link ``Retry-After`` gate."""

    def __init__(self, vault, transport, state_file, clock=time.time):
        self.vault = vault
        self.transport = transport
        self.file = state_file
        self.clock = clock
        self.lock = threading.RLock()
        self.state = state_file.load() or {}
        self.session = None  # the vault record in use (dict)
        self.key = None  # DPoPKey
        self.tokens = None  # client.Tokens
        self.block = None  # the vault auth_block record matching the current credentials, or None
        self.creds = None  # (email, password) checked this pass
        self.unsaved = None  # a session record not yet written to the vault
        self.last_check = None
        self.login_note = None  # (reason, cred_mac, retry_at) when a sign-in note is due

    # -- persisted throttle state ------------------------------------------------------------------

    def _save(self):
        try:
            self.file.save(self.state)
        except OSError as exc:
            log.warning("auth state not saved: %s", type(exc).__name__)

    def _new_epoch(self):
        """The account changed or was removed: queued notes and readings of the old one are fenced."""
        if self.state.pop("epoch", None) is not None:
            self._save()

    @property
    def epoch(self):
        return self.state.get("epoch")

    def ml_wait(self, now=None):
        """Seconds before any Mobile Link request may go out (a Retry-After or a no-header backoff)."""
        now = self.clock() if now is None else now
        return max(0.0, float(self.state.get("ml_not_before", 0)) - now)

    def rate_limited(self, retry_after, now=None):
        now = self.clock() if now is None else now
        with self.lock:
            if retry_after is not None:
                wait = retry_after
                self.state["ml_backoff_i"] = 0
            else:
                i = int(self.state.get("ml_backoff_i", 0))
                wait = NO_HEADER_BACKOFF_S[min(i, len(NO_HEADER_BACKOFF_S) - 1)]
                self.state["ml_backoff_i"] = i + 1
            self.state["ml_not_before"] = max(float(self.state.get("ml_not_before", 0)), now + wait)
            self.state["last_429_at"] = now
            self._save()

    def ml_ok(self):
        """Mobile Link answered: its backoff and the sign-in failure count start over."""
        if self.state.get("ml_backoff_i") or self.state.get("login_failures"):
            with self.lock:
                self.state["ml_backoff_i"] = 0
                self.state["login_failures"] = 0
                self._save()

    # -- the per-pass check -------------------------------------------------------------------------

    def _drop(self, why):
        if self.session is not None or self.tokens is not None:
            log.info("Mobile Link sign-in dropped (%s)", why)
        self.session = None
        self.key = None
        self.tokens = None
        self.unsaved = None

    def check(self, now=None):
        """Bind the session to the saved account; before any Generac I/O. Returns a :class:`Check`."""
        now = self.clock() if now is None else now
        with self.lock:
            try:
                email = self.vault.email()
                password = self.vault.get(PASSWORD)
                raw_session = self.vault.get(SESSION)
                raw_block = self.vault.get(AUTH_BLOCK)
            except VaultError as exc:
                log.info("vault unavailable (%s); no Mobile Link I/O this pass", exc)
                self.last_check = Check("vault_error")
                return self.last_check
            fenced = False
            if not email or not password:
                fenced = self._fence(raw_session, "credentials removed")
                self._new_epoch()
                self.creds = None
                self.block = None
                self.last_check = Check("absent", fenced=fenced)
                return self.last_check
            self.creds = (email, password)
            stored = _load_json(raw_session)
            if self.unsaved is not None:
                stored = self.unsaved
            if stored is not None and stored.get("cred_mac") != _mac(stored.get("cred_salt"), email, password):
                fenced = self._fence(raw_session or "x", "the saved account changed")
                self._new_epoch()
                stored = None
            elif stored is None and (self.session is not None or raw_session):
                fenced = self._fence(raw_session, "no usable session")
            if stored is not None:
                if self.session is None or self.session.get("epoch") != stored.get("epoch") or \
                        self.session.get("gen", 0) < stored.get("gen", 0):
                    try:
                        self.key = client.DPoPKey.from_pem(stored["dpop_key_pem"])
                    except (KeyError, TypeError, ValueError):
                        log.warning("the saved session can't be read; signing in again")
                        fenced = self._fence(raw_session, "unreadable session") or fenced
                        stored = None
                    else:
                        self.session = stored
                        self.tokens = None
                        if not self.state.get("epoch") and stored.get("epoch"):
                            self.state["epoch"] = stored["epoch"]
                            self._save()
            block = _load_json(raw_block)
            if block is not None and block.get("cred_mac") != _mac(block.get("salt"), email, password):
                block = None  # re-entered credentials release the block
            self.block = block
            if self.session is not None:
                self.last_check = Check("ok", self.epoch, fenced)
                return self.last_check
            if self._blocked(now):
                self.last_check = Check("blocked", fenced=fenced)
                return self.last_check
            if now < max(float(self.state.get("next_login_at", 0)), self.auth_wait_until()):
                self.last_check = Check("wait", fenced=fenced)
                return self.last_check
            self.last_check = Check("login_due", fenced=fenced)
            return self.last_check

    def _fence(self, raw_session, why):
        """Drop the in-memory tokens and the vault session; True when something was dropped."""
        had = self.session is not None or self.tokens is not None or bool(raw_session)
        self._drop(why)
        if raw_session:
            try:
                self.vault.delete(SESSION)
            except Exception as exc:  # noqa: BLE001 - retried next pass; the session is never used meanwhile
                log.warning("old session not deleted yet: %s", type(exc).__name__)
        return had

    def _blocked(self, now):
        b = self.block
        if not b:
            return False
        if b.get("reason") in TIMED_BLOCKS:
            return now < self.block_until()
        return True

    def block_until(self):
        """When a timed block (Auth0 throttling, an unexpected page) ends; 0 without one."""
        b = self.block
        if not b or b.get("reason") not in TIMED_BLOCKS:
            return 0.0
        return max(float(b.get("at", 0)) + BLOCK_HOLD_S, self.auth_wait_until())

    def auth_wait_until(self):
        """Auth0's own ``Retry-After``, kept across restarts: no Auth0 request of any kind before it."""
        return float(self.state.get("auth_not_before", 0))

    def auth0_throttled(self, retry_after, now):
        if retry_after is None:
            return
        self.state["auth_not_before"] = max(self.auth_wait_until(), now + float(retry_after))
        self._save()

    # -- login --------------------------------------------------------------------------------------

    def login(self, now=None):
        """One throttled password sign-in. True when a new session is in use."""
        now = self.clock() if now is None else now
        with self.lock:
            if self.creds is None or self._blocked(now) or \
                    now < max(float(self.state.get("next_login_at", 0)), self.auth_wait_until()):
                return False
            email, password = self.creds
            key = client.DPoPKey.generate()
            failures = int(self.state.get("login_failures", 0))
            self.state["next_login_at"] = now + LOGIN_BACKOFF_S[min(failures, len(LOGIN_BACKOFF_S) - 1)]
            self.state["last_login_attempt"] = now
            self._save()
            try:
                tokens = client.login(self.transport, email, password, key, now=now)
            except client.DEFINITIVE_AUTH as exc:
                if isinstance(exc, client.Blocked):
                    self.auth0_throttled(exc.retry_after, now)
                self._blocked_by(REASONS[type(exc)], email, password, now)
                return False
            except client.GeneracError as exc:
                self.state["login_failures"] = failures + 1
                self._save()
                # str(exc) is the class name, the HTTP status and a fixed detail word (never vendor
                # text or a secret), e.g. "ForbiddenRequest cookie step".
                log.warning("Mobile Link sign-in failed: %s", exc)
                return False
            salt = _random.token_hex(16)
            epoch = self.state.get("epoch") or _random.token_hex(16)
            self.state["epoch"] = epoch
            record = {"v": 1, "refresh_token": tokens.refresh_token, "dpop_key_pem": key.to_pem(),
                      "login_at": now, "refreshed_at": now, "gen": 1, "cred_salt": salt,
                      "cred_mac": cred_mac(salt, email, password), "epoch": epoch}
            self.session, self.key, self.tokens = record, key, tokens
            # login_failures resets only when Mobile Link accepts a token (ml_ok): a sign-in whose tokens
            # are refused straight away must keep growing the backoff, not reset it.
            self.state["next_login_at"] = now + LOGIN_BACKOFF_S[0]
            self.state.pop("session_unsaved", None)
            self._write_session(record)
            # The epoch and the backoff must survive a restart even when the session is only in memory
            # (sample mode's vault): otherwise a restart looks like an account change and drops the binding.
            self._save()
            if self.block is not None or self.state.get("blocked_reason"):
                self._clear_block()  # also a stale block left by credentials that were since replaced
            log.info("signed in to Mobile Link")
            return True

    def _blocked_by(self, reason, email, password, now):
        old = self.block
        salt = old.get("salt") if old else _random.token_hex(16)
        mac = cred_mac(salt, email, password)
        same = bool(old) and old.get("cred_mac") == mac
        block = {"reason": reason, "at": now, "cred_mac": mac, "salt": salt,
                 "noted": bool(same and old.get("noted"))}
        self.block = block
        try:
            self.vault.set(AUTH_BLOCK, json.dumps(block))
        except Exception as exc:  # noqa: BLE001
            log.warning("sign-in block not saved: %s", type(exc).__name__)
        self.state["blocked_reason"] = reason
        self._save()
        log.warning("Mobile Link refused the sign-in (%s); no more attempts until it changes", reason)

    def _clear_block(self):
        self.block = None
        self.state.pop("blocked_reason", None)
        self._save()
        try:
            self.vault.delete(AUTH_BLOCK)
        except Exception as exc:  # noqa: BLE001
            log.warning("sign-in block not cleared yet: %s", type(exc).__name__)

    def signin_problem(self):
        """``(reason, retry_at)`` while a sign-in block applies to the saved credentials, else None."""
        b = self.block
        if not b or self.session is not None:
            return None
        return b.get("reason"), (self.block_until() or None)

    def note_due(self):
        """``(reason, key_suffix, retry_at)`` when the one-time sign-in note hasn't been sent for this block."""
        b = self.block
        if not b or b.get("noted") or self.session is not None:
            return None
        return b.get("reason"), b.get("cred_mac", "")[:12], (self.block_until() or None)

    def mark_noted(self):
        if self.block:
            self.block["noted"] = True
            try:
                self.vault.set(AUTH_BLOCK, json.dumps(self.block))
            except Exception as exc:  # noqa: BLE001 - a later pass may send it again; accepted
                log.warning("sign-in note marker not saved: %s", type(exc).__name__)

    # -- tokens -------------------------------------------------------------------------------------

    def _write_session(self, record):
        try:
            self.vault.set(SESSION, json.dumps(record, separators=(",", ":")))
        except Exception as exc:  # noqa: BLE001 - kept in memory; written again every pass
            self.unsaved = record
            self.state["session_unsaved"] = True
            self._save()
            log.warning("session not saved yet: %s", type(exc).__name__)
        else:
            self.unsaved = None
            if self.state.pop("session_unsaved", None):
                self._save()

    def flush(self):
        """Retry writing a session the vault didn't take."""
        with self.lock:
            if self.unsaved is not None:
                self._write_session(self.unsaved)

    def access_token(self):
        """A valid access token, refreshing once if needed; :class:`NeedsLogin` when there's no session."""
        with self.lock:
            now = self.clock()
            if self.session is None or self.key is None:
                raise NeedsLogin(detail="no session")
            if self.tokens is not None and self.tokens.expires_at - REFRESH_EARLY_S > now:
                return self.tokens.access_token
            if now < float(self.state.get("refresh_not_before", 0)) or now < self.auth_wait_until():
                raise client.Unavailable(detail="refresh throttled")
            self.state["refresh_not_before"] = now + REFRESH_MIN_GAP_S
            try:
                tokens = client.refresh(self.transport, self.session["refresh_token"], self.key,
                                        nonce=self.tokens.nonce if self.tokens else None, now=now)
            except client.InvalidGrant:
                log.warning("Mobile Link ended the session; signing in again")
                self.state["refresh_not_before"] = 0
                self._end_session(now, "refresh refused")
                raise NeedsLogin(detail="invalid grant") from None
            except client.RateLimited as exc:
                self.auth0_throttled(exc.retry_after, now)
                self.rate_limited(exc.retry_after, now)
                raise
            self.state["refresh_not_before"] = 0
            self.tokens = tokens
            if tokens.refresh_token:
                record = dict(self.session, refresh_token=tokens.refresh_token, refreshed_at=now,
                              gen=int(self.session.get("gen", 1)) + 1)
                self.session = record
                self._write_session(record)
            if self.block is not None:
                self._clear_block()
            return tokens.access_token

    def unauthorized(self, token):
        """A 401 with ``token``: the next :meth:`access_token` refreshes (once for concurrent callers)."""
        with self.lock:
            if self.tokens is not None and self.tokens.access_token == token:
                self.tokens = None
                self.state["refresh_not_before"] = 0

    def rejected(self, now=None):
        """Mobile Link refused a freshly refreshed token: sign in again, with a growing backoff.

        A session younger than an hour counts as a failed sign-in, so an account Mobile
        Link keeps refusing is retried at 15 min, 30 min, 1 h, then every 6 h - never a loop.
        """
        now = self.clock() if now is None else now
        with self.lock:
            self._end_session(now, "Mobile Link refused the token")

    def _end_session(self, now, why):
        """Drop the session. One under an hour old counts as a failed sign-in (growing backoff)."""
        young = self.session is not None and now - float(self.session.get("login_at", 0)) < 3600
        self._fence(True, why)
        if young:
            failures = int(self.state.get("login_failures", 0)) + 1
            self.state["login_failures"] = failures
            wait = LOGIN_BACKOFF_S[min(failures, len(LOGIN_BACKOFF_S) - 1)]
            self.state["next_login_at"] = max(float(self.state.get("next_login_at", 0)), now + wait)
        self._save()

    def relogin_due(self, now, local_hour):
        """A planned sign-in for a session >= 85 days old, only 03:00-05:00 site time."""
        s = self.session
        return bool(s) and now - float(s.get("login_at", now)) >= SESSION_MAX_AGE_S and 3 <= local_hour < 5

    def planned_relogin(self, now):
        with self.lock:
            self._drop("planned sign-in")
            return self.login(now)


def _mac(salt, email, password):
    try:
        return cred_mac(salt, email, password)
    except (TypeError, ValueError):
        return None
