"""The words: verbatim from ux-copy.md, site-time formatting, banned words, no power words on plain runs."""

import inspect
import re
import unittest
from zoneinfo import ZoneInfo

from generac.connector import contract
from generac.connector import copy as words
from generac.tests.rig import SUNDAY

SP = ZoneInfo("America/Phoenix")  # the Sun Peaks workaround zone (MST all year)
POWER = re.compile(r"\b(power|outage|utility|mains|grid)\b", re.I)


def _strings(module):
    out = []
    for name, value in vars(module).items():
        if name.startswith("_") or name == "BANNED":
            continue
        if isinstance(value, str):
            out.append(value)
        elif isinstance(value, (tuple, list, dict)):
            out.extend(_flatten(value))
    return out


def _flatten(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in list(value.keys()) + list(value.values()) for s in _flatten(v)]
    if isinstance(value, (tuple, list)):
        return [s for v in value for s in _flatten(v)]
    if hasattr(value, "label"):
        return [s for s in (getattr(value, "label", ""), getattr(value, "help", "")) if isinstance(s, str)]
    return []


def _rendered():
    """Every note and signal text, rendered with sample values."""
    now, end = SUNDAY + 900, SUNDAY + 900
    out = [
        *words.note_exercise_ok(SUNDAY, end, SP, now, battery_v=13.2),
        *words.note_power_out(SUNDAY, SUNDAY, SP, now),
        *words.note_running(SUNDAY, SP, now),
        *words.note_power_back(SUNDAY, end, SP, now),
        *words.note_stopped(SUNDAY, end, SP, now),
        words.fault_text("Low Oil Pressure"), words.fault_text(None),
        words.warning_text("Battery Problem", 4), words.warning_text(None, 4),
        words.battery_low_text(11.9),
        words.device_link_text(SUNDAY, SP, now, False), words.device_link_text(SUNDAY, SP, now, True),
        words.not_heard_text(SUNDAY, SP, now),
        words.outage_not_running_text(SUNDAY, SP, now),
        words.exercise_missed_text(SUNDAY, SP, now), words.exercise_missed_text(SUNDAY, SP, now, second=True),
        words.exercise_unconfirmed_text(SUNDAY, SP, now),
    ]
    for reason in ("refused", "mfa", "blocked", "unexpected"):
        out.extend(words.note_signin(reason, SUNDAY + 86400, SP, now))
        out.append(words.login_text(reason, SUNDAY + 86400, SP, now))
    return _flatten(out)


class FormattingTests(unittest.TestCase):
    def test_site_time_is_12_hour_with_the_zone(self):
        self.assertEqual(words.clock(SUNDAY, SP), "12:04 PM MST")

    def test_ranges_put_one_zone_at_the_end(self):
        self.assertEqual(words.time_range(SUNDAY, SUNDAY + 15 * 60, SP), "12:04–12:19 PM MST")
        self.assertEqual(words.time_range(SUNDAY - 6 * 60, SUNDAY + 9 * 60, SP), "11:58 AM–12:13 PM MST")

    def test_days_and_durations(self):
        self.assertEqual(words.day(SUNDAY, SP, SUNDAY + 60), "Today")
        self.assertEqual(words.day(SUNDAY, SP, SUNDAY + 86400), "Yesterday")
        self.assertEqual(words.day(SUNDAY, SP, SUNDAY + 3 * 86400), "Sun, Dec 13")
        self.assertEqual(words.duration(30), "under 1 min")
        self.assertEqual(words.duration(15 * 60), "15 min")
        self.assertEqual(words.duration(134 * 60), "2 h 14 min")
        self.assertEqual(words.duration(3 * 3600), "3 h")

    def test_exercise_ok_note(self):
        title, body = words.note_exercise_ok(SUNDAY, SUNDAY + 15 * 60, SP, SUNDAY + 16 * 60, battery_v=13.2)
        self.assertEqual(title, "Generator exercise OK")
        self.assertEqual(body, "Ran 15 min on Today, 12:04–12:19 PM MST, and is back to Ready. Battery 13.2 V.")

    def test_no_iso_dates_or_iana_names(self):
        for s in _rendered():
            self.assertNotRegex(s, r"\d{4}-\d{2}-\d{2}")
            self.assertNotIn("America/", s)
            self.assertNotRegex(s, r"UTC[+-]")


