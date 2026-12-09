"""Weekly exercise confirmation on a fake clock (plan §4), through the worker and the fake cloud.

The fake's schedule (fixtures/exercise_schedule.json) is weekly, Sunday 19:04 on the controller's
clock. Mobile Link calls that field ``timeUtc`` but it is site wall time; the rig's site zone is
UTC, so the rig's exercise is at 19:04 UTC.
"""

import copy
import datetime as dt
import itertools
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

from bdh_sdk import appliances as ap

from generac.connector import client, worker
from generac.connector import copy as words
from generac.connector import exercise

from .rig import SUNDAY, UTC, Rig, ts

PHOENIX = ZoneInfo("America/Phoenix")
VANCOUVER = ZoneInfo("America/Vancouver")

MIN = 60


class _ExerciseRig(Rig):
    def run_exercise(self, start=SUNDAY, minutes=12, history=True, end_status=1):
        self.cloud.at(start, apparatusStatus=3, statusLabel="Exercising")
        self.cloud.at(start + minutes * MIN, apparatusStatus=end_status, statusLabel="Ready to run")
        if history:
            self.cloud.add_history(start, 3, "Exercising")
            self.cloud.add_history(start + minutes * MIN, end_status, "Ready to run")

    def until(self, t):
        self.run_for(t - self.clock.t)

    def assert_daily(self, route):
        """A refused route is tried again at most once a day."""
        days = (self.clock.t - self.start) / 86400
        self.assertLessEqual(self.cloud.calls.count(route), int(days) + 1)

    def occ(self, due=SUNDAY):
        return self.conn.state["exercise"]["occ"][str(int(due))]

    def ok_events(self):
        return [e for e in self.events("exercise_completed") if "'result': 'ok'" in repr(e)]


class ExerciseTests(_ExerciseRig):
    def test_an_exercise_that_ran_is_confirmed_once(self):
        key = self.connect()
        self.run_exercise()
        self.until(SUNDAY + 4 * 3600)
        o = self.occ()
        self.assertEqual(o["result"], "ok")
        self.assertAlmostEqual(o["minutes"], 12, delta=1)
        self.assertEqual(self.phone.keys("exercise:"), ["exercise:2026-12-13"])
        self.assertEqual(self.phone.sent[0]["priority"], "low")
        self.assertEqual(len(self.events("exercise_completed")), 1)
        self.assertEqual(self.values(key)["exercise_result"], "ok")
        self.assertEqual(self.phone.keys("engine_"), [])  # an exercise is never a "running" note
        self.assertEqual(self.active(), {})

    def test_reads_alone_confirm_it_when_history_is_refused(self):
        self.cloud.history_status = 404
        self.connect()
        self.run_exercise(history=False)
        self.until(SUNDAY + 4 * 3600)
        self.assertEqual(self.occ()["result"], "ok")
        self.assert_daily("history")

    def test_the_hot_window_polls_every_minute(self):
        self.connect()
        self.run_exercise()
        self.until(SUNDAY - 10 * MIN)
        n = self.cloud.calls.count("details")
        self.until(SUNDAY + 30 * MIN)
        self.assertGreaterEqual(self.cloud.calls.count("details") - n, 30)

    def test_a_missed_exercise_is_a_check_then_a_problem_the_second_week(self):
        self.connect()
        self.until(SUNDAY + 4 * 3600)
        self.assertEqual(self.occ()["result"], "missed")
        s = self.active()["exercise_missed"]
        self.assertEqual((s["severity"], s["family"]), (ap.CHECK, "exercise"))
        self.assertEqual(self.phone.sent, [])  # a miss is a signal, not a note
        self.until(SUNDAY + 7 * 86400 + 4 * 3600)
        self.assertEqual(self.active()["exercise_missed"]["severity"], ap.PROBLEM)
        self.run_exercise(SUNDAY + 14 * 86400)
        self.until(SUNDAY + 14 * 86400 + 4 * 3600)
        self.assertNotIn("exercise_missed", self.active())

    def test_a_short_exercise_failed(self):
        self.connect()
        self.run_exercise(minutes=3)
        self.until(SUNDAY + 4 * 3600)
        self.assertEqual(self.occ()["result"], "failed")
        self.assertEqual(self.active()["exercise_failed"]["severity"], ap.PROBLEM)

    def test_an_exercise_ending_in_a_fault_failed(self):
        self.connect()
        self.run_exercise(end_status=5)
        self.until(SUNDAY + 4 * 3600)
        self.assertEqual(self.occ()["result"], "failed")
        self.assertIn("fault", self.active())  # and the fault itself, urgent

    def test_unseen_exercises_are_unconfirmed_and_flagged_after_three(self):
        self.cloud.history_status = 500
        self.connect()
        for week in range(3):
            due = SUNDAY + week * 7 * 86400
            self.cloud.at(due - 30 * MIN, isConnected=False, apparatusStatus=7)
            self.cloud.at(due + 3 * 3600, isConnected=True, apparatusStatus=1)
            self.until(due + 8 * 3600)
            self.assertEqual(self.occ(due)["result"], "unconfirmed")
            if week < 2:
                self.assertNotIn("exercise_unconfirmed", self.active())
        self.assertEqual(self.active()["exercise_unconfirmed"]["severity"], ap.CHECK)
        self.assertNotIn("exercise_missed", self.active())  # unseen is never "missed"

    def test_history_read_later_upgrades_an_unconfirmed_exercise(self):
        self.cloud.history_status = 500
        self.connect()
        self.cloud.at(SUNDAY - 30 * MIN, isConnected=False, apparatusStatus=7)
        self.cloud.at(SUNDAY + 3 * 3600, isConnected=True, apparatusStatus=1)
        self.cloud.add_history(SUNDAY, 3)
        self.cloud.add_history(SUNDAY + 12 * MIN, 1)
        self.until(SUNDAY + 4 * 3600)
        self.assertEqual(self.occ()["result"], "unconfirmed")
        self.cloud.history_status = 200
        self.until(SUNDAY + 6 * 3600)
        o = self.occ()
        self.assertEqual((o["result"], o.get("ok_late")), ("ok", True))

    def test_no_schedule_means_no_exercise_judgement(self):
        self.cloud.schedule_status = 404
        key = self.connect()
        self.until(SUNDAY + 4 * 3600)
        self.assertEqual(self.conn.state["exercise"]["occ"], {})
        self.assertFalse([s for s in self.signals() if s["family"] == "exercise" and s["active"]])
        self.assertIsNone(self.values(key)["exercise_result"])
        self.assert_daily("schedule")

    def test_the_configured_schedule_is_used_when_mobile_link_wont_share(self):
        self.cloud.schedule_status = 404
        self.settings.update(exercise_mode="configured", exercise_schedule="Sun 12:04 PM")
        self.conn.tz = PHOENIX  # lodge time: 12:04 MST is the fake's 19:04 UTC
        self.connect()
        self.until(SUNDAY + 4 * 3600)
        self.assertEqual(self.occ()["result"], "missed")

    def test_no_schedule_set_at_generac_is_a_check(self):
        self.cloud.schedule = {"scheduleIsSet": False}
        self.connect()
        self.run_for(600)
        self.assertEqual(self.active()["exercise_unscheduled"]["severity"], ap.CHECK)


