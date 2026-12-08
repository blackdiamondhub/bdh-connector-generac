"""Signal decisions from details reads (plan §3.2, §3.3).

:class:`Monitor` keeps per-code counters in the persisted state and answers,
after each valid details read, what every signal should be. A decision uses
only inputs present in that read: a missing input leaves the code as it is.
The worker sends a signal when the wanted value differs from what the hub
last accepted, and re-asserts active ones each pass.
"""

from bdh_sdk import appliances as ap

from . import copy as words

DEBOUNCE = 2
LINK_CHECK_S = 30 * 60
LINK_PROBLEM_S = 6 * 3600
BATTERY_AFTER_RUN_S = 3600
BATTERY_CLEAR_MARGIN = 0.3
OUTAGE_GRACE_S = 3 * 60

URGENT = ap.CRITICAL
DEVICE_LINK = "device_link"
EXERCISE = "exercise"
LOGIN_EXPIRED = "login_expired"

#: code -> family (pinned by tests; the hub stays generic on family names).
FAMILIES = {
    "fault": ap.VENDOR_ALARM,
    "warning": ap.VENDOR_ALARM,
    "switched_off": ap.READINESS,
    "outage_not_running": ap.READINESS,
    "battery_low": ap.READINESS,
    "maintenance": ap.MAINTENANCE,
    "device_link": DEVICE_LINK,
    "not_heard": DEVICE_LINK,
    "exercise_missed": EXERCISE,
    "exercise_failed": EXERCISE,
    "exercise_unconfirmed": EXERCISE,
    "exercise_unscheduled": EXERCISE,
    "login_expired": LOGIN_EXPIRED,
}
EXPLAINS_EXERCISE = ("fault", "switched_off", "outage_not_running")
_SEV = {"urgent": ap.CRITICAL, "problem": ap.PROBLEM, "check": ap.CHECK}


def howto(pair):
    return ap.HowTo(pair[0], pair[1])


def make(code, severity, text, guest, how=None, facts=None):
    return ap.Signal(code, FAMILIES[code], severity, True, text, guest, howto(how) if how else None,
                     facts or {}, ("exercise",) if code in EXPLAINS_EXERCISE else ())


def clear(code):
    return ap.Signal(code, FAMILIES[code], ap.CHECK, False, "")


def engine_running(status):
    return status in (2, 3)


