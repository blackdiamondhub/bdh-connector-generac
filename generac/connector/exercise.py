"""Weekly exercise checks (plan §4).

Occurrences come from the vendor schedule (controller wall time, placed in the
site zone) when Mobile Link shares it,
else from the ``exercise_mode`` setting: ``configured`` uses the admin's
schedule, ``unavailable`` (the default) judges nothing (plan §4.5 b): the
exercise fields are null, no exercise signal or OK note, runs still recorded.

Each occurrence is judged from (H) status history entries and (P) details
reads, never from "it's Ready now". Everything lives in the persisted state
dict, so a restart neither forgets an occurrence nor judges one twice.
"""

import calendar
import datetime as dt
import logging
import re
from dataclasses import dataclass

from bdh_sdk import appliances as ap

from . import copy as words
from .client import Schedule, known_status

log = logging.getLogger(__name__)

MIN = 60
EARLY = 15 * MIN  # W = [D - 15 min, D + 2 h]
LATE = 2 * 3600
GRACE = 6 * 3600  # a started run without an end stays pending to D + 6 h
UPGRADE = 24 * 3600  # missed/unconfirmed may still become ok
STEP = 2 * MIN  # P evidence resolution
HOT = (5 * MIN, 30 * MIN)  # 1-min cadence over [D - 5, D + 30]
SLOW_STEP = 5 * MIN
JITTER = 30  # pass time and wake latency a 5-minute poll may slip by; a skipped poll (~10 min) never fits
BAND_UNVERIFIED = (8, 20)
KEEP_READS = 400
KEEP_HISTORY = 500
KEEP_OCC = 12
UNCONFIRMED_RUN = 3

FINAL = ("ok", "failed", "skipped")
BAD = (4, 5, 8)
END_STATUSES = (1, 2, 4, 5, 8)  # a connected read with one of these ends an exercise; 0, 6, 7 and None never do
AFTER = 5 * MIN  # an ok needs [end, end + 5 min] fully watched (plan §4.3)
DAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")


_DAY_NAMES = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")
_LOCAL = re.compile(r"\s*([A-Za-z]+)\.?,?\s+(\d{1,2})[:.](\d{2})\s*(?:([AaPp])\.?\s*[Mm]\.?)?\s*")


@dataclass(frozen=True)
class LocalWeekly:
    """The admin's weekly exercise time, in site wall-clock time (as the controller shows it).

    Each occurrence is turned into UTC on its own date, so a zone with daylight saving keeps the
    same wall-clock time all year. A time that doesn't exist on a spring-forward day follows
    zoneinfo (fold=0: the standard-time offset).
    """

    day: int  # 0-6, Sunday-Saturday
    hour: int
    minute: int
    tz: object
    is_set: bool = True
    interval: int = 0

    def utc_on(self, d):
        """Epoch of this time on local date ``d``."""
        return dt.datetime(d.year, d.month, d.day, self.hour, self.minute, tzinfo=self.tz).timestamp()


def parse_local(text):
    """``"Sun 12:04 PM"`` / ``"sunday 12:04pm"`` / ``"Sun 12:04"`` (24-hour) -> ``(day, hour, minute)``, else None."""
    m = _LOCAL.fullmatch(text or "")
    if not m:
        return None
    name = m.group(1).lower()
    days = [i for i, full in enumerate(_DAY_NAMES) if len(name) >= 3 and full.startswith(name)]
    if len(days) != 1:
        return None
    h, mi, half = int(m.group(2)), int(m.group(3)), (m.group(4) or "").lower()
    if mi > 59:
        return None
    if half:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if half == "p" else 0)
    elif h > 23:
        return None
    return days[0], h, mi


def format_local(day, hour, minute):
    """``(0, 12, 4)`` -> ``"Sun 12:04 PM"``."""
    return f"{DAYS[day]} {hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def parse_configured(text, tz):
    """The ``exercise_schedule`` setting (site time) -> :class:`LocalWeekly`, None if unreadable."""
    p = parse_local(text)
    return None if p is None else LocalWeekly(*p, tz)


