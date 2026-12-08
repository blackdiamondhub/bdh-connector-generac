"""Weekly exercise confirmation on a fake clock (plan §4), through the worker and the fake cloud.

The fake's schedule (fixtures/exercise_schedule.json) is weekly, Sunday 19:04 UTC.
"""

import unittest

from bdh_sdk import appliances as ap

from generac.connector import exercise

from .rig import SUNDAY, Rig, ts

MIN = 60


class ExerciseTests(Rig):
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
        self.settings.update(exercise_mode="configured", exercise_schedule="Sun 19:04")
        self.connect()
        self.until(SUNDAY + 4 * 3600)
        self.assertEqual(self.occ()["result"], "missed")

    def test_no_schedule_set_at_generac_is_a_check(self):
        self.cloud.schedule = {"scheduleIsSet": False}
        self.connect()
        self.run_for(600)
        self.assertEqual(self.active()["exercise_unscheduled"]["severity"], ap.CHECK)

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


class ParseTests(unittest.TestCase):
    def test_configured_schedule_text(self):
        s = exercise.parse_configured("Sun 19:04")
        self.assertEqual((s.interval, s.day, s.time_utc), (0, 0, "19:04"))
        for bad in ("", "Sunday", "Sun 25:00", "19:04"):
            self.assertIsNone(exercise.parse_configured(bad))

    def test_occurrences_are_weekly(self):
        s = exercise.parse_configured("Sun 19:04")
        got = exercise.occurrences(s, SUNDAY - 1, SUNDAY + 15 * 86400)
        self.assertEqual(got, [SUNDAY, SUNDAY + 7 * 86400, SUNDAY + 14 * 86400])
        self.assertEqual(ts(2026, 12, 13, 19, 4), SUNDAY)


if __name__ == "__main__":
    unittest.main()