class ConfiguredButUnreadableTests(_ExerciseRig):
    """UX: no silent failure when "Use the day and time below" is chosen but the field can't be used."""

    def configured(self, text):
        self.cloud.schedule_status = 404
        self.settings.update(exercise_mode="configured", exercise_schedule=text)
        self.connect()
        self.run_for(600)

    def test_an_unreadable_day_and_time_is_a_check_quoting_it(self):
        self.configured("Sunday  noon")
        s = self.active()["exercise_unscheduled"]
        self.assertEqual(s["severity"], ap.CHECK)
        self.assertEqual(s["text"], "Exercises aren't being checked: the exercise day and time in Settings → Apps → "
                                    "Generac (\"Sunday noon\") can't be read. Use a day and a time, like Sun 12:02 PM.")
        self.assertEqual(s["guest_text"], "The backup generator needs a check. Nothing for you to do.")

    def test_an_empty_day_and_time_is_a_check(self):
        self.configured("")
        s = self.active()["exercise_unscheduled"]
        self.assertEqual(s["text"], "Exercises aren't being checked: no exercise day and time is entered in "
                                    "Settings → Apps → Generac. Use a day and a time, like Sun 12:02 PM.")
        self.assertEqual(s["guest_text"], "The backup generator needs a check. Nothing for you to do.")

    def test_a_long_value_is_cut_to_24_characters(self):
        self.configured("every sunday around lunchtime please")
        self.assertIn('("every sunday around lunc")', self.active()["exercise_unscheduled"]["text"])

    def test_fixing_the_field_clears_it(self):
        self.configured("Sunday noon")
        self.assertIn("exercise_unscheduled", self.active())
        self.settings["exercise_schedule"] = "Sun 12:04 PM"
        self.run_for(600)
        self.assertNotIn("exercise_unscheduled", self.active())

    def test_a_readable_value_is_no_check(self):
        self.configured("Sun 12:04 PM")
        self.assertNotIn("exercise_unscheduled", self.active())

    def test_the_vendor_schedule_wins_over_an_unreadable_field(self):
        self.settings.update(exercise_mode="configured", exercise_schedule="Sunday noon")
        self.connect()
        self.run_for(600)
        self.assertNotIn("exercise_unscheduled", self.active())

    def test_dont_check_exercises_is_no_check(self):
        self.cloud.schedule_status = 404
        self.settings.update(exercise_mode="unavailable", exercise_schedule="Sunday noon")
        self.connect()
        self.run_for(600)
        self.assertNotIn("exercise_unscheduled", self.active())

    def test_an_exercise_before_the_first_read_is_never_judged(self):
        self.clock.t = SUNDAY + 3 * 3600
        self.conn = self.make()
        self.connect()
        self.run_for(3 * 3600)
        self.assertEqual(self.conn.state["exercise"]["occ"], {})

    def test_a_restart_during_the_exercise_still_confirms_it_once(self):
        self.connect()
        self.run_exercise()
        self.until(SUNDAY + 5 * MIN)
        self.restart()
        self.until(SUNDAY + 4 * 3600)
        self.restart()
        self.run_for(3600)
        self.assertEqual(self.occ()["result"], "ok")
        self.assertEqual(self.phone.keys("exercise:"), ["exercise:2026-12-13"])


