"""Every user-facing word the connector sends: signal texts, how-tos, phone notes, labels, settings.

Copied verbatim from bdh-ux's ``ux-copy.md`` (sections A.1, A.2, B.3, C, D);
tests snapshot these strings. Times are site time, 12-hour, with the zone
abbreviation (``12:04 PM MST``), from the zone the caller passes in (the
worker uses :func:`bdh_sdk.location.tzinfo`). Never an ISO date, an IANA name
or a hard-coded offset.
"""

import datetime as dt
import re

SETTINGS_PATH = "Settings → Apps → Generac"

# -- the appliance's default name (ux-copy §0) ------------------------------------------------------

DEFAULT_NAME = "Generator"
NAME_MAX = 80  # the hub's appliance title limit


def appliance_name(generators, ml_name):
    """"Generator"; "Generator (<Mobile Link name>)" when the account has several generators. Mobile Link's
    own name (often the site's) is never the name on its own."""
    label = re.sub(r"\s+", " ", ml_name or "").strip()
    if generators <= 1 or not label:
        return DEFAULT_NAME
    room = NAME_MAX - len(DEFAULT_NAME) - 3
    if len(label) > room:
        label = label[:room - 1].rstrip() + "…"
    return f"{DEFAULT_NAME} ({label})"

# -- formatting (ux-copy §0) ----------------------------------------------------------------------


def _local(ts, tz):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).astimezone(tz)


def _hm(t):
    return f"{int(t.strftime('%I'))}:{t.strftime('%M')}"


def clock(ts, tz):
    """``12:04 PM MST``."""
    t = _local(ts, tz)
    return f"{_hm(t)} {t.strftime('%p')} {t.tzname()}"


def day(ts, tz, now):
    """``Today`` / ``Yesterday`` / ``Sun, Dec 13`` in the site zone."""
    t, n = _local(ts, tz).date(), _local(now, tz).date()
    if t == n:
        return "Today"
    if t == n - dt.timedelta(days=1):
        return "Yesterday"
    d = _local(ts, tz)
    return f"{d.strftime('%a')}, {d.strftime('%b')} {d.day}"


def when(ts, tz, now):
    """``12:04 PM MST`` today, else ``Yesterday, 2:40 PM MST`` / ``Sat, Dec 5, 3:12 PM MST``."""
    d = day(ts, tz, now)
    return clock(ts, tz) if d == "Today" else f"{d}, {clock(ts, tz)}"


def time_range(start, end, tz):
    """``12:04–12:19 PM MST``, ``11:58 AM–12:13 PM MST``; one zone, at the end."""
    a, b = _local(start, tz), _local(end, tz)
    if a.date() != b.date():
        return f"{_hm(a)} {a.strftime('%p')} {a.tzname()}–{b.strftime('%a')}, {_hm(b)} {b.strftime('%p')} {b.tzname()}"
    if a.strftime("%p") == b.strftime("%p") and a.tzname() == b.tzname():
        return f"{_hm(a)}–{_hm(b)} {b.strftime('%p')} {b.tzname()}"
    if a.tzname() == b.tzname():
        return f"{_hm(a)} {a.strftime('%p')}–{_hm(b)} {b.strftime('%p')} {b.tzname()}"
    return f"{clock(start, tz)}–{clock(end, tz)}"


def duration(seconds):
    """``under 1 min``, ``15 min``, ``2 h 14 min``, ``3 h``."""
    minutes = int(round(max(0.0, seconds) / 60.0))
    if seconds < 60 or minutes < 1:
        return "under 1 min"
    if minutes < 60:
        return f"{minutes} min"
    h, m = divmod(minutes, 60)
    return f"{h} h" if m == 0 else f"{h} h {m} min"


def volts(v):
    return f"{v:.1f} V"


def alarm(label):
    """The vendor alarm label as shown: collapsed, no trailing period; None if empty or over 60 characters."""
    if not isinstance(label, str):
        return None
    text = re.sub(r"\s+", " ", label).strip().rstrip(".").strip()
    return text if 0 < len(text) <= 60 else None


def is_battery_alarm(label):
    """A warning naming the battery or charger (can't-crank risk) is urgent. An unlabelled one never is."""
    text = alarm(label)
    return bool(text) and ("batter" in text.lower() or "charg" in text.lower())


# -- A.1 signal texts -----------------------------------------------------------------------------

GUEST_REPAIR = "The backup generator needs a repair. The admin has been told; nothing for you to do."
GUEST_CHECK_TOLD = "The backup generator needs a check. The admin has been told; nothing for you to do."
GUEST_CHECK = "The backup generator needs a check. Nothing for you to do."
GUEST_OFF = "The backup generator is switched off. The admin has been told; nothing for you to do."
GUEST_SERVICE = "The backup generator is due for routine service. It's working normally."
GUEST_QUIET = "The backup generator isn't reporting right now. Nothing for you to do."
GUEST_OUTAGE = "The power is out and the backup generator isn't running. The admin has been told."