class Monitor:
    """Per-code state lives in ``state`` (a dict inside state.json): counters, first-bad times, last run end."""

    def __init__(self, state):
        self.s = state
        self.s.setdefault("codes", {})

    def _code(self, code):
        return self.s["codes"].setdefault(code, {"bad": 0, "good": 0, "active": False})

    def _debounce(self, code, bad, good):
        """Update the 2-read debounce; the code's active flag after this read (None input: unchanged)."""
        c = self._code(code)
        if bad:
            c["bad"], c["good"] = c["bad"] + 1, 0
            if c["bad"] >= DEBOUNCE:
                c["active"] = True
        elif good:
            c["good"], c["bad"] = c["good"] + 1, 0
            if c["good"] >= DEBOUNCE:
                c["active"] = False
        return c["active"]

    def observe(self, d, now, tz, *, low_battery_v, not_heard_h, utility_lost=None):
        """Feed one valid details read; returns ``{code: Signal}`` for every code this read decides."""
        out = {}
        st = d.status
        # Run tracking for the battery rule.
        run = self.s.setdefault("run", {})
        if st is not None:
            if engine_running(st):
                run["running_since"] = run.get("running_since") or now
            elif run.get("running_since"):
                run["last_end"] = now
                run["running_since"] = None

        # fault / switched_off: urgent, 2 consecutive reads. Only affirmative evidence clears them: a
        # connected read showing Ready, or the engine running (outage or exercise). Offline, unknown or
        # any other status keeps an active one exactly as last raised (its wording was the last state
        # Mobile Link showed, so it stays true as "last known").
        affirmative = d.is_connected is True and (st == 1 or engine_running(st))
        for code, value, text, guest, how in (
                ("fault", 5, words.fault_text(d.alarm_label), words.GUEST_REPAIR, words.HOWTO_FAULT),
                ("switched_off", 8, words.SWITCHED_OFF, words.GUEST_OFF, words.HOWTO_AUTO)):
            bad = st == value
            if not bad and not affirmative:
                c = self._code(code)
                c["good"] = 0  # good reads must be consecutive: an offline read in between restarts the count
                if c["active"] and c.get("last"):
                    out[code] = ap.Signal.from_dict(c["last"])
                continue
            active = self._debounce(code, bad, affirmative)
            if active:
                c = self._code(code)
                if bad or not c.get("last"):
                    c["last"] = make(code, URGENT, text, guest, how).to_dict()
                out[code] = ap.Signal.from_dict(c["last"])
            elif bad:
                continue  # one bad read decides nothing yet: no raise, and no clear for a problem that's there
            else:
                self._code(code).pop("last", None)
                out[code] = clear(code)

        # warning: status 4 or the warning flag; clears only when both are known clear.
        bad = st == 4 or d.show_warning is True
        good = st is not None and st != 4 and d.show_warning is False
        if bad or good:
            active = self._debounce("warning", bad, good)
            if active:
                if bad:
                    sev_word, text, guest = words.warning_text(d.alarm_label, 4 if st == 4 else 1)
                    battery = st == 4 and words.is_battery_alarm(d.alarm_label)
                    how = words.HOWTO_BATTERY if battery else words.HOWTO_WARNING
                    sig = make("warning", _SEV[sev_word], text, guest, how)
                    self._code("warning")["last"] = sig.to_dict()
                    out["warning"] = sig
                else:
                    last = self._code("warning").get("last")
                    if last:
                        out["warning"] = ap.Signal.from_dict(last)
            else:
                out["warning"] = clear("warning")

        # maintenance: the vendor flag as it is.
        if d.maintenance is not None:
            out["maintenance"] = (make("maintenance", ap.MAINTENANCE, words.MAINTENANCE, words.GUEST_SERVICE,
                                       words.HOWTO_SERVICE) if d.maintenance else clear("maintenance"))

        # device_link: timed from our own first observation (persisted), never connectionTimestamp.
        c = self._code("device_link")
        link_bad = d.is_connected is False or st in (6, 7)
        link_good = d.is_connected is True and st is not None and st not in (6, 7)
        if link_bad:
            c["first_bad_at"] = c.get("first_bad_at") or now
            age = now - c["first_bad_at"]
            if age >= LINK_CHECK_S:
                problem = age >= LINK_PROBLEM_S
                c["active"] = True
                out["device_link"] = make("device_link", ap.PROBLEM if problem else ap.CHECK,
                                          words.device_link_text(c["first_bad_at"], tz, now, problem),
                                          words.GUEST_QUIET, words.HOWTO_ONLINE)
        elif link_good:
            c["first_bad_at"] = None
            c["active"] = False
            out["device_link"] = clear("device_link")

        # not_heard: the generator's own daily check-in.
        if d.last_seen is not None:
            stale = now - d.last_seen > not_heard_h * 3600
            self._code("not_heard")["active"] = stale
            out["not_heard"] = (make("not_heard", ap.CHECK, words.not_heard_text(d.last_seen, tz, now),
                                     words.GUEST_QUIET, words.HOWTO_ONLINE) if stale else clear("not_heard"))

        # battery_low: distinct vendor reports (by lastSeen) while Ready, >= 60 min after a run.
        b = self._code("battery_low")
        if (d.battery_v is not None and d.last_seen is not None and st == 1
                and d.last_seen >= float(run.get("last_end") or 0) + BATTERY_AFTER_RUN_S
                and d.last_seen != b.get("last_seen")):
            b["last_seen"] = d.last_seen
            if d.battery_v < low_battery_v:
                b["bad"] += 1
                b["good"] = 0
                if b["bad"] >= DEBOUNCE:
                    b["active"] = True
                    b["v"] = d.battery_v
            elif d.battery_v >= low_battery_v + BATTERY_CLEAR_MARGIN:
                b["bad"], b["active"] = 0, False
            else:
                b["bad"] = 0
            out["battery_low"] = (make("battery_low", ap.PROBLEM, words.battery_low_text(b["v"]), words.GUEST_CHECK,
                                       words.HOWTO_BATTERY) if b["active"] else clear("battery_low"))
        elif b.get("active"):
            out["battery_low"] = make("battery_low", ap.PROBLEM, words.battery_low_text(b["v"]), words.GUEST_CHECK,
                                      words.HOWTO_BATTERY)

        # outage_not_running: only with vendor-verified utility loss (plan §3.3); never raised without it.
        o = self._code("outage_not_running")
        if utility_lost is True and st is not None:
            o["out_at"] = o.get("out_at") or now
            if engine_running(st):
                o["was_running"] = True
                active = self._debounce("outage_not_running", False, True)
            else:
                if o.get("was_running") and not o.get("stopped_at"):
                    o["stopped_at"] = now
                late = now - o["out_at"] >= OUTAGE_GRACE_S or o.get("was_running")
                active = self._debounce("outage_not_running", bool(late), False)
            if active:
                out["outage_not_running"] = make(
                    "outage_not_running", URGENT,
                    words.outage_not_running_text(o["out_at"], tz, now, o.get("stopped_at")),
                    words.GUEST_OUTAGE, words.HOWTO_OUTAGE)
            else:
                out["outage_not_running"] = clear("outage_not_running")
        elif utility_lost is False:
            self.s["codes"]["outage_not_running"] = {"bad": 0, "good": 0, "active": False}
            out["outage_not_running"] = clear("outage_not_running")
        return out

    def first_bad_link(self):
        return self._code("device_link").get("first_bad_at")
