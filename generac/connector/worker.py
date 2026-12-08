"""The connector's background loop (plan §3–§6).

One :class:`Connector` per process. :meth:`Connector.pass_once` does one pass
and returns how long to wait before the next; every step is guarded, so no
error from the vendor, the hub, the vault or our own code ends the loop
(the loop-guard lesson). The clock, the vendor transport, the vault and the
phone sender are injectable, so tests drive whole days on a fake clock.

A pass:

1. read the settings and bind the session to the saved account (no I/O on a vault error);
2. sign in when due (throttled), or note why it can't;
3. find the generator (list every 12 h), propose it, and read its details;
4. from a valid read: report values, decide signals, track runs and exercises, queue notes;
5. read history (hourly) and the exercise schedule (6-hourly) when there's time;
6. send queued notes, save the state.
"""

import datetime as dt
import logging
import os
import threading
import time
import traceback
from pathlib import Path

from bdh_sdk import appliances as ap

from . import client, contract, notes, reads, session, signals
from . import copy as words
from .exercise import Exercise
from .store import JsonFile, data_dir

log = logging.getLogger(__name__)
log.addFilter(client.redact)
logging.getLogger("generac").addFilter(client.redact)

APP_ID = "generac"
STATE_VERSION = 1

DETAILS_S = 300
HOT_S = 60
RUNNING_S = 120
WIDE_S = 540  # for 24 h after a 429
WIDE_FOR_S = 24 * 3600
RETRY_S = (30, 60, 120)
HISTORY_S = 3600
SCHEDULE_S = 6 * 3600
LIST_S = 12 * 3600
REGISTER_S = 600
DISABLE_S = 24 * 3600
HISTORY_PAGE = 20
HISTORY_PAGES = 10
BUDGET_MARGIN_S = 30
NOTE_RUN_AFTER_S = 5 * 60
VAULT_RETRY_S = 60
IDLE_S = 300


def _bool(v, default):
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return default


def read_settings(get=None):
    """The app settings with the plan defaults; a store error raises (the caller keeps the last ones)."""
    if get is None:
        from bdh_sdk.settings import app_setting

        def get(key, default):
            return app_setting(APP_ID, key, default)
    d = contract.DEFAULTS
    out = {}
    for key in ("email", "low_battery_v", "not_heard_h", "exercise_mode", "exercise_schedule", "vendor"):
        v = get(key, d[key])
        out[key] = v if isinstance(v, str) else d[key]
    for key in ("confirm_exercise", "confirm_power_out", "confirm_power_back"):
        out[key] = _bool(get(key, d[key]), d[key])
    try:
        out["low_battery_v"] = float(out["low_battery_v"])
    except ValueError:
        out["low_battery_v"] = float(d["low_battery_v"])
    try:
        out["not_heard_h"] = int(out["not_heard_h"])
    except ValueError:
        out["not_heard_h"] = int(d["not_heard_h"])
    return out


def _site_tz():
    try:
        from bdh_sdk import location

        return location.tzinfo()
    except Exception:  # noqa: BLE001 - formatting falls back to UTC
        return dt.timezone.utc