TRY_AGAIN = f"The hub tries again when the email or password in {SETTINGS_PATH} changes."


def fault_text(label):
    a = alarm(label)
    if a:
        return (f"Stopped with a fault: {a}. It won't start if the power goes out until the fault is cleared. "
                "Needs attention now.")
    return "Stopped with a fault. It won't start if the power goes out until the fault is cleared. Needs attention now."


def warning_text(label, status):
    """(severity word, text, guest) for a warning. ``status`` 4 = Warning; otherwise the flag while Ready."""
    a = alarm(label)
    if status == 4:
        if a and is_battery_alarm(a):
            return ("urgent", f"Battery or charger warning: {a}. It may not start if the power goes out. "
                              "Needs attention now.", GUEST_CHECK_TOLD)
        if a:
            return ("problem", f"Showing a warning: {a}. It may not run properly if the power goes out. "
                               "Get it checked soon.", GUEST_CHECK_TOLD)
        return ("problem", "Showing a warning on its controller. It may not run properly if the power goes out. "
                           "Get it checked soon.", GUEST_CHECK_TOLD)
    if a:
        return ("check", f"Ready, with a warning on its controller: {a}. It will still start if the power goes out.",
                GUEST_CHECK)
    return ("check", "Ready, with a warning on its controller. It will still start if the power goes out.",
            GUEST_CHECK)


SWITCHED_OFF = "Switched off: it won't start if the power goes out. Set it back to AUTO at the generator now."


def battery_low_text(v):
    return f"Starting battery is low ({volts(v)}). It may not start in a power outage."


MAINTENANCE = "Scheduled service is due"


def device_link_text(since, tz, now, problem):
    w = when(since, tz, now)
    if problem:
        return (f"Not connected to Mobile Link for over 6 hours (since {w}). "
                "The hub can't tell whether it would start in a power outage.")
    return f"Not connected to Mobile Link since {w}. The hub can't tell whether it's ready."


def not_heard_text(last_seen, tz, now):
    return f"Hasn't checked in since {when(last_seen, tz, now)}. It normally checks in once a day."


def outage_not_running_text(out_at, tz, now, stopped_at=None):
    if stopped_at is None:
        return (f"Power is out at the lodge since {when(out_at, tz, now)} and the generator hasn't started. "
                "The lodge has no backup power.")
    return (f"The generator stopped at {when(stopped_at, tz, now)} but the power is still out "
            f"(since {when(out_at, tz, now)}). The lodge has no backup power.")


def exercise_missed_text(due, tz, now, second=False, last_ok=None):
    if not second:
        return (f"Missed its weekly exercise on {day(due, tz, now)} (due {clock(due, tz)}). "
                "Check it's in AUTO and the exercise time is right.")
    if last_ok is None:
        return "Missed its exercise two weeks running. Check it's in AUTO and the exercise time is right."
    return (f"Missed its exercise two weeks running. Last ran {day(last_ok, tz, now)}. "
            "Check it's in AUTO and the exercise time is right.")


def exercise_failed_text(due, tz, now, why, ran_min=None, set_min=None):
    d, t = day(due, tz, now), clock(due, tz)
    if why == "short" and ran_min is not None and set_min is not None:
        return (f"The exercise on {d} at {t} ran only {ran_min} of {set_min} minutes. "
                "It may not run properly in a power outage.")
    if why == "fault":
        return f"The exercise on {d} at {t} ended with a fault."
    return f"The exercise on {d} at {t} ended with a warning. It may not run properly in a power outage."


def exercise_unconfirmed_text(due, tz, now):
    return (f"Couldn't confirm the last 3 exercises (latest {day(due, tz, now)}, {clock(due, tz)}): "
            "the hub couldn't see the generator at those times.")


EXERCISE_UNSCHEDULED = "No exercise schedule is set, so it never runs its weekly test."
EXERCISE_UNSCHEDULED_EMPTY = (f"Exercises aren't being checked: no exercise day and time is entered in {SETTINGS_PATH}. "
                              "Use a day and a time, like Sun 12:02 PM.")


def exercise_unscheduled_configured_text(value):
    """Set to "Use the day and time below", with no schedule from Mobile Link and the field empty or unreadable."""
    shown = " ".join((value or "").split())[:24]
    if not shown:
        return EXERCISE_UNSCHEDULED_EMPTY
    return (f"Exercises aren't being checked: the exercise day and time in {SETTINGS_PATH} (\"{shown}\") "
            "can't be read. Use a day and a time, like Sun 12:02 PM.")