class WordTests(unittest.TestCase):
    def test_no_banned_words_anywhere(self):
        everything = _strings(words) + _strings(contract) + _rendered()
        for s in everything:
            for banned in words.BANNED:
                self.assertNotRegex(s.lower(), rf"\b{re.escape(banned)}\b", s)

    def test_running_and_stopped_never_mention_power(self):
        for title, body in (words.note_running(SUNDAY, SP, SUNDAY + 60),
                            words.note_stopped(SUNDAY, SUNDAY + 900, SP, SUNDAY + 960),
                            words.note_stopped(SUNDAY, SUNDAY + 900, SP, SUNDAY + 960, back_to_ready=False)):
            self.assertNotRegex(title, POWER)
            self.assertNotRegex(body, POWER)

    def test_battery_or_charger_warnings_are_the_urgent_ones(self):
        for label in ("Battery Problem", "LOW BATTERY", "Charger Warning", "battery charger fault."):
            self.assertTrue(words.is_battery_alarm(label), label)
        for label in (None, "", "Change Oil", "Service Due", "Overcrank", "x" * 61):
            self.assertFalse(words.is_battery_alarm(label), label)

    def test_settings_copy_is_the_contract_copy(self):
        self.assertIs(words.S_EMAIL, contract.S_EMAIL)
        self.assertEqual(words.S_CONFIRM_POWER_OUT[0], "Notify when the generator starts")

    def test_how_tos_have_a_title_and_steps(self):
        for name, value in inspect.getmembers(words):
            if name.startswith("HOWTO_"):
                title, steps = value
                self.assertTrue(title and steps, name)