class ExerciseEvidenceTests(_ExerciseRig):
    """Finding 4: ``ok`` needs a real start, a real end and the whole of end+5 min watched."""

    def test_losing_the_link_mid_run_is_not_an_end(self):
        self.cloud.history_status = 500
        self.connect()
        self.cloud.at(SUNDAY, apparatusStatus=3, statusLabel="Exercising")
        self.cloud.at(SUNDAY + 13 * MIN, isConnected=False, apparatusStatus=7)
        self.cloud.at(SUNDAY + 3 * 3600, isConnected=True, apparatusStatus=1)
        self.until(SUNDAY + 8 * 3600)
        self.assertNotEqual(self.occ()["result"], "ok")
        self.assertEqual(self.phone.keys("exercise:"), [])
        self.assertEqual(self.ok_events(), [])

    def test_link_lost_right_after_the_end_is_not_ok(self):
        self.cloud.history_status = 500
        self.connect()
        self.run_exercise(history=False)
        self.cloud.at(SUNDAY + 13 * MIN, isConnected=False, apparatusStatus=7)
        self.cloud.at(SUNDAY + 3 * 3600, isConnected=True, apparatusStatus=1)
        self.until(SUNDAY + 8 * 3600)
        self.assertNotEqual(self.occ()["result"], "ok")  # end+5 min was never watched
        self.assertEqual(self.phone.keys("exercise:"), [])

    def test_a_history_end_that_is_offline_is_not_an_end(self):
        self.connect()
        self.cloud.at(SUNDAY - 30 * MIN, isConnected=False, apparatusStatus=7)
        self.cloud.at(SUNDAY + 3 * 3600, isConnected=True, apparatusStatus=1)
        self.cloud.add_history(SUNDAY, 3, "Exercising")
        self.cloud.add_history(SUNDAY + 12 * MIN, 7, "Communication issue")
        self.until(SUNDAY + 8 * 3600)
        self.assertNotEqual(self.occ()["result"], "ok")

    def test_a_fault_three_minutes_after_the_end_fails_it(self):
        self.connect()
        self.run_exercise()
        self.cloud.at(SUNDAY + 15 * MIN, apparatusStatus=5, alarmEcodeLabel="Overcrank")
        self.until(SUNDAY + 4 * 3600)
        self.assertEqual(self.occ()["result"], "failed")
        self.assertEqual(self.phone.keys("exercise:"), [])
        self.assertEqual(self.ok_events(), [])

    def test_a_schedule_edit_after_the_run_keeps_the_run(self):
        self.connect()
        self.run_exercise()
        self.until(SUNDAY + 2 * MIN)
        self.cloud.schedule = dict(self.cloud.schedule)
        self.conn.state["due"]["schedule"] = 0
        self.cloud.schedule["timeUtc"] = "20:30"  # edited mid-run: the old time is still remembered
        self.until(SUNDAY + 4 * 3600)
        self.assertEqual(self.occ()["result"], "ok")
        self.assertEqual(len(self.phone.keys("exercise:")), 1)

    def test_missed_unconfirmed_missed_is_not_two_in_a_row(self):
        self.connect()
        self.until(SUNDAY + 4 * 3600)
        self.assertEqual(self.occ()["result"], "missed")
        week2 = SUNDAY + 7 * 86400
        self.cloud.history_status = 500
        self.cloud.at(week2 - 30 * MIN, isConnected=False, apparatusStatus=7)
        self.cloud.at(week2 + 3 * 3600, isConnected=True, apparatusStatus=1)
        self.until(week2 + 8 * 3600)
        self.assertEqual(self.occ(week2)["result"], "unconfirmed")
        self.cloud.history_status = 200
        week3 = week2 + 7 * 86400
        self.until(week3 + 4 * 3600)
        self.assertEqual(self.occ(week3)["result"], "missed")
        self.assertEqual(self.active()["exercise_missed"]["severity"], ap.CHECK)

    def test_a_disconnected_start_is_not_ok(self):
        """A 9-minute run seen connected for only its last 4 minutes: the start is a stale status."""
        self.cloud.history_status = 500
        self.connect()
        self.cloud.at(SUNDAY, isConnected=False, apparatusStatus=3, statusLabel="Exercising")
        self.cloud.at(SUNDAY + 5 * MIN, isConnected=True)
        self.cloud.at(SUNDAY + 9 * MIN, apparatusStatus=1, statusLabel="Ready to run")
        self.until(SUNDAY + 8 * 3600)
        self.assertNotEqual(self.occ()["result"], "ok")
        self.assertEqual(self.phone.keys("exercise:"), [])
        self.assertEqual(self.ok_events(), [])

    def test_a_disconnected_first_read_cant_start_the_run(self):
        """Watched connected from one minute in: the first, disconnected "exercising" read isn't the start."""
        self.cloud.history_status = 500
        self.connect()
        self.cloud.at(SUNDAY, isConnected=False, apparatusStatus=3, statusLabel="Exercising")
        self.cloud.at(SUNDAY + 1 * MIN, isConnected=True)
        self.cloud.at(SUNDAY + 9 * MIN, apparatusStatus=1, statusLabel="Ready to run")
        self.until(SUNDAY + 8 * 3600)
        self.assertNotEqual(self.occ()["result"], "ok")
        self.assertEqual(self.ok_events(), [])

    def _unknown_all_window(self, code):
        """Connected all through the window, but the status was ``code``."""
        self.cloud.history_status = 500
        self.connect()
        self.cloud.at(SUNDAY - 20 * MIN, apparatusStatus=code, statusLabel="")
        self.cloud.at(SUNDAY + 3 * 3600, apparatusStatus=1, statusLabel="Ready to run")
        self.until(SUNDAY + 8 * 3600)
        self.assertEqual(self.occ()["result"], "unconfirmed")
        self.assertNotIn("exercise_missed", self.active())

    def test_unknown_status_reads_never_prove_a_miss(self):
        self._unknown_all_window(0)  # Mobile Link's own "Unknown"

    def test_unrecognised_status_reads_never_prove_a_miss(self):
        self._unknown_all_window(99)  # a code it hasn't used before: parsed as no status

    def test_an_unknown_status_mid_run_cant_fill_the_duration(self):
        """Connected throughout, but Mobile Link said "Unknown" for the middle of the run."""
        self.cloud.history_status = 500
        self.connect()
        self.cloud.at(SUNDAY, apparatusStatus=3, statusLabel="Exercising")
        self.cloud.at(SUNDAY + 2 * MIN, apparatusStatus=0, statusLabel="")
        self.cloud.at(SUNDAY + 7 * MIN, apparatusStatus=3, statusLabel="Exercising")
        self.cloud.at(SUNDAY + 9 * MIN, apparatusStatus=1, statusLabel="Ready to run")
        self.until(SUNDAY + 8 * 3600)
        self.assertNotEqual(self.occ()["result"], "ok")
        self.assertEqual(self.ok_events(), [])

    def test_a_stale_status_across_a_link_gap_cant_fill_the_duration(self):
        """Connected at the start and the end, but the middle of the run was never seen."""
        self.cloud.history_status = 500
        self.connect()
        self.cloud.at(SUNDAY, apparatusStatus=3, statusLabel="Exercising")
        self.cloud.at(SUNDAY + 2 * MIN, isConnected=False)
        self.cloud.at(SUNDAY + 7 * MIN, isConnected=True)
        self.cloud.at(SUNDAY + 9 * MIN, apparatusStatus=1, statusLabel="Ready to run")
        self.until(SUNDAY + 8 * 3600)
        self.assertNotEqual(self.occ()["result"], "ok")
        self.assertEqual(self.phone.keys("exercise:"), [])

    def test_the_same_run_watched_throughout_is_ok(self):
        self.cloud.history_status = 500
        self.connect()
        self.cloud.at(SUNDAY, apparatusStatus=3, statusLabel="Exercising")
        self.cloud.at(SUNDAY + 9 * MIN, apparatusStatus=1, statusLabel="Ready to run")
        self.until(SUNDAY + 8 * 3600)
        self.assertEqual(self.occ()["result"], "ok")


class PacingTests(_ExerciseRig):
    """5-minute polls stay 5 minutes apart however long a pass takes; coverage allows a late wake-up
    but not a skipped poll."""

    def _slow_gaps(self):
        r = [x[0] for x in self.conn.state["exercise"]["reads"] if SUNDAY + 35 * MIN <= x[0] <= SUNDAY + 2 * 3600]
        return [b - a for a, b in zip(r, r[1:])]

    def test_pass_time_doesnt_stretch_the_poll_interval(self):
        self.pass_time = 20.0
        self.connect()
        self.until(SUNDAY + 4 * 3600)
        gaps = self._slow_gaps()
        self.assertTrue(gaps)
        self.assertLessEqual(max(gaps), 300.0 + 1e-6, gaps)

    def test_a_miss_is_proved_with_pass_overhead_and_late_wake_ups(self):
        self.pass_time = 0.15
        lateness = itertools.cycle((0.0, 3.0, 12.0, 25.0, 0.5))
        self.wake_late = lambda: next(lateness)
        self.connect()
        self.until(SUNDAY + 4 * 3600)
        self.assertGreater(max(self._slow_gaps()), 300.0)  # the wake-ups really were late
        self.assertEqual(self.occ()["result"], "missed")
        self.assertIn("exercise_missed", self.active())

    def test_a_skipped_poll_proves_nothing(self):
        self.connect()
        self.until(SUNDAY + 60 * MIN)
        last = self.conn.state["exercise"]["reads"][-1][0]
        self.clock.t = last + 600  # the poll due at last + 300 never happened
        self.until(SUNDAY + 4 * 3600)
        self.assertEqual(self.occ()["result"], "unconfirmed")
        self.assertNotIn("exercise_missed", self.active())