def login_text(reason, retry_at=None, tz=None, now=None):
    if reason == "refused":
        return f"Can't sign in to Mobile Link: the email or password was refused. Update them in {SETTINGS_PATH}."
    if reason == "mfa":
        return ("Can't sign in to Mobile Link: it asked for a verification code, which the hub can't enter. "
                + TRY_AGAIN)
    if retry_at is not None:
        return (f"Mobile Link is refusing sign-ins from the hub for now. "
                f"The hub tries again by itself at {when(retry_at, tz, now)}.")
    return "Mobile Link is refusing sign-ins from the hub for now. The hub tries again by itself later."


# -- A.2 how-tos: (title, steps) ------------------------------------------------------------------

HOWTO_FAULT = ("Clear a generator fault", (
    "Read the fault name on the generator's controller screen.",
    "Fix the cause, or call the Generac dealer if it isn't something simple like low oil.",
    "Clear the alarm on the controller: press OFF, then ENTER.",
    "Press AUTO and check the screen shows Ready to Run.",
))
HOWTO_BATTERY = ("Check the starting battery", (
    "Check the generator has utility power: its battery charger runs from it.",
    "On the controller, open the BATTERY menu. It shows Good, Inspect Battery or Check Battery.",
    "If it shows Check Battery, have the Generac dealer replace the battery. If it shows Good or Inspect Battery, "
    "ask the dealer to check the battery and its charger.",
))
HOWTO_WARNING = ("Check a generator warning", (
    "Read the warning on the generator's controller screen or in the Mobile Link app.",
    "Unless you know how to fix and clear it, book a visit with the Generac dealer.",
))
HOWTO_OUTAGE = ("Get the generator running during an outage", (
    "At the generator, read the controller screen.",
    "If it shows a fault, call the Generac dealer.",
    "If it's switched off, press AUTO. It starts by itself while the power is out.",
    "If it shows a low battery or charger warning, call the Generac dealer.",
))
HOWTO_AUTO = ("Put the generator back in AUTO", (
    "At the generator, lift the viewing window over the controller.",
    "Press AUTO.",
    "Check the screen shows Ready to Run.",
))
HOWTO_SERVICE = ("Book the generator's service", (
    "Book the yearly service with the Generac dealer.",
    "After the service, press ENTER on the controller to clear the reminder, if the dealer hasn't already.",
))
HOWTO_ONLINE = ("Get the generator back online", (
    "Check the generator has power and its network cable is plugged in.",
    "Open the Mobile Link app: if it also shows the generator disconnected, the generator has lost its internet link.",
))
HOWTO_EXERCISE = ("Check the exercise schedule", (
    "On the generator's controller, check it's in AUTO: it only exercises in AUTO.",
    "Check the controller's date, time and exercise day. It asks for the date and time again after its battery "
    "is disconnected.",
    "In the Mobile Link app, check the exercise schedule and the event history.",
))
HOWTO_SIGNIN = ("Fix the Mobile Link sign-in", (
    "Check you can sign in to the Mobile Link app with the same email and password.",
    f"Enter them again in {SETTINGS_PATH}.",
))

# -- B.3 labels and words ------------------------------------------------------------------------

LABELS = {
    "online": "Connected to Mobile Link",
    "state": "State",
    "running": "Engine",
    "utility_lost": "Utility power",
    "battery_v": "Battery",
    "run_hours": "Run hours",
    "last_seen_at": "Last check-in",
    "exercise_due_at": "Exercise due",
    "exercise_result": "Exercise result",
    "exercise_started_at": "Exercise started",
    "exercise_minutes": "Exercise length",
    "next_exercise_at": "Next exercise",
    "maintenance_due": "Service due",
    "fault_codes": "Faults",
    "generac_protection_hours": "Hours of protection",
    "generac_status_text": "Status (from Generac)",
    "generac_alarm_label": "Alarm (from Generac)",
    "generac_exercise_set_minutes": "Exercise length setting",
    "generac_link": "Connection",
    "generac_subscription": "Mobile Link plan",
}

#: state -> (big reading, label or "")
STATE_WORDS = {
    "ready": ("Ready", "starts by itself in a power outage"),
    "running": ("Running", ""),
    "exercising": ("Exercising", "weekly test run"),
    "warning": ("Warning", ""),
    "fault": ("Fault", ""),
    "off": ("Switched off", "won't start in a power outage"),
    "offline": ("Not connected", ""),
    "unknown": ("Unknown", ""),
}
RUNNING_ON_OUTAGE_LABEL = "powering the lodge"

