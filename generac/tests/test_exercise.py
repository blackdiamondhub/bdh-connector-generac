"""Weekly exercise confirmation on a fake clock (plan §4), through the worker and the fake cloud.

The fake's schedule (fixtures/exercise_schedule.json) is weekly, Sunday 19:04 on the controller's
clock. Mobile Link calls that field ``timeUtc`` but it is site wall time; the rig's site zone is
UTC, so the rig's exercise is at 19:04 UTC.
"""

import datetime as dt
import itertools
import unittest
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


if __name__ == "__main__":
    unittest.main()