class ParseTests(unittest.TestCase):
    """The exercise day and time is entered and shown in lodge time; occurrences are UTC per date."""

    def test_twelve_and_twenty_four_hour_input(self):
        cases = {"Sun 12:04 PM": (0, 12, 4), "sun 12:04pm": (0, 12, 4), "Sunday 12:04 p.m.": (0, 12, 4),
                 "Sun 12:04": (0, 12, 4), "Sun 12:04 AM": (0, 0, 4), "Sun 0:04": (0, 0, 4),
                 "Mon 7:30 am": (1, 7, 30), "Sat 23:59": (6, 23, 59), "Thurs 1:00 PM": (4, 13, 0),
                 " Tue 09.15 ": (2, 9, 15)}
        for text, want in cases.items():
            self.assertEqual(exercise.parse_local(text), want, text)

    def test_unreadable_input(self):
        for bad in ("", "Sunday", "12:04 PM", "Sun 25:00", "Sun 13:00 PM", "Sun 0:04 AM", "Sun 12:60",
                    "Su 12:04", "T 12:04", "Funday 12:04", "Sun 12", "Sun 12:04 XM"):
            self.assertIsNone(exercise.parse_local(bad), bad)
            self.assertIsNone(exercise.parse_configured(bad, PHOENIX), bad)

    def test_shown_back_in_twelve_hour_form(self):
        for text, shown in (("Sun 12:04", "Sun 12:04 PM"), ("sun 0:04", "Sun 12:04 AM"),
                            ("Sat 23:59", "Sat 11:59 PM"), ("mon 7:05 am", "Mon 7:05 AM")):
            self.assertEqual(exercise.format_local(*exercise.parse_local(text)), shown)
        self.assertEqual(words.EXERCISE_SCHEDULE_PLACEHOLDER, "Sun 12:02 PM")
        self.assertEqual(words.EXERCISE_SCHEDULE_ERROR, "Use a day and a time, like Sun 12:02 PM.")

    def _round_trip(self, tz, text, start, weeks):
        s = exercise.parse_configured(text, tz)
        got = exercise.occurrences(s, start, start + weeks * 7 * 86400)
        self.assertEqual(len(got), weeks)
        for t in got:
            local = dt.datetime.fromtimestamp(t, tz)
            self.assertEqual(exercise.format_local((local.weekday() + 1) % 7, local.hour, local.minute),
                             exercise.format_local(*exercise.parse_local(text)))
        return got

    def test_round_trip_sun_peaks_fixed_utc_minus_7(self):
        got = self._round_trip(PHOENIX, "Sun 12:04 PM", ts(2026, 1, 1), 52)
        self.assertEqual(got[0], ts(2026, 1, 4, 19, 4))
        self.assertTrue(all(b - a == 7 * 86400 for a, b in zip(got, got[1:])))  # no DST: always 19:04 UTC
        self.assertIn(SUNDAY, got)

    def test_round_trip_across_daylight_saving(self):
        got = self._round_trip(VANCOUVER, "Sun 12:04 PM", ts(2025, 1, 1), 52)
        utc = {dt.datetime.fromtimestamp(t, UTC).strftime("%H:%M") for t in got}
        self.assertEqual(utc, {"20:04", "19:04"})  # PST and PDT, same wall clock
        self.assertIn(ts(2025, 3, 9, 19, 4), got)  # the spring-forward Sunday, already PDT at noon
        self.assertIn(ts(2025, 11, 2, 20, 4), got)  # the fall-back Sunday, PST again

    def test_a_time_in_the_spring_forward_gap_still_happens_once(self):
        got = exercise.occurrences(exercise.parse_configured("Sun 2:30 AM", VANCOUVER),
                                   ts(2025, 3, 8), ts(2025, 3, 10))
        self.assertEqual(len(got), 1)

    def test_occurrences_are_weekly(self):
        s = exercise.parse_configured("Sun 19:04", UTC)
        got = exercise.occurrences(s, SUNDAY - 1, SUNDAY + 15 * 86400)
        self.assertEqual(got, [SUNDAY, SUNDAY + 7 * 86400, SUNDAY + 14 * 86400])
        self.assertEqual(ts(2026, 12, 13, 19, 4), SUNDAY)


LOS_ANGELES = ZoneInfo("America/Los_Angeles")  # Mercer Island: DST ends Sun 2026-11-01, starts Sun 2026-03-08

#: The Sun Peaks unit's schedule read (2026-12-09): weekly, Sunday, "timeUtc" 12:02. That's the
#: controller's clock, not UTC: its status history shows every exercise starting 19:01-19:02 UTC.
SP_VENDOR = {"scheduleIsSet": True, "interval": 0, "day": 0, "timeUtc": "12:02"}
SP_HISTORY_STARTS = [ts(2026, 11, 1, 19, 1, 35), ts(2026, 11, 8, 19, 1, 39), ts(2026, 11, 15, 19, 1, 46),
                     ts(2026, 11, 22, 19, 1, 52), ts(2026, 11, 29, 19, 1, 55), ts(2026, 12, 6, 19, 1, 54)]
SP_DUE = ts(2026, 12, 13, 19, 2)  # Sun Dec 13, 12:02 PM MST