class Connector:
    def __init__(self, *, clock=time.time, vault=None, deliver=None, data=None, settings=None, tz=None,
                 send=None, durable=True):
        self.clock = clock
        self.tz = tz
        self._settings_get = settings
        self.settings = dict(contract.DEFAULTS, low_battery_v=12.2, not_heard_h=48)
        data = Path(data) if data is not None else data_dir()
        self.state_file = JsonFile(data / "state.json", STATE_VERSION, durable)
        self.auth_file = JsonFile(data / "auth_state.json", STATE_VERSION, durable)
        self.deliver = deliver
        self._vault = vault
        self.send = send
        self._ex = None
        self._tracebacks = set()
        self._ex_sig = None
        self.last_details = None
        self.state = self._load()
        self._build_vendor(self._vault)
        self.key = None
        self.next_register = 0.0
        self.fails = 0
        self.process_first_read = None
        self.prev_read = None  # (t, status) of the previous valid read

    # -- setup -------------------------------------------------------------------------------------

    def _load(self):
        st = self.state_file.load()
        if st is None:
            if self.state_file.corrupt:
                log.warning("state was unreadable; starting from a fresh baseline (no backfilled notes)")
            st = {}
        for k in ("signals", "exercise", "notes", "run", "disabled", "accepted", "due"):
            st.setdefault(k, {})
        return st

    def _build_vendor(self, vault):
        vendor = self.settings.get("vendor", "mobilelink")
        deliver = self.deliver
        if vendor == "sample" and deliver is None:
            from . import fake

            self.cloud = fake.FakeCloud(self.clock, sample=True)
            deliver = self.cloud.deliver
            vault = fake.MemoryVault()
        self.vendor_kind = vendor
        self.ml = client.MobileLinkTransport(deliver)
        self.auth = client.AuthTransport(deliver)
        self.gate = session.AuthGate(vault or session.Vault(), self.auth, self.auth_file, self.clock)
        self.api = client.MobileLinkApi(self.ml, self.gate)

    def save(self):
        try:
            self.state_file.save(self.state)
        except OSError as exc:
            log.warning("state not saved: %s", type(exc).__name__)

    def tzinfo(self):
        return self.tz or _site_tz()

    @property
    def monitor(self):
        return signals.Monitor(self.state["signals"])

    @property
    def exercise(self):
        s = self.settings
        sig = (s["exercise_mode"], s["exercise_schedule"], id(self.state["exercise"]))
        if self._ex is None or self._ex_sig != sig:
            self._ex = Exercise(self.state["exercise"], s["exercise_mode"], s["exercise_schedule"])
            self._ex_sig = sig
        return self._ex

    @property
    def outbox(self):
        return notes.Outbox(self.state["notes"], self.send)

    # -- the pass ----------------------------------------------------------------------------------

    def pass_once(self):
        """One pass; seconds until the next. Never raises."""
        now = self.clock()
        wait = IDLE_S
        for name in ("settings", "main", "notes", "save"):
            try:
                result = getattr(self, f"_step_{name}")(now)
            except Exception as exc:  # noqa: BLE001 - the loop-guard: log and carry on
                self._failed(name, exc)
                result = None
            if name in ("settings", "main") and result is not None:
                wait = result
        return max(1.0, float(wait))

    def _failed(self, name, exc):
        """A step failed: the traceback once per (step, error type), then one line."""
        sig = (name, type(exc).__name__)
        if sig in self._tracebacks:
            log.warning("%s failed: %s", name, type(exc).__name__)
        else:
            self._tracebacks.add(sig)
            # Frames only (file:line function): no messages or values, so nothing secret can reach the log.
            frames = " <- ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}"
                                 for f in reversed(traceback.extract_tb(exc.__traceback__)))
            log.warning("%s failed: %s at %s", name, type(exc).__name__, frames)

    def _step_settings(self, now):
        old_vendor = self.settings.get("vendor")
        try:
            fresh = read_settings(self._settings_get)
        except Exception as exc:  # noqa: BLE001 - keep the last good settings
            log.info("settings not read (%s); using the last ones", type(exc).__name__)
            return None
        self.settings.update(fresh)
        if fresh["vendor"] != old_vendor and self.deliver is None:
            self._build_vendor(self._vault)
        return None

    def _step_main(self, now):
        chk = self.gate.check(now)
        epoch = self.gate.epoch
        if chk.fenced or (self.state.get("epoch") and epoch != self.state.get("epoch")):
            self._new_epoch(epoch)
        if chk.status == "vault_error":
            return VAULT_RETRY_S
        if chk.status == "absent":
            log.info("no Mobile Link email and password saved yet")
            return IDLE_S
        if chk.status in ("blocked", "wait"):
            self._signin_problem(now)
            return IDLE_S if chk.status == "blocked" else max(5.0, min(IDLE_S, self._login_wait(now)))
        if chk.status == "login_due":
            if not self.gate.login(now):
                self._signin_problem(now)
                return IDLE_S
            if self.state.get("epoch") != self.gate.epoch:
                self._new_epoch(self.gate.epoch)
        self.gate.flush()
        wait = self.gate.ml_wait(now)
        if wait > 0:
            return min(wait, IDLE_S)
        if self.gate.relogin_due(now, self._local_hour(now)):
            self.gate.planned_relogin(now)
        return self._read(now)

    def _login_wait(self, now):
        return float(self.gate.state.get("next_login_at", 0)) - now

    def _local_hour(self, now):
        return dt.datetime.fromtimestamp(now, dt.timezone.utc).astimezone(self.tzinfo()).hour

    def _new_epoch(self, epoch):
        if self.state.get("epoch") == epoch:
            return
        log.info("new account binding: earlier notes are dropped and readings start afresh")
        self.state["epoch"] = epoch
        self.state["first_good_read_at"] = None
        self.state["run"] = {}
        self.state.pop("last_status", None)
        self.outbox.fence(epoch)

    def _signin_problem(self, now):
        """The one-time sign-in note, and login_expired on the appliance while it applies."""
        due = self.gate.note_due()
        if due:
            reason, _, retry = due
            title, body = words.note_signin(reason, retry, self.tzinfo(), now)
            try:
                ok = (self.send or _phone)(title, body, key=f"signin:{due[1]}", priority="default", app=APP_ID)
            except Exception as exc:  # noqa: BLE001
                log.warning("sign-in note not sent: %s", type(exc).__name__)
                ok = False
            if ok:
                self.gate.mark_noted()
        problem = self.gate.signin_problem()
        if problem and self.key:
            reason, retry = problem
            sig = signals.make("login_expired", ap.CHECK, words.login_text(reason, retry, self.tzinfo(), now),
                               words.GUEST_QUIET, words.HOWTO_SIGNIN)
            self._send_signals({"login_expired": sig})

    # -- vendor reads ------------------------------------------------------------------------------

    def _call(self, name, fn, now):
        """A Mobile Link call; (ok, value). Rate limits, 401s and refusals are handled here."""
        try:
            value = fn()
        except client.RateLimited as exc:
            self.gate.rate_limited(exc.retry_after, now)
            log.warning("Mobile Link asked the hub to slow down (%s)", name)
            return False, "rate"
        except session.NeedsLogin:
            return False, "login"
        except client.NotAuthorized:
            self.gate.rejected(now)
            return False, "login"
        except client.EndpointRefused as exc:
            return False, f"refused{exc.status}"
        except client.ForbiddenRequest as exc:
            log.error("request blocked by the transport guard (%s): %s", name, exc.detail)
            return False, "forbidden"
        except client.GeneracError as exc:
            log.info("Mobile Link %s failed: %s", name, exc)
            return False, "error"
        self.gate.ml_ok()
        return True, value

    def _apparatus(self, now):
        due = self.state["due"]
        if self.state.get("apparatus") and now < due.get("list", 0):
            return self.state["apparatus"]
        ok, raw = self._call("list", self.api.apparatus_list, now)
        if not ok:
            return self.state.get("apparatus") if raw != "login" else None
        found = client.parse_list(raw)
        due["list"] = now + LIST_S
        if not found:
            log.warning("no generator on this Mobile Link account")
            self.state["apparatus"] = None
            return None
        if len(found) > 1:
            client.log_once("many", "%s generators on the account; reporting the first", len(found))
        a = found[0]
        self.state["apparatus"] = {"id": a.apparatus_id, "name": a.name}
        return self.state["apparatus"]

    def _register(self, now, d, app):
        if self.key and now < self.next_register:
            return self.key
        name = (app.get("name") or d.name or "Generator")[:80]
        reg = ap.register(str(d.apparatus_id), contract.BASE, name, identity=reads.identity(d), extends=contract.ID)
        self.next_register = now + (REGISTER_S if reg.status == "connected" else 60)
        self.key = reg.key if reg.status == "connected" else None
        if reg.status == "refused" and reg.reason != "hub_unreachable":
            client.log_once(f"reg-{reg.reason}", "the hub refused the generator: %s", reg.reason)
        return self.key

    def _cadence(self, now, d=None):
        s = self.exercise
        if s.hot(now):
            base = HOT_S
        elif d is not None and d.status in (2, 3):
            base = RUNNING_S
        else:
            base = DETAILS_S
        last_429 = self.gate.state.get("last_429_at")
        if last_429 and now - float(last_429) < WIDE_FOR_S and base == DETAILS_S:
            base = WIDE_S
        return base

    def _read(self, now):
        app = self._apparatus(now)
        if not app:
            return IDLE_S
        ok, raw = self._call("details", lambda: self.api.details(app["id"]), now)
        if not ok:
            if raw.startswith("refused"):
                self.state["due"]["list"] = 0  # the generator may have moved; list again
            if raw == "rate":
                return max(self.gate.ml_wait(self.clock()), 1)
            self.fails += 1
            return RETRY_S[min(self.fails - 1, len(RETRY_S) - 1)] if self.fails <= len(RETRY_S) else self._cadence(now)
        d = client.parse_details(raw, app["id"])
        if d is None or reads.online_of(d) is None:
            client.log_once("bad-details", "Mobile Link sent a details answer the hub can't read")
            self.fails += 1
            return RETRY_S[min(self.fails - 1, len(RETRY_S) - 1)]
        self.fails = 0
        self._good_read(now, d, app)
        self._optional(now, app)
        return self._cadence(now, d)

    # -- a valid read ------------------------------------------------------------------------------

    def _good_read(self, now, d, app):
        st = self.state
        if not st.get("first_good_read_at"):
            st["first_good_read_at"] = now
        if self.process_first_read is None:
            self.process_first_read = now
        ex = self.exercise
        ex.start_watching(now)
        ex.on_read(now, d.status, d.is_connected)
        key = self._register(now, d, app)
        self._track_run(now, d, ex, key)
        changed = ex.step(now)
        tz = self.tzinfo()
        wanted = self.monitor.observe(d, now, tz, low_battery_v=self.settings["low_battery_v"],
                                      not_heard_h=self.settings["not_heard_h"], utility_lost=None)
        wanted.update(ex.signals(tz, now))
        if self.gate.session is not None:
            wanted["login_expired"] = signals.clear("login_expired")
        for o, old in changed:
            self._exercise_changed(now, o, old, d, key)
        if key:
            values = reads.values(d, ex.values(now) if ex.schedule() is not None else None)
            if values is not None:
                try:
                    ap.report(key, values, observed_at=now)
                except ValueError as exc:  # a value the contract refuses must not stop the signals
                    client.log_once("bad-values", "readings not reported: %s", exc)
            self._send_signals(wanted)
        self.prev_read = (now, d.status)
        self.last_details = d

    def _send_signals(self, wanted):
        """Send what differs from what the hub last took; re-assert active ones."""
        if not self.key:
            return
        accepted = self.state["accepted"]
        for code, sig in sorted(wanted.items()):
            last = accepted.get(code)
            if not sig.active and last is not None and not last.get("active"):
                continue  # the hub already has it cleared
            # Active: re-asserted every pass (the hub dedupes). Clear: sent until the hub takes it, and
            # once for a code we hold no record of (after a state loss the hub may still show it).
            if ap.signal(self.key, sig):
                accepted[code] = {"active": bool(sig.active), "severity": sig.severity}

    def _track_run(self, now, d, ex, key):
        """Non-exercise engine runs: events always, notes when the settings allow (plan §3.4)."""
        run = self.state["run"]
        st = d.status
        tz = self.tzinfo()
        epoch = self.state.get("epoch")
        known = self.state.get("last_status")  # None after a state loss or on the first read ever
        if st is not None:
            self.state["last_status"] = st
        if st == 2:
            if not run.get("start"):
                # A run already going when we had no earlier reading: we didn't see it start, so no notes.
                run.update(start=now, noted=False, quiet=ex.in_window(now), inherited=known is None)
            if not run["noted"] and not run["quiet"] and not run.get("inherited") and \
                    now - run["start"] >= NOTE_RUN_AFTER_S:
                title, body = words.note_running(run["start"], tz, now)
                self.outbox.queue(f"engine_start:{int(run['start'])}", title, body, at=run["start"], epoch=epoch,
                                  setting="confirm_power_out")
                run["noted"] = True
            return
        if not run.get("start") or st in (None, 0, 6, 7):
            return  # unknown: the run may still be going
        start, end = run["start"], now
        minutes = round((end - start) / 60, 1)
        if key:
            ap.event(key, "engine_stopped", observed_at=end, started_at=start, minutes=minutes,
                     start_seen=not run.get("inherited"))
            ap.event(key, "run_recorded", observed_at=end, started_at=start, ended_at=end, minutes=minutes,
                     run_kind="exercise_window" if run.get("quiet") else "run", start_seen=not run.get("inherited"))
        if not run.get("quiet") and not run.get("inherited") and \
                (run.get("noted") or end - start >= NOTE_RUN_AFTER_S):
            title, body = words.note_stopped(start, end, tz, now, back_to_ready=st == 1)
            self.outbox.queue(f"engine_stop:{int(start)}", title, body, at=end, epoch=epoch,
                              setting="confirm_power_back")
        self.state["run"] = {}

    def _exercise_changed(self, now, o, old, d, key):
        if o["result"] == "pending":
            return
        if key:
            ap.event(key, "exercise_completed", observed_at=now, due_at=o["due"], result=o["result"],
                     started_at=o.get("started_at"), minutes=o.get("minutes"), ok_late=bool(o.get("ok_late")))
        if o["result"] != "ok" or o.get("started_at") is None or o.get("minutes") is None:
            return
        if o.get("ok_late") and now - o["due"] > 24 * 3600:
            return
        start = o["started_at"]
        end = start + o["minutes"] * 60
        title, body = words.note_exercise_ok(start, end, self.tzinfo(), now, battery_v=getattr(d, "battery_v", None),
                                             back_to_ready=getattr(d, "status", 1) == 1)
        site_date = dt.datetime.fromtimestamp(o["due"], dt.timezone.utc).astimezone(self.tzinfo()).date()
        self.outbox.queue(f"exercise:{site_date.isoformat()}", title, body, at=end, epoch=self.state.get("epoch"),
                          setting="confirm_exercise")

    # -- optional reads ----------------------------------------------------------------------------

    def _route_on(self, name, now):
        until = self.state["disabled"].get(name, 0)
        on = now >= until
        (self.ml.enabled.add if on else self.ml.enabled.discard)(name)
        return on

    def _disable(self, name, now, why):
        self.state["disabled"][name] = now + DISABLE_S
        self.ml.enabled.discard(name)
        client.log_once(f"off-{name}-{why}", "Mobile Link refused %s (%s); off for a day", name, why)

    def _budget_ok(self, started):
        return self.clock() - started < DETAILS_S - BUDGET_MARGIN_S

    def _optional(self, now, app):
        due = self.state["due"]
        started = self.clock()
        ex = self.exercise
        if now >= due.get("schedule", 0) and self._route_on("schedule", now):
            ok, raw = self._call("schedule", lambda: self.api.schedule(app["id"]), now)
            if ok:
                due["schedule"] = now + SCHEDULE_S
                sched = client.parse_schedule(raw)
                if sched is None:
                    client.log_once("bad-schedule", "the exercise schedule answer couldn't be read")
                ex.set_vendor_schedule(sched, now)
            elif raw.startswith("refused"):
                self._disable("schedule", now, raw)
                due["schedule"] = now + DISABLE_S
            else:
                due["schedule"] = now + 600
        if not self._budget_ok(started) or now < due.get("history", 0) or not self._route_on("history", now):
            return
        back_to, entries = None, []
        target = min([o["due"] - 15 * 60 for o in ex.s["occ"].values() if o.get("result") == "pending"]
                     + [float(self.state.get("hist_cursor") or now - 7 * 86400)])
        for page in range(1, HISTORY_PAGES + 1):
            if not self._budget_ok(started):
                break
            ok, raw = self._call("history", lambda p=page: self.api.history(app["id"], p, HISTORY_PAGE), now)
            if not ok:
                if raw.startswith("refused"):
                    self._disable("history", now, raw)
                back_to = None
                break
            got = client.parse_history(raw)
            entries.extend(got)
            items = raw if isinstance(raw, list) else (
                (raw.get("items") or raw.get("results") or raw.get("data") or []) if isinstance(raw, dict) else [])
            if len(items) < HISTORY_PAGE:
                back_to = 0.0
                break
            oldest = min((e.at for e in got), default=None)
            if oldest is not None and oldest <= target:
                back_to = oldest
                break
        due["history"] = now + HISTORY_S
        ex.on_history(entries, back_to, now)
        if entries:
            self.state["hist_cursor"] = max(e.at for e in entries)
        for o, old in ex.step(now):
            self._exercise_changed(now, o, old, self.last_details, self.key)

    # -- notes and state ---------------------------------------------------------------------------

    def _step_notes(self, now):
        s = self.settings
        self.outbox.flush(now, epoch=self.state.get("epoch"), first_good=self.state.get("first_good_read_at"),
                          enabled=lambda name: bool(s.get(name)))

    def _step_save(self, now):
        self.save()


def _phone(title, body, **kw):
    from bdh_sdk import notify

    return notify.phone(title, body, **kw)


# -- the thread ------------------------------------------------------------------------------------

def _run(stop, connector=None):
    c = connector
    while not stop.is_set():
        try:
            if c is None:
                c = Connector()
            wait = c.pass_once()
        except Exception as exc:  # noqa: BLE001 - nothing ends the loop
            log.warning("poll failed: %s", type(exc).__name__)
            wait = RETRY_S[-1]
        stop.wait(wait)


_started = None


def start():
    """Start the poll thread once, and only inside this app's container (not in tests or hub_smoke)."""
    global _started
    if _started is not None or os.environ.get("BDH_APP_ID") != APP_ID:
        return None
    _started = threading.Event()
    threading.Thread(target=_run, args=(_started,), name=f"{APP_ID}-poll", daemon=True).start()
    return _started