# The persisted key keeps the vendor's field name; its value is site wall time (see client.Schedule).
def _sched_doc(s):
    return None if s is None else {"is_set": s.is_set, "interval": s.interval, "day": s.day, "time_utc": s.wall_time}


def _sched(doc):
    return None if not doc else Schedule(doc["is_set"], doc.get("interval"), doc.get("day"), doc.get("time_utc"))


def occurrences(s, start, end, anchor=None, tz=dt.timezone.utc):
    """Due times (UTC epoch) of schedule ``s`` in [start, end].

    A vendor :class:`Schedule` is wall time on the controller, so each occurrence is placed on its
    local date in the site zone ``tz`` (zoneinfo handles daylight saving per date).
    """
    if s is None or not s.is_set:
        return []
    if isinstance(s, LocalWeekly):
        d = dt.datetime.fromtimestamp(start, s.tz).date() - dt.timedelta(days=1)
        last = dt.datetime.fromtimestamp(end, s.tz).date() + dt.timedelta(days=1)
        out = []
        while d <= last:
            if (d.weekday() + 1) % 7 == s.day and start <= (t := s.utc_on(d)) <= end:
                out.append(t)
            d += dt.timedelta(days=1)
        return out
    h, m = (int(x) for x in s.wall_time.split(":"))
    out = []
    day0 = dt.datetime.fromtimestamp(start, tz).date() - dt.timedelta(days=1)
    last = dt.datetime.fromtimestamp(end, tz).date() + dt.timedelta(days=1)
    d = day0
    while d <= last:
        if s.interval in (0, 1):
            hit = (d.weekday() + 1) % 7 == s.day
        else:
            hit = d.day == min(s.day, calendar.monthrange(d.year, d.month)[1])
        if hit:
            t = dt.datetime(d.year, d.month, d.day, h, m, tzinfo=tz).timestamp()
            if s.interval == 1 and anchor is not None and round((t - anchor) / 86400) % 14:
                t = None
            if t is not None and start <= t <= end:
                out.append(t)
        d += dt.timedelta(days=1)
    return out