class VendorWallTimeTests(unittest.TestCase):
    """Mobile Link's ``timeUtc`` is wall time on the controller (site time); occurrences follow the site zone."""

    def test_sun_peaks_schedule_matches_its_history(self):
        s = client.parse_schedule(SP_VENDOR)
        got = exercise.occurrences(s, ts(2026, 10, 30), ts(2026, 12, 21), tz=PHOENIX)
        for start in SP_HISTORY_STARTS:
            self.assertTrue(any(abs(start - d) <= 2 * MIN for d in got), dt.datetime.fromtimestamp(start, UTC))
        self.assertIn(SP_DUE, got)
        self.assertNotIn(ts(2026, 12, 13, 12, 2), got)  # never read as UTC (that's 5:02 AM at the lodge)

    def test_sun_peaks_next_exercise_is_sunday_12_02_pm_mst(self):
        ex = exercise.Exercise({}, tz=PHOENIX)
        ex.set_vendor_schedule(client.parse_schedule(SP_VENDOR), ts(2026, 12, 9, 6))
        nxt = ex.next_due(ts(2026, 12, 9, 6))
        self.assertEqual(nxt, SP_DUE)
        local = dt.datetime.fromtimestamp(nxt, PHOENIX)
        self.assertEqual(local.strftime("%a %b %d"), "Sun Dec 13")
        self.assertEqual(words.clock(nxt, PHOENIX), "12:02 PM MST")

    def test_a_daylight_saving_zone_keeps_the_wall_time_across_both_transitions(self):
        s = client.parse_schedule(SP_VENDOR)
        got = exercise.occurrences(s, ts(2026, 2, 20), ts(2026, 11, 20), tz=LOS_ANGELES)
        self.assertEqual({dt.datetime.fromtimestamp(t, LOS_ANGELES).strftime("%a %H:%M") for t in got},
                         {"Sun 12:02"})
        self.assertIn(ts(2026, 3, 1, 20, 2), got)  # PST
        self.assertIn(ts(2026, 3, 8, 19, 2), got)  # spring-forward Sunday: PDT by noon
        self.assertIn(ts(2026, 10, 25, 19, 2), got)  # PDT
        self.assertIn(ts(2026, 11, 1, 20, 2), got)  # fall-back Sunday: PST again by noon
        self.assertIn(ts(2026, 11, 8, 20, 2), got)
        self.assertTrue(all(b - a in (7 * 86400 - 3600, 7 * 86400, 7 * 86400 + 3600) for a, b in zip(got, got[1:])))

    def test_monthly_and_biweekly_use_the_site_date(self):
        monthly = client.parse_schedule({"scheduleIsSet": True, "interval": 2, "day": 1, "timeUtc": "23:30"})
        got = exercise.occurrences(monthly, ts(2026, 12, 1), ts(2027, 1, 3), tz=PHOENIX)
        self.assertEqual(got, [ts(2026, 12, 2, 6, 30), ts(2027, 1, 2, 6, 30)])  # the 1st at 11:30 PM MST
        biweekly = client.parse_schedule(dict(SP_VENDOR, interval=1))
        got = exercise.occurrences(biweekly, ts(2026, 12, 1), ts(2027, 1, 1), SP_DUE, tz=PHOENIX)
        self.assertEqual(got, [SP_DUE, SP_DUE + 14 * 86400])


class SunPeaksExerciseTests(_ExerciseRig):
    """End to end at the lodge zone: the vendor's 12:02 is judged at 19:02 UTC, not 12:02 UTC."""

    def setUp(self):
        super().setUp()
        self.cloud.schedule = dict(SP_VENDOR)
        self.conn.tz = PHOENIX

    def test_the_real_schedule_confirms_the_real_exercise(self):
        key = self.connect()
        self.assertEqual(self.conn.exercise.next_due(self.clock.t), SP_DUE)
        self.run_exercise(SP_DUE - 6, minutes=13)  # starts a few seconds early, like the history shows
        self.until(SP_DUE + 4 * 3600)
        o = self.occ(SP_DUE)
        self.assertEqual(o["result"], "ok")
        self.assertEqual(self.values(key)["exercise_result"], "ok")
        self.assertNotIn("exercise_missed", self.active())
        self.assertEqual(self.phone.keys("engine_"), [])  # the exercise isn't an unscheduled run
        self.assertEqual(self.conn.exercise.next_due(self.clock.t), SP_DUE + 7 * 86400)
        self.assertNotIn(str(int(ts(2026, 12, 13, 12, 2))), self.conn.state["exercise"]["occ"])


class SampleWallTimeTests(unittest.TestCase):
    """The sample generator behaves like a controller: it exercises at 12:02 site time in any zone."""

    def _run(self, tz, due):
        import shutil
        import tempfile

        from bdh_sdk.testing import FakeAppliances

        from . import rig

        rig._ensure_extension()
        d = tempfile.mkdtemp(prefix="generac-test-")
        self.addCleanup(shutil.rmtree, d, True)
        clock = rig.Clock(due - 2 * 86400)
        phone = rig.Phone()
        hub = FakeAppliances("generac")
        cm = hub.installed()
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        settings = {"exercise_mode": "unavailable", "vendor": "sample"}
        conn = worker.Connector(clock=clock, data=d, settings=lambda k, dflt: settings.get(k, dflt), tz=tz,
                                send=phone, durable=False)
        conn.pass_once()
        hub.connect("sample-100001")
        conn.next_register = 0
        while clock.t < due + 4 * 3600:
            started = clock.t
            wait = conn.pass_once()
            clock.advance(worker.next_wait(started, wait, clock.t))
        return conn.state["exercise"]["occ"]

    def test_sun_peaks(self):
        occ = self._run(PHOENIX, SP_DUE)
        self.assertEqual(occ[str(int(SP_DUE))]["result"], "ok")

    def test_mercer_island(self):
        due = ts(2026, 12, 13, 20, 2)  # 12:02 PM PST
        occ = self._run(LOS_ANGELES, due)
        self.assertEqual(occ[str(int(due))]["result"], "ok")


WRONG = ts(2026, 12, 13, 12, 2)  # 0.1.0b2's reading of the Sun Peaks schedule: 12:02 UTC, 5:02 AM at the lodge