class SettingsCopyPinTests(unittest.TestCase):
    """The approved settings copy (ux-copy.md §D), word for word, in its approved order."""

    D = {
        "email": ("Mobile Link email",
                  "The email you sign in to the Mobile Link app with. The hub signs in to Mobile Link over the "
                  "internet and only reads the generator's status: it can't start, stop or change it."),
        "password": ("Mobile Link password",
                     "Kept encrypted on the hub and never shown again. The hub uses it to sign in again by itself "
                     "about every 3 months. After saving, the generator appears in Settings → Connectors within a "
                     "few minutes. If sign-in fails, you get a phone notification saying why."),
        "low_battery_v": ("Starting battery low below",
                          "Checked only while the generator is on standby. With utility power on, the charger "
                          "keeps a healthy battery at about 13–14.7 V; with the charger off it reads about "
                          "12.6–12.8 V."),
        "not_heard_h": ("Alert if it hasn't checked in for", "It normally checks in once a day."),
        "confirm_exercise": ("Confirm each exercise",
                             "Sends a quiet phone notification a few minutes after each exercise that finishes "
                             "normally. Problems are always sent, whatever this says. Needs Settings → Phone "
                             "notifications."),
        "confirm_power_out": ("Notify when the generator starts",
                              "Sends a quiet phone notification when the generator starts outside its exercise "
                              "time. Mobile Link doesn't say whether the power is out, so the notification "
                              "doesn't either."),
        "confirm_power_back": ("Notify when the generator stops after running",
                               "Sends a quiet phone notification when the generator stops after running outside "
                               "its exercise time, saying how long it ran. Problems are always sent, whatever "
                               "this says."),
        "exercise_mode": ("If Mobile Link has no exercise schedule",
                          "The hub uses Mobile Link's exercise schedule whenever it can read it. If it can't, the "
                          "hub can use the day and time below, once you've checked them on the generator's "
                          "controller, or not check exercises."),
        "exercise_schedule": ("Exercise day and time",
                              "Only used when Mobile Link has no schedule. Enter it as the generator's controller "
                              "shows it, in lodge time, e.g. \"Sun 12:02 PM\"."),
        "vendor": ("Data source",
                   "Mobile Link for the real generator. Sample data shows a made-up generator, for trying the hub "
                   "without one; don't use it at the lodge."),
    }

    def test_labels_and_help_are_the_approved_copy_in_order(self):
        got = {s.key: (s.label, s.help) for s in contract.SETTINGS}
        self.assertEqual(got, self.D)
        self.assertEqual([s.key for s in contract.SETTINGS], list(self.D))

    def test_choices(self):
        by = {s.key: s for s in contract.SETTINGS}
        self.assertEqual(tuple(by["exercise_mode"].choices),
                         (("unavailable", "Don't check exercises"), ("configured", "Use the day and time below")))
        self.assertEqual(by["exercise_mode"].default, "unavailable")
        self.assertEqual(tuple(by["vendor"].choices),
                         (("mobilelink", "Mobile Link"), ("sample", "Sample data (not a real generator)")))
        self.assertEqual(by["exercise_schedule"].placeholder, "Sun 12:02 PM")

    def test_no_promise_to_retry_an_unchanged_password(self):
        for s in _strings(words) + _strings(contract) + _rendered():
            self.assertNotIn("saving the password again", s.lower())
            self.assertNotRegex(s.lower(), r"(save|saving|re-?save)\w* (it|the password) again")

    def test_the_approved_battery_and_service_steps(self):
        self.assertEqual(words.HOWTO_BATTERY[1][-1],
                         "If it shows Check Battery, have the Generac dealer replace the battery. If it shows Good "
                         "or Inspect Battery, ask the dealer to check the battery and its charger.")
        self.assertEqual(words.HOWTO_SERVICE[1][1],
                         "After the service, press ENTER on the controller to clear the reminder, "
                         "if the dealer hasn't already.")

    def test_only_timed_blocks_say_the_hub_tries_again_by_itself(self):
        """"Tries again by itself" is said only of the blocks the gate retries on a timer (session.TIMED_BLOCKS)."""
        from generac.connector import session

        now = SUNDAY
        for reason in ("refused", "mfa", "blocked", "unexpected"):
            for retry_at in (None, SUNDAY + 86400):
                for text in (words.note_signin(reason, retry_at, SP, now)[1],
                             words.login_text(reason, retry_at, SP, now)):
                    self.assertEqual("tries again by itself" in text, reason in session.TIMED_BLOCKS,
                                     (reason, text))

    # The one approved use of "utility" in settings copy (UX §D): it says when the charger runs, nothing about
    # outages. It is allowed word for word, in the low-battery help only.
    UTILITY_OK = ("low_battery_v", "With utility power on, the charger keeps a healthy battery at about 13–14.7 V;")

    @classmethod
    def outage_claims(cls, key, text):
        """What in ``text`` reads as an outage claim (empty if nothing)."""
        if key == cls.UTILITY_OK[0]:
            text = text.replace(cls.UTILITY_OK[1], "")
        low = text.lower()
        found = [w for w in ("Power is out", "Power back on") if w in text]
        found += [m.group(0) for m in re.finditer(r"\b(outage\w*|utility)\b", low)]
        found += [m.group(0) for m in re.finditer(r"\bpower\b[^.;]*\b(cut|back|restor\w*)\b", low)]
        return found

    def test_settings_help_promises_no_outage_alerts(self):
        for s in contract.SETTINGS:
            for text in (s.label, s.help):
                self.assertEqual(self.outage_claims(s.key, text), [], (s.key, text))

    def test_the_outage_guard_catches_claims(self):
        for key in ("low_battery_v", "confirm_power_out", "email"):
            for text in ("The hub tells you when utility power goes away.",
                         "The hub detects loss of utility power.",
                         "Sends a notification when the power is cut.",
                         "Sends a notification when the power comes back.",
                         "Notifies you once power is restored.",
                         "Alerts you to an outage."):
                self.assertTrue(self.outage_claims(key, text), (key, text))
        # The approved sentence is allowed in its own setting only, and only word for word.
        self.assertTrue(self.outage_claims("confirm_power_out", self.UTILITY_OK[1]))
        self.assertTrue(self.outage_claims("low_battery_v", "With utility power on, the hub tells you."))
        self.assertTrue(self.outage_claims("low_battery_v",
                                           self.UTILITY_OK[1] + " It tells you when utility power fails."))