class Exercise:
    """The exercise ledger, inside ``state`` (a dict persisted by the worker)."""

    def __init__(self, state, mode="unavailable", configured="", tz=dt.timezone.utc):
        self.s = state
        self.s.setdefault("occ", {})
        self.s.setdefault("history", [])
        self.s.setdefault("reads", [])
        self.tz = tz
        self.mode = mode
        self.configured_text = configured or ""
        self.configured = parse_configured(configured, tz) if mode == "configured" else None
        self._said_unavailable = False

    # -- the schedule ------------------------------------------------------------------------------

    @property
    def vendor(self):
        return _sched(self.s.get("vendor"))

    def schedule(self):
        """The schedule in force: the vendor's when readable, else the configured one, else None."""
        v = self.vendor
        if v is not None:
            return v
        if self.configured is None and not self._said_unavailable:
            self._said_unavailable = True
            if self.mode == "configured":
                log.warning("exercise checks are off: the exercise day and time couldn't be read "
                            "(use a day and a time, like Sun 12:02 PM)")
            else:
                log.info("exercise checks are off: Mobile Link hasn't shared the schedule and none is configured")
        return self.configured

    def source(self):
        return "vendor" if self.vendor is not None else ("configured" if self.configured else None)

    def set_vendor_schedule(self, sched, now):
        """A valid schedule read (None for an invalid one, which changes nothing)."""
        if sched is None:
            return
        doc = _sched_doc(sched)
        if doc == self.s.get("vendor"):
            return
        old = self.schedule()
        self.s["vendor"] = doc
        self.s["schedule_at"] = now
        self.s.setdefault("since", now)
        self._edited(old, sched, now)

    def _edited(self, old, new, now):
        """Pending occurrences accept either time; future ones gone from the new schedule are dropped."""
        if old is None:
            return
        anchor = self.s.get("anchor")
        for key, o in list(self.s["occ"].items()):
            if o.get("result") in FINAL or o.get("result") in ("missed", "unconfirmed"):
                continue
            d = o["due"]
            near = occurrences(new, d - 7 * 86400, d + 7 * 86400, anchor, self.tz)
            if d - EARLY > now and d not in near:
                del self.s["occ"][key]  # historical, never missed
                continue
            if near:
                alt = min(near, key=lambda t: abs(t - d))
                if alt != d:
                    o["alts"] = sorted(set(o.get("alts", [])) | {alt})

    # -- evidence ----------------------------------------------------------------------------------

    def on_read(self, t, status, connected):
        """A valid details read (status may be None; every unknown form is stored as None)."""
        reads = self.s["reads"]
        if reads and t <= reads[-1][0]:
            return
        status = known_status(status)
        reads.append([t, status, bool(connected) and status not in (6, 7)])
        if len(reads) > KEEP_READS:
            del reads[:len(reads) - KEEP_READS]

    def on_history(self, entries, back_to, read_at):
        """Entries read now (newest first); ``back_to`` is how far back the read is complete, None if a page failed."""
        have = {(a, s) for a, s, _ in self.s["history"]}
        for e in entries:
            st = known_status(e.status)
            if (e.at, st) not in have:
                self.s["history"].append([e.at, st, (e.message or "")[:80]])
        self.s["history"].sort(key=lambda x: x[0])
        if len(self.s["history"]) > KEEP_HISTORY:
            del self.s["history"][:len(self.s["history"]) - KEEP_HISTORY]
        if back_to is not None:
            self.s["hist_cov"] = {"read_at": read_at, "back_to": back_to}

    # -- occurrences -------------------------------------------------------------------------------

    def _occ(self, now):
        """Create occurrences whose window has opened since we started watching."""
        s = self.schedule()
        since = self.s.get("since")
        if s is None or since is None:
            return
        for d in occurrences(s, since + EARLY, now + EARLY, self.s.get("anchor"), self.tz):
            self.s["occ"].setdefault(str(int(d)), {"due": d, "result": "pending"})
        occ = self.s["occ"]
        if len(occ) > KEEP_OCC:
            for key in sorted(occ, key=lambda k: occ[k]["due"])[:len(occ) - KEEP_OCC]:
                del occ[key]

    def start_watching(self, now):
        """The first good read: occurrences due before this are never judged."""
        if self.schedule() is not None:
            self.s.setdefault("since", now)

    def _windows(self, o, late=False):
        return [(d - EARLY, d + (UPGRADE if late else LATE)) for d in [o["due"], *o.get("alts", [])]]

    def _h_run(self, o, late=False):
        """(start, end, end_status) from history: a type-3 entry in a window and the next entry after it.

        The end is that next entry only when it is a known non-exercise status (END_STATUSES); an
        offline or unknown entry says nothing about when the run stopped, so the end stays None.
        """
        hist = self.s["history"]
        for i, (at, st, _) in enumerate(hist):
            if st == 3 and any(a <= at <= b for a, b in self._windows(o, late)):
                nxt = next((h for h in hist[i + 1:] if h[1] != 3), None)
                if nxt is None or nxt[1] not in END_STATUSES:
                    return at, None, None
                return at, nxt[0], nxt[1]
        return None

    def _p_run(self, o):
        """(start_lo, start_hi, end_lo, end_hi, end_status) from reads; bounds None when not tight enough.

        End evidence is the first connected read with a known non-exercise status (Ready, running,
        a warning, a fault or off); an offline or unknown read is never an end. The end is bounded
        only when the read just before it is a connected "exercising" read at most STEP earlier.
        """
        reads = self.s["reads"]
        for i, (t, st, c) in enumerate(reads):
            # The start is a connected "exercising" read: a disconnected one may be a stale status.
            if st == 3 and c and any(a <= t <= b for a, b in self._windows(o)):
                prev = reads[i - 1] if i else None
                lo = prev[0] if prev and prev[1] not in (3, None) and prev[2] and t - prev[0] <= STEP else None
                steady = True  # connected reads with a known status, at most STEP apart, from start to end
                for j in range(i + 1, len(reads)):
                    b = reads[j]
                    a = reads[j - 1]
                    if not b[2] or known_status(b[1]) is None or b[0] - a[0] > STEP:
                        steady = False
                    if b[1] == 3 or not (b[2] and b[1] in END_STATUSES):
                        continue
                    if steady and a[1] == 3 and a[2]:
                        return lo, t, a[0], b[0], b[1]
                    return lo, t, None, None, b[1]
                return lo, t, None, None, None
        return None

    def _bad_between(self, a, b):
        if any(a <= t <= b and st in BAD for t, st, _ in self.s["reads"]):
            return True
        return any(a <= at <= b and st in (4, 5) for at, st, _ in self.s["history"])

    def _watched_after(self, end):
        """True once the span [end, end + 5 min] is fully observed, so a fault just after the run can't be missed.

        Either a complete history read taken after it (pages back past the end, none failed), or
        connected reads with known status at most STEP apart from the end to past end + 5 min.
        """
        until = end + AFTER
        cov = self.s.get("hist_cov")
        if cov and cov["read_at"] >= until and cov["back_to"] <= end:
            return True
        reads = [r for r in self.s["reads"] if end <= r[0]]
        if not reads or reads[-1][0] < until:
            return False
        t = end
        for r in reads:
            if r[0] - t > STEP or not r[2] or r[1] is None:
                return False
            t = r[0]
            if t >= until:
                return True
        return False

    def _non_exercise_run(self, o):
        for a, b in self._windows(o):
            if any(st == 2 and a - STEP <= t <= b for t, st, _ in self.s["reads"]):
                return True
            hist = self.s["history"]
            for i, (at, st, _) in enumerate(hist):
                if st == 2:
                    end = next((h[0] for h in hist[i + 1:] if h[1] != 2), None)
                    if at <= b and (end is None or end >= a):
                        return True
        return False

    def _p_covered(self, o):
        """Connected reads with a known status from D - EARLY to D + LATE, no gap a run could hide in."""
        d = o["due"]
        slow = SLOW_STEP + JITTER
        reads = [r for r in self.s["reads"] if d - EARLY - slow <= r[0] <= d + LATE + slow]
        if not reads or reads[0][0] > d - EARLY or reads[-1][0] < d + LATE:
            return False
        if not all(r[2] and known_status(r[1]) is not None for r in reads if d - EARLY <= r[0] <= d + LATE):
            return False
        for a, b in zip(reads, reads[1:]):
            limit = STEP if d - HOT[0] <= a[0] < d + HOT[1] else slow
            if b[0] - a[0] > limit:
                return False
        return True

    def _disconnected(self, o):
        d = o["due"]
        return any(not c for t, _, c in self.s["reads"] if d - EARLY <= t <= d + LATE)

    def _unclassified(self, o):
        """A history row in the window whose status can't be read: it might be the exercise."""
        return any(known_status(st) is None and any(a <= at <= b for a, b in self._windows(o))
                   for at, st, _ in self.s["history"])

    def _band(self):
        return BAND_UNVERIFIED

    def judge(self, o, now):
        """The outcome for occurrence ``o`` at ``now``: (result, started_at, minutes, why)."""
        d = o["due"]
        lo_b, hi_b = (x * MIN for x in self._band())
        late = now >= d + LATE and o.get("result") in ("missed", "unconfirmed")
        h = self._h_run(o, late=late)
        if h and h[1] is not None:
            start, end, end_st = h
            dur = end - start
            if end_st in BAD or self._bad_between(start, end + AFTER):
                return "failed", start, dur / MIN, "fault" if end_st == 5 else "warning"
            if dur < lo_b:
                return "failed", start, dur / MIN, "short"
            if dur <= hi_b:
                if self._watched_after(end):
                    return "ok", start, dur / MIN, None
                if late:
                    return o["result"], o.get("started_at"), o.get("minutes"), o.get("why")
                if now < d + LATE:
                    return "pending", start, None, None
                return "unconfirmed", start, None, "after"
            return "unconfirmed", start, dur / MIN, "long"
        if late:
            return o["result"], o.get("started_at"), o.get("minutes"), o.get("why")
        p = self._p_run(o)
        if p:
            s_lo, s_hi, e_lo, e_hi, end_st = p
            if e_lo is not None:
                if end_st in BAD or self._bad_between(s_hi, e_hi + AFTER):
                    return "failed", s_hi, (e_lo - s_hi) / MIN, "fault" if end_st == 5 else "warning"
                if s_lo is not None and lo_b <= e_lo - s_hi and e_hi - s_lo <= hi_b:
                    if self._watched_after(e_hi):
                        return "ok", s_hi, (e_lo - s_hi + e_hi - s_lo) / 2 / MIN, None
                    if now < d + LATE:
                        return "pending", s_hi, None, None
                    return "unconfirmed", s_hi, None, "after"
                if s_lo is not None and e_hi - s_lo < lo_b:
                    return "failed", s_hi, (e_hi - s_lo) / MIN, "short"
                if now < d + LATE:
                    return "pending", s_hi, None, None
                return "unconfirmed", s_hi, None, "bounds"
            if now < d + GRACE and (h or p):
                return "pending", s_hi, None, None
            return "unconfirmed", s_hi, None, "no end"
        if h:  # history start, no end yet
            return ("pending", h[0], None, None) if now < d + GRACE else ("unconfirmed", h[0], None, "no end")
        if now < d + LATE:
            return "pending", None, None, None
        if self._non_exercise_run(o):
            return "skipped", None, None, None
        s = self.schedule()
        if s is not None and s.interval == 1 and self.s.get("anchor") is None:
            # Bi-weekly with no exercise seen yet: we can't tell the on-weeks, so a quiet week is no miss.
            return "historical", None, None, None
        # A miss needs affirmative evidence: connected reads with a known status all through the
        # window, and no history row there the hub can't classify. History alone never proves one
        # (an empty or short page can't tell "didn't run" from "not recorded").
        covered = self._p_covered(o)
        if covered and not self._disconnected(o) and not self._unclassified(o):
            return "missed", None, None, None
        if now < d + LATE + 3600 and not covered:
            # Give the hourly history read one chance to find the run before giving up.
            return "pending", None, None, None
        return "unconfirmed", None, None, "coverage"

    def step(self, now):
        """Judge open occurrences; returns ``[(occurrence, old_result)]`` for those that changed."""
        if self.schedule() is None:
            return []
        self._occ(now)
        changed = []
        for key in sorted(self.s["occ"], key=lambda k: self.s["occ"][k]["due"]):
            o = self.s["occ"][key]
            old = o.get("result")
            if old in FINAL or (old in ("missed", "unconfirmed") and now > o["due"] + UPGRADE):
                continue
            result, started, minutes, why = self.judge(o, now)
            if result == "historical":
                del self.s["occ"][key]
                continue
            if result == old and started == o.get("started_at"):
                continue
            if old == "ok":
                continue  # never downgraded
            o.update(result=result, started_at=started, minutes=round(minutes, 1) if minutes else minutes, why=why)
            if result == "ok" and old in ("missed", "unconfirmed"):
                o["ok_late"] = True
            if result == "ok":
                self.s["anchor"] = o["due"]
            if result != "pending":
                o["decided_at"] = o.get("decided_at") or now
            changed.append((o, old))
        return changed

    # -- what the hub sees -------------------------------------------------------------------------

    def latest(self, now):
        """The latest occurrence whose window has opened, or None."""
        occ = [o for o in self.s["occ"].values() if o["due"] - EARLY <= now]
        return max(occ, key=lambda o: o["due"]) if occ else None

    def next_due(self, now):
        s = self.schedule()
        nxt = occurrences(s, now, now + 62 * 86400, self.s.get("anchor"), self.tz)
        return nxt[0] if nxt else None

    def values(self, now):
        if self.schedule() is None:
            return {"exercise_due_at": None, "exercise_result": None, "exercise_started_at": None,
                    "exercise_minutes": None, "next_exercise_at": None}
        o = self.latest(now)
        return {"exercise_due_at": o["due"] if o else None,
                "exercise_result": o.get("result") if o else None,
                "exercise_started_at": o.get("started_at") if o else None,
                "exercise_minutes": o.get("minutes") if o else None,
                "next_exercise_at": self.next_due(now)}

    def hot(self, now):
        """True inside [D - 5 min, D + 30 min] of an occurrence (1-min details cadence)."""
        s = self.schedule()
        return bool(s) and any(occurrences(s, now - HOT[1], now + HOT[0], self.s.get("anchor"), self.tz))

    def in_window(self, t):
        """True when ``t`` falls in any exercise window (so a run then isn't a "running" note)."""
        s = self.schedule()
        return bool(s) and any(occurrences(s, t - LATE, t + EARLY, self.s.get("anchor"), self.tz))

    def signals(self, tz, now):
        """``{code: Signal}`` for the exercise family; empty when exercises aren't judged."""
        from .signals import clear, make  # noqa: PLC0415 - avoids an import cycle

        out = {}
        vendor = self.vendor
        if vendor is not None:
            out["exercise_unscheduled"] = (make("exercise_unscheduled", ap.CHECK, words.EXERCISE_UNSCHEDULED,
                                                words.GUEST_CHECK, words.HOWTO_EXERCISE)
                                           if not vendor.is_set else clear("exercise_unscheduled"))
        elif self.mode == "configured" and self.configured is None and self.s.get("schedule_tried"):
            # Never a silent failure: the admin chose the day and time below, but it's empty or unreadable.
            out["exercise_unscheduled"] = make("exercise_unscheduled", ap.CHECK,
                                               words.exercise_unscheduled_configured_text(self.configured_text),
                                               words.GUEST_CHECK, words.HOWTO_EXERCISE)
        else:
            out["exercise_unscheduled"] = clear("exercise_unscheduled")
        if self.schedule() is None or not self.schedule().is_set:
            for code in ("exercise_missed", "exercise_failed", "exercise_unconfirmed"):
                out[code] = clear(code)
            return out
        decided = sorted((o for o in self.s["occ"].values() if o.get("result") not in (None, "pending")),
                         key=lambda o: o["due"])
        missed = failed = None
        last_ok = None
        run = 0
        for o in decided:
            r = o["result"]
            if r == "ok":
                missed = failed = None
                last_ok = o.get("started_at") or o["due"]
                run = 0
            elif r == "missed":
                missed, failed = o, None
                run = 0
            elif r == "failed":
                failed, missed = o, None
                run = 0
            elif r == "unconfirmed":
                run += 1
            else:  # skipped
                run = 0
        if missed is not None:
            o = missed
            # "Two in a row" means the occurrence just before this one was also missed; an
            # unconfirmed (or any other) result in between breaks the streak.
            prev = [x for x in decided if x["due"] < o["due"]]
            second = bool(prev) and prev[-1]["result"] == "missed"
            text = words.exercise_missed_text(o["due"], tz, now, second=second, last_ok=last_ok)
            out["exercise_missed"] = make("exercise_missed", ap.PROBLEM if second else ap.CHECK, text,
                                          words.GUEST_QUIET, words.HOWTO_EXERCISE)
        else:
            out["exercise_missed"] = clear("exercise_missed")
        if failed is not None:
            set_min = round(failed["minutes"]) if failed.get("minutes") is not None else None
            text = words.exercise_failed_text(failed["due"], tz, now, failed.get("why") or "warning",
                                              ran_min=set_min, set_min=12 if set_min is not None else None)
            out["exercise_failed"] = make("exercise_failed", ap.PROBLEM, text, words.GUEST_CHECK_TOLD,
                                          words.HOWTO_EXERCISE)
        else:
            out["exercise_failed"] = clear("exercise_failed")
        if run >= UNCONFIRMED_RUN:
            o = [x for x in decided if x["result"] == "unconfirmed"][-1]
            out["exercise_unconfirmed"] = make("exercise_unconfirmed", ap.CHECK,
                                               words.exercise_unconfirmed_text(o["due"], tz, now),
                                               words.GUEST_QUIET, words.HOWTO_EXERCISE)
        else:
            out["exercise_unconfirmed"] = clear("exercise_unconfirmed")
        return out