class LedgerMigrationTests(_ExerciseRig):
    """A ledger written by 0.1.0b2 (vendor time read as UTC) is corrected once, on upgrade, exercise data only.

    Phase 1 runs with the site zone at UTC, which places the vendor's 12:02 exactly where 0.1.0b2 did;
    the ledger is then put in 0.1.0b2's format (no marker, no stamps) and the connector restarts at the
    lodge zone, as the upgrade does.
    """

    zone = PHOENIX

    def setUp(self):
        super().setUp()
        self.cloud.schedule = dict(SP_VENDOR)

    def make(self):
        conn = super().make()
        conn.tz = self.zone
        return conn

    def _as_b2(self):
        ex = self.conn.state["exercise"]
        ex.pop("ledger", None)
        for o in ex["occ"].values():
            o.pop("v", None)
        self.conn.save()

    def _upgrade(self):
        self.zone = PHOENIX
        self._as_b2()
        return self.restart()

    def test_the_old_wrong_time_miss_is_retired_and_the_real_exercise_judged(self):
        self.zone = UTC
        self.conn.tz = UTC
        self.connect()
        self.until(SP_DUE - 2 * 3600)
        self.assertEqual(self.occ(WRONG)["result"], "missed")  # what 0.1.0b2 did at the lodge
        self.assertIn("exercise_missed", self.active())
        self.conn.state["exercise"]["anchor"] = WRONG
        self._upgrade()
        self.run_exercise(SP_DUE - 6, minutes=13)
        self.until(SP_DUE + 4 * 3600)
        occ = self.conn.state["exercise"]["occ"]
        self.assertNotIn(str(int(WRONG)), occ)
        self.assertEqual(self.occ(SP_DUE)["result"], "ok")
        self.assertNotIn("exercise_missed", self.active())
        self.assertEqual(self.conn.state["exercise"]["ledger"], exercise.LEDGER)
        self.assertEqual(self.conn.state["exercise"]["anchor"], SP_DUE)
        self.assertEqual(self.phone.keys("exercise:"), ["exercise:2026-12-13"])

    def test_two_occurrences_claiming_one_run_leave_one_result_and_one_note(self):
        self.zone = UTC
        self.conn.tz = UTC
        self.connect()
        self.phone.up = False  # 0.1.0b2's note for it is still queued at the upgrade
        self.run_exercise(SP_DUE - 6, minutes=13)
        self.until(SP_DUE + 3 * 3600)
        wrong = self.occ(WRONG)
        self.assertEqual((wrong["result"], wrong.get("ok_late")), ("ok", True))  # the 5:02 AM check took the 12:02 run
        self.assertEqual(self.conn.state["exercise"]["anchor"], WRONG)
        self.assertEqual([n["key"] for n in self.conn.state["notes"]["outbox"] if n["key"].startswith("exercise:")],
                         ["exercise:2026-12-13"])
        self.conn.state["events"].append({"kind": "exercise_completed", "at": SP_DUE,
                                          "data": {"due_at": WRONG, "result": "ok"}})
        self.conn.save()
        self.phone.up = True
        conn = self._upgrade()
        n = len(self.events("exercise_completed"))
        conn.pass_once()
        self.assertFalse([e for e in conn.state["events"] if e["data"].get("due_at") == WRONG])
        self.until(SP_DUE + 6 * 3600)
        self.assertNotIn(str(int(WRONG)), conn.state["exercise"]["occ"])
        right = self.occ(SP_DUE)
        self.assertEqual(right["result"], "ok")
        self.assertAlmostEqual(right["started_at"], SP_DUE - 6, delta=2 * MIN)
        self.assertEqual(conn.state["exercise"]["anchor"], SP_DUE)
        self.assertEqual(self.phone.keys("exercise:"), ["exercise:2026-12-13"])  # exactly one note
        body = next(n["body"] for n in self.phone.sent if n["key"].startswith("exercise:"))
        self.assertIn("12:01", body)  # written at the lodge's time, not 0.1.0b2's queued UTC copy (7:01 PM)
        self.assertEqual(self.phone.keys("engine_"), [])  # 0.1.0b2 took the exercise for an unscheduled run
        after = self.events("exercise_completed")[n:]
        self.assertEqual([e["data"]["due_at"] for e in after], [SP_DUE])
        self.assertNotIn("exercise_missed", self.active())

    def test_it_runs_once_and_again_only_for_entries_an_older_version_added(self):
        self.connect()
        self.run_exercise(SP_DUE - 6, minutes=13)
        self.until(SP_DUE + 4 * 3600)
        ex = self.conn.state["exercise"]
        self.assertEqual(ex["ledger"], exercise.LEDGER)
        before = {k: dict(o) for k, o in ex["occ"].items()}
        self.restart().pass_once()
        self.assertEqual(self.conn.state["exercise"]["occ"], before)  # nothing re-checked or changed
        # A rollback to 0.1.0b2 adds its wrong-time entries (unstamped) next to ours; upgrading again retires them.
        nxt = WRONG + 7 * 86400
        self.conn.state["exercise"]["occ"][str(int(nxt))] = {"due": nxt, "result": "missed", "decided_at": nxt}
        self.conn.save()
        conn = self.restart()
        conn.pass_once()
        self.assertNotIn(str(int(nxt)), conn.state["exercise"]["occ"])
        self.assertEqual(conn.state["exercise"]["occ"][str(int(SP_DUE))]["result"], "ok")
        self.assertEqual(conn.state["exercise"]["anchor"], SP_DUE)

    def test_a_wrong_anchor_falls_back_to_the_latest_valid_exercise(self):
        self.connect()
        self.run_exercise(SP_DUE - 6, minutes=13)
        self.until(SP_DUE + 4 * 3600)
        ex = self.conn.state["exercise"]
        ex["anchor"] = WRONG + 7 * 86400  # 0.1.0b2 took a later run at its wrong time as the bi-weekly anchor
        ex["occ"][str(int(WRONG + 7 * 86400))] = {"due": WRONG + 7 * 86400, "result": "ok"}
        self.conn.save()
        conn = self.restart()
        conn.exercise  # noqa: B018 - building it runs the migration
        self.assertEqual(conn.state["exercise"]["anchor"], SP_DUE)

    def test_older_weeks_are_not_backfilled_after_the_upgrade(self):
        self.zone = UTC
        self.conn.tz = UTC
        self.connect()
        self.until(SP_DUE + 14 * 86400 + 3 * 3600)  # three Sundays under the old reading, none watched at 12:02 MST
        self._upgrade()
        self.until(SP_DUE + 14 * 86400 + 6 * 3600)
        dues = sorted(o["due"] for o in self.conn.state["exercise"]["occ"].values())
        self.assertEqual(dues, [SP_DUE + 14 * 86400])  # only one recent enough to judge from what's still held
        self.assertNotIn("exercise_unconfirmed", self.active())
        self.assertNotIn("exercise_missed", self.active())

    def test_it_touches_exercise_data_only(self):
        self.zone = UTC
        self.conn.tz = UTC
        self.connect()
        self.cloud.at(self.clock.t + 60, apparatusStatus=5, statusLabel="Fault")
        self.until(SP_DUE - 2 * 3600)
        self.assertIn("fault", self.active())
        auth = Path(self.dir) / "auth_state.json"
        auth_before = auth.read_text(encoding="utf-8") if auth.exists() else None
        keep = {k: copy.deepcopy(self.conn.state.get(k)) for k in ("signals", "accepted", "epoch", "bound", "listed")}
        self._upgrade()
        self.conn.exercise  # noqa: B018 - building it runs the migration
        self.assertEqual(auth.read_text(encoding="utf-8") if auth.exists() else None, auth_before)
        for k, v in keep.items():
            self.assertEqual(self.conn.state.get(k), v, k)
        self.assertNotIn(str(int(WRONG)), self.conn.state["exercise"]["occ"])


def _feed(ex, t0, t1, run=None, skip=None):
    """Connected reads every minute over [t0, t1], judged as they come: Ready, or exercising during ``run``
    (start, minutes); none during ``skip`` (a, b)."""
    t = t0
    while t <= t1:
        if not (skip and skip[0] <= t <= skip[1]):
            st = 3 if run and run[0] <= t < run[0] + run[1] * MIN else 1
            ex.on_read(t, st, True)
            ex.step(t)
        t += MIN