#: exercise_result -> (word, tone)
RESULT_WORDS = {
    "ok": ("OK", "green"),
    "failed": ("Didn't finish normally", "red"),
    "missed": ("Missed", "red"),
    "skipped": ("Skipped: the engine was already running", "neutral"),
    "unconfirmed": ("Couldn't confirm", "amber"),
    "pending": ("Checking", "neutral"),
}
LINK_WORDS = {"eth": "Ethernet", "wifi": "Wi-Fi", "lte": "Cellular", "cdma": "Cellular"}
PLAN_WORDS = {"basic": "Basic", "premium": "Premium", "dunning": "Payment overdue"}
STATUS_WORDS = {0: "Unknown", 1: "Ready", 2: "Running", 3: "Exercising", 4: "Warning", 5: "Fault",
                6: "Connection problem", 7: "No signal", 8: "Switched off"}
YES_NO = {True: "Yes", False: "No"}
ENGINE_WORDS = {True: "Running", False: "Stopped"}
UTILITY_WORDS = {True: "Out", False: "On"}

# -- C. phone notes -------------------------------------------------------------------------------

T_EXERCISE_OK = "Generator exercise OK"
T_POWER_OUT = "Power is out: generator is running the lodge"
T_RUNNING = "Generator is running"
T_POWER_BACK = "Power back on"
T_STOPPED = "Generator stopped"
T_SIGNIN = "Can't sign in to Mobile Link"


def _start(start, end, tz, now):
    """``{start}``: the clock time, with its day when it isn't the end's day."""
    if _local(start, tz).date() != _local(end, tz).date():
        return when(start, tz, now)
    return clock(start, tz)


def note_exercise_ok(start, end, tz, now, battery_v=None, back_to_ready=True):
    body = f"Ran {duration(end - start)} on {day(start, tz, now)}, {time_range(start, end, tz)}"
    body += ", and is back to Ready." if back_to_ready else "."
    if battery_v is not None:
        body += f" Battery {volts(battery_v)}."
    return T_EXERCISE_OK, body


def note_power_out(out_at, start, tz, now):
    if int(out_at // 60) == int(start // 60):
        return T_POWER_OUT, (f"Power went out at {when(out_at, tz, now)} and the generator started straight away. "
                             "It's running the lodge.")
    return T_POWER_OUT, (f"Power went out at {when(out_at, tz, now)}. The generator started at "
                         f"{when(start, tz, now)} and is running the lodge.")


def note_running(start, tz, now):
    return T_RUNNING, f"Started at {when(start, tz, now)}, outside its exercise time. Generac doesn't say why."


def note_power_back(start, end, tz, now, back_to_ready=True):
    body = (f"Power came back at {when(end, tz, now)}. The generator ran {duration(end - start)} "
            f"(from {_start(start, end, tz, now)})")
    return T_POWER_BACK, body + (" and is back to Ready." if back_to_ready else ".")


def note_stopped(start, end, tz, now, back_to_ready=True):
    body = (f"Stopped at {when(end, tz, now)} after running {duration(end - start)} "
            f"(from {_start(start, end, tz, now)}), outside its exercise time.")
    return T_STOPPED, body + (" It's back to Ready." if back_to_ready else "")


def note_signin(reason, retry_at=None, tz=None, now=None):
    if reason == "refused":
        return T_SIGNIN, f"The email or password was refused. Check them in {SETTINGS_PATH}."
    if reason == "mfa":
        return T_SIGNIN, ("Mobile Link asked for a verification code, which the hub can't enter. " + TRY_AGAIN)
    if retry_at is not None:
        return T_SIGNIN, ("Mobile Link is refusing sign-ins from the hub for now. "
                          f"The hub tries again by itself at {when(retry_at, tz, now)}.")
    return T_SIGNIN, "Mobile Link is refusing sign-ins from the hub for now. The hub tries again by itself later."


# -- D. settings: the copy lives in contract.py (the hub imports it with plugin.py) -----------------

from .contract import (EXERCISE_MODE_CHOICES, LOW_BATTERY_CHOICES, NOT_HEARD_CHOICES, S_CONFIRM_EXERCISE,  # noqa: E402,F401
                       S_CONFIRM_POWER_BACK, S_CONFIRM_POWER_OUT, EXERCISE_SCHEDULE_ERROR, EXERCISE_SCHEDULE_PLACEHOLDER,
                       S_EMAIL, S_EXERCISE_MODE, S_EXERCISE_SCHEDULE,
                       S_LOW_BATTERY, S_NOT_HEARD, S_PASSWORD, S_VENDOR, VENDOR_CHOICES)

#: Words never used in anything the connector shows (ux-copy §0).
BANNED = ("owner", "dashboard", "bound", "supervisor", "container", "token", "session", "log in")