class DaylightSavingVerdictTests(unittest.TestCase):
    """Times that don't exist or happen twice (America/Los_Angeles 2026), for vendor and manual schedules alike."""

    GAP_DAY = ts(2026, 3, 8)  # 2:00-3:00 AM doesn't exist
    FOLD_EARLY = ts(2026, 11, 1, 8, 30)  # 1:30 AM PDT
    FOLD_LATE = ts(2026, 11, 1, 9, 30)  # 1:30 AM PST

    def setUp(self):
        exercise._logged.clear()

    def _ex(self, kind, hhmm, t0):
        if kind == "vendor":
            ex = exercise.Exercise({}, tz=LOS_ANGELES)
            ex.set_vendor_schedule(client.parse_schedule({"scheduleIsSet": True, "interval": 0, "day": 0,
                                                          "timeUtc": hhmm}), t0)
        else:
            ex = exercise.Exercise({}, "configured", f"Sun {hhmm}", tz=LOS_ANGELES)
        ex.start_watching(t0)
        return ex

    def test_a_time_in_the_spring_forward_gap_gets_no_verdict(self):
        for kind in ("vendor", "manual"):
            with self.subTest(kind):
                exercise._logged.clear()
                ex = self._ex(kind, "02:30", self.GAP_DAY + 8 * 3600)
                with self.assertLogs("generac.connector.exercise", "WARNING") as logs:
                    _feed(ex, self.GAP_DAY + 8 * 3600, self.GAP_DAY + 15 * 3600)  # fully watched, no run
                self.assertEqual(ex.s["occ"], {})  # never a miss
                self.assertNotIn("exercise_missed", {c for c, s in ex.signals(LOS_ANGELES, self.GAP_DAY + 15 * 3600)
                                                     .items() if s.active})
                self.assertEqual(sum("doesn't exist" in m for m in logs.output), 1)
                self.assertIsNone(ex.latest(self.GAP_DAY + 15 * 3600))
                # The next Sunday, the same watching and no run is a miss: the gap was the only exemption.
                nxt = ts(2026, 3, 15, 9, 30)  # 2:30 AM PDT
                _feed(ex, nxt - 3600, nxt + 3 * 3600)
                self.assertEqual(ex.s["occ"][str(int(nxt))]["result"], "missed")
                self.assertEqual(ex.next_due(self.GAP_DAY), nxt)  # the gap day isn't offered as the next one

    def test_a_repeated_time_is_one_occurrence_watched_at_both_instants(self):
        for kind in ("vendor", "manual"):
            for at in (self.FOLD_EARLY, self.FOLD_LATE):
                with self.subTest(kind=kind, run_at=at):
                    ex = self._ex(kind, "01:30", self.FOLD_EARLY - 3600)
                    _feed(ex, self.FOLD_EARLY - 3600, self.FOLD_LATE + 3 * 3600, run=(at, 12))
                    self.assertEqual(list(ex.s["occ"]), [str(int(self.FOLD_EARLY))])
                    o = ex.s["occ"][str(int(self.FOLD_EARLY))]
                    self.assertEqual(o["alts"], [self.FOLD_LATE])
                    self.assertEqual(o["result"], "ok")
                    self.assertAlmostEqual(o["started_at"], at, delta=STEP_S)

    def test_a_repeated_time_is_missed_only_when_both_instants_were_watched(self):
        for kind in ("vendor", "manual"):
            with self.subTest(kind):
                ex = self._ex(kind, "01:30", self.FOLD_EARLY - 3600)
                _feed(ex, self.FOLD_EARLY - 3600, self.FOLD_EARLY + 2 * 3600 + 10 * MIN)
                o = ex.s["occ"][str(int(self.FOLD_EARLY))]
                self.assertEqual(o["result"], "pending")  # the later 1:30 AM's window is still open
                _feed(ex, self.FOLD_EARLY + 2 * 3600 + 11 * MIN, self.FOLD_LATE + 3 * 3600)
                self.assertEqual(o["result"], "missed")
            with self.subTest(kind + ", the later instant unwatched"):
                ex = self._ex(kind, "01:30", self.FOLD_EARLY - 3600)
                _feed(ex, self.FOLD_EARLY - 3600, self.FOLD_LATE + 4 * 3600,
                      skip=(self.FOLD_LATE + 65 * MIN, self.FOLD_LATE + 90 * MIN))  # after the earlier window closed
                self.assertEqual(ex.s["occ"][str(int(self.FOLD_EARLY))]["result"], "unconfirmed")

    def test_deadlines_run_from_the_latest_candidate_time(self):
        """An edit moves a check whose window is open: it waits for the new time and confirms the run there."""
        t0 = ts(2026, 12, 13, 11)
        sched = {"scheduleIsSet": True, "interval": 0, "day": 0}
        ex = exercise.Exercise({}, tz=UTC)
        ex.set_vendor_schedule(client.parse_schedule(dict(sched, timeUtc="12:00")), t0)
        ex.start_watching(t0)
        _feed(ex, t0, ts(2026, 12, 13, 12, 5))
        ex.set_vendor_schedule(client.parse_schedule(dict(sched, timeUtc="16:00")), ts(2026, 12, 13, 12, 5))
        o = ex.s["occ"][str(int(ts(2026, 12, 13, 12)))]
        self.assertEqual(o["alts"], [ts(2026, 12, 13, 16)])
        seen = set()
        t = ts(2026, 12, 13, 12, 6)
        while t <= ts(2026, 12, 13, 19):
            _feed(ex, t, t, run=(ts(2026, 12, 13, 16), 12))
            seen.add(o["result"])
            t += MIN
        self.assertEqual(o["result"], "ok")
        self.assertEqual(seen, {"pending", "ok"})  # never "unconfirmed" before the new time came


STEP_S = 2 * MIN


class SiteZoneTests(_ExerciseRig):
    """Schedule verdicts wait for a known site zone; UTC stands in for display only. A site set to UTC is known."""

    def setUp(self):
        self._zone = None
        super().setUp()
        exercise._logged.clear()

    def make(self):
        conn = super().make()
        conn.tz = None  # the hub's Location setting decides
        return conn

    def set_zone(self, name):
        from unittest import mock

        from bdh_sdk.location import Location

        if self._zone:
            self._zone.stop()
        self._zone = mock.patch("bdh_sdk.location.location",
                                return_value=None if name is None else Location(timezone=name))
        self._zone.start()

    def tearDown(self):
        if self._zone:
            self._zone.stop()
            self._zone = None
        super().tearDown()

    def _no_verdicts(self, name):
        self.set_zone(name)
        key = self.connect()
        self.until(SUNDAY + 4 * 3600)  # fully watched, no run: a miss at a known zone
        self.assertEqual(self.conn.state["exercise"]["occ"], {})
        self.assertEqual(self.signals("exercise_missed"), [])  # neither raised nor cleared
        self.assertIsNone(self.values(key).get("next_exercise_at"))
        self.assertEqual(self.conn.zone(), (UTC, False))

    def test_a_missing_zone_decides_nothing(self):
        self._no_verdicts(None)

    def test_an_invalid_zone_decides_nothing(self):
        self._no_verdicts("Mars/Olympus_Mons")

    def test_a_site_set_to_utc_is_known(self):
        self.set_zone("UTC")
        self.connect()
        self.until(SUNDAY + 4 * 3600)
        self.assertEqual(self.occ()["result"], "missed")
        self.assertIn("exercise_missed", self.active())

    def test_verdicts_resume_once_the_location_appears(self):
        self.cloud.schedule = dict(SP_VENDOR)
        self.set_zone(None)
        key = self.connect()
        self.until(SP_DUE - 3600)
        self.assertEqual(self.conn.state["exercise"]["occ"], {})
        self.set_zone("America/Phoenix")
        self.run_exercise(SP_DUE - 6, minutes=13)
        self.until(SP_DUE + 4 * 3600)
        self.assertEqual(self.occ(SP_DUE)["result"], "ok")
        self.assertEqual(self.values(key)["next_exercise_at"], SP_DUE + 7 * 86400)
        self.assertEqual([o["due"] for o in self.conn.state["exercise"]["occ"].values()], [SP_DUE])

    def test_losing_the_zone_leaves_exercise_alerts_as_they_are(self):
        self.set_zone("UTC")
        self.connect()
        self.until(SUNDAY + 4 * 3600)
        self.assertIn("exercise_missed", self.active())
        sent = len(self.signals("exercise_missed"))
        self.set_zone(None)
        out = SUNDAY + 3 * 86400  # mid-week: a run we can't place against the exercise time
        self.cloud.at(out, apparatusStatus=2, statusLabel="Running")
        self.cloud.at(out + 20 * MIN, apparatusStatus=1, statusLabel="Ready to run")
        self.run_exercise(SUNDAY + 7 * 86400)
        self.until(SUNDAY + 7 * 86400 + 4 * 3600)
        self.assertEqual(len([s for s in self.signals("exercise_missed")[sent:] if not s["active"]]), 0)
        self.assertIn("exercise_missed", self.active())  # not cleared on a guess
        self.assertEqual(self.phone.keys("engine_"), [])  # can't tell it's outside the exercise time: no note
        kinds = [e["data"].get("run_kind") for e in self.events("run_recorded")]
        self.assertEqual(kinds, ["run"])  # recorded, never claimed as an exercise-window run
        self.set_zone("UTC")
        self.until(SUNDAY + 7 * 86400 + 6 * 3600)
        self.assertEqual(self.occ(SUNDAY + 7 * 86400)["result"], "ok")  # judged once the zone is back
        self.assertNotIn("exercise_missed", self.active())

    def test_b2_output_queued_at_the_upgrade_waits_for_the_ledger_update(self):
        """Restart from 0.1.0b2 with its exercise output still queued, the zone missing, then the zone back."""
        self.cloud.schedule = dict(SP_VENDOR)
        self.set_zone("UTC")  # places the vendor's 12:02 where 0.1.0b2 did
        key = self.connect()
        self.phone.up = False  # 0.1.0b2's notes are still queued at the upgrade
        self.run_exercise(SP_DUE - 6, minutes=13)
        self.until(SP_DUE + 3 * 3600)
        self.assertEqual(self.occ(WRONG)["result"], "ok")  # the 5:02 AM check took the 12:02 run
        st = self.conn.state
        self.assertEqual([n["key"] for n in st["notes"]["outbox"] if n["key"].startswith("exercise:")],
                         ["exercise:2026-12-13"])
        st["notes"]["outbox"].append({"key": f"engine_stop:{int(SP_DUE - 6)}", "title": "Generator stopped",
                                      "body": "b2", "at": SP_DUE + 13 * MIN, "epoch": st.get("epoch"),
                                      "setting": "confirm_power_back", "priority": "low", "cutoff": True})
        st["events"] += [{"kind": "exercise_completed", "at": SP_DUE, "data": {"due_at": WRONG, "result": "ok"}},
                         {"kind": "run_recorded", "at": SP_DUE + 13 * MIN,
                          "data": {"started_at": SP_DUE - 6, "ended_at": SP_DUE + 13 * MIN, "minutes": 13.1,
                                   "run_kind": "run", "start_seen": True}}]
        ex = st["exercise"]
        ex.pop("ledger", None)
        for o in ex["occ"].values():
            o.pop("v", None)
        self.conn.save()
        self.phone.up = True
        self.set_zone(None)
        mark = len(self.hub.reports)
        conn = self.restart()
        t0 = self.clock.t
        self.cloud.at(t0 + 30 * MIN, apparatusStatus=5, statusLabel="Fault")  # unrelated: must not wait
        self.cloud.at(t0 + 90 * MIN, apparatusStatus=1, statusLabel="Ready to run")
        self.until(t0 + 2 * 3600)
        held = self.hub.reports[mark:]
        self.assertEqual(self.phone.sent, [])  # no exercise or run note at the wrong time
        self.assertEqual([r for r in held if r["op"] == "event" and r["kind"] in ("exercise_completed",
                                                                                  "run_recorded")], [])
        self.assertTrue([r for r in held if r["op"] == "report"])  # readings keep flowing...
        self.assertEqual({r["values"]["exercise_due_at"] for r in held if r["op"] == "report"}, {None})  # ...not the old due
        faults = [r["signal"]["active"] for r in held if r["op"] == "signal" and r["signal"]["code"] == "fault"]
        self.assertEqual(faults[:1] + faults[-1:], [True, False])  # problem alerts raised and cleared meanwhile
        self.assertNotIn("ledger", conn.state["exercise"])
        mark = len(self.hub.reports)
        self.set_zone("America/Phoenix")
        self.until(t0 + 3 * 3600)
        after = self.hub.reports[mark:]
        self.assertEqual(conn.state["exercise"]["ledger"], exercise.LEDGER)
        self.assertEqual(self.occ(SP_DUE)["result"], "ok")
        self.assertEqual(self.phone.keys("exercise:"), ["exercise:2026-12-13"])  # the corrected one, not suppressed
        self.assertIn("12:01", self.phone.sent[0]["body"])
        self.assertEqual(self.phone.keys("engine_"), [])
        done = [r["data"]["due_at"] for r in after if r["op"] == "event" and r["kind"] == "exercise_completed"]
        self.assertEqual(done, [SP_DUE])
        kinds = [r["data"]["run_kind"] for r in after if r["op"] == "event" and r["kind"] == "run_recorded"]
        self.assertEqual(kinds, ["exercise_window"])
        self.assertEqual(self.values(key)["exercise_due_at"], SP_DUE)
        self.assertNotIn(WRONG, {r["values"]["exercise_due_at"] for r in after if r["op"] == "report"})


if __name__ == "__main__":
    unittest.main()
