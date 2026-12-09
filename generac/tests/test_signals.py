"""Signals from details reads (plan §3.2-§3.3), through the worker on a fake clock.

Stefan's readiness rule: anything other than Ready / Running / Exercising that
means it won't start is URGENT, after 2 consecutive reads. Readiness unknown
(comms) is the device_link path, never urgent.
"""

import unittest

from bdh_sdk import appliances as ap

from generac.connector import signals

from .rig import Rig, ts


class ReadinessTests(Rig):
    start = ts(2026, 12, 9, 2)  # a Wednesday night: urgent signals are raised at any hour

    def test_a_fault_is_urgent_after_two_reads(self):
        self.connect()
        self.cloud.at(self.clock.t, apparatusStatus=5, alarmEcodeLabel="Overcrank")
        self.conn.pass_once()
        self.assertNotIn("fault", self.active())  # one read: not yet
        self.clock.advance(300)
        self.conn.pass_once()
        s = self.active()["fault"]
        self.assertEqual((s["severity"], s["family"]), (ap.CRITICAL, ap.VENDOR_ALARM))
        self.assertIn("Overcrank", s["text"])
        self.assertEqual(s["explains"], ["exercise"])

    def test_one_odd_read_raises_nothing(self):
        self.connect()
        self.cloud.at(self.clock.t, apparatusStatus=5)
        self.cloud.at(self.clock.t + 200, apparatusStatus=1)
        self.run_for(3600)
        self.assertEqual([s for s in self.signals("fault") if s["active"]], [])

    def test_switched_off_is_urgent_in_the_readiness_family(self):
        self.connect()
        self.cloud.at(self.clock.t, apparatusStatus=8, statusLabel="Switched off")
        self.run_for(900)
        s = self.active()["switched_off"]
        self.assertEqual((s["severity"], s["family"]), (ap.CRITICAL, "readiness"))

    def test_back_in_auto_clears_after_two_good_reads(self):
        self.connect()
        self.cloud.at(self.clock.t, apparatusStatus=8)
        self.cloud.at(self.clock.t + 1800, apparatusStatus=1)
        self.run_for(3600)
        self.assertNotIn("switched_off", self.active())

    def test_a_battery_or_charger_warning_is_urgent(self):
        self.connect()
        for label in ("Low Battery", "Battery Problem", "Charger Warning", "charger missing ac"):
            with self.subTest(label=label):
                self.cloud.at(self.clock.t, apparatusStatus=4, alarmEcodeLabel=label, showWarning=True)
                self.run_for(900)
                self.assertEqual(self.active()["warning"]["severity"], ap.CRITICAL)

    def test_other_warnings_are_problems_and_unlabelled_stays_a_problem(self):
        self.connect()
        for label in ("Low Fuel Pressure", None):
            with self.subTest(label=label):
                self.cloud.at(self.clock.t, apparatusStatus=4, alarmEcodeLabel=label, showWarning=True)
                self.run_for(900)
                self.assertEqual(self.active()["warning"]["severity"], ap.PROBLEM)

    def test_the_warning_flag_while_ready_is_a_check(self):
        self.connect()
        self.cloud.at(self.clock.t, showWarning=True, alarmEcodeLabel="Service soon")
        self.run_for(900)
        s = self.active()["warning"]
        self.assertEqual(s["severity"], ap.CHECK)
        self.assertIn("will still start", s["text"])

    def test_comms_loss_is_never_urgent(self):
        self.connect()
        self.cloud.at(self.clock.t, apparatusStatus=7, isConnected=False)
        self.run_for(25 * 60)
        self.assertNotIn("device_link", self.active())
        self.run_for(10 * 60)
        self.assertEqual(self.active()["device_link"]["severity"], ap.CHECK)
        self.run_for(6 * 3600)
        self.assertEqual(self.active()["device_link"]["severity"], ap.PROBLEM)
        self.assertFalse(any(s["severity"] == ap.CRITICAL for s in self.signals()))

    def test_no_signal_ever_claims_a_power_outage_without_vendor_evidence(self):
        # utility_lost is never known from Mobile Link today, so a stop or not-running can't be "outage".
        self.connect()
        self.cloud.at(self.clock.t, apparatusStatus=2)
        self.cloud.at(self.clock.t + 3600, apparatusStatus=1)
        self.run_for(3 * 3600)
        self.assertEqual(self.signals("outage_not_running"), [])


class UrgentIncidentHoldTests(Rig):
    """Finding 6: losing contact never clears an urgent incident; only Ready (or a real run) does."""

    start = ts(2026, 12, 9, 2)

    def _hold_through_link_loss(self, code, **bad):
        self.connect()
        self.cloud.at(self.clock.t, **bad)
        self.run_for(900)
        raised = self.active()[code]
        self.assertEqual(raised["severity"], ap.CRITICAL)
        mark = len(self.signals(code))
        t = self.clock.t
        self.cloud.at(t, isConnected=False, apparatusStatus=7)
        self.cloud.at(t + 3600, isConnected=True, apparatusStatus=0)  # unknown status
        self.cloud.at(t + 7200, isConnected=True, apparatusStatus=None)
        self.run_for(1800)
        self.assertEqual(self.active()[code]["text"], raised["text"])
        self.run_for(1800)
        self.assertEqual(self.active()[code]["text"], raised["text"])
        self.restart()
        self.run_for(1800)
        self.assertEqual(self.active()[code]["text"], raised["text"])
        self.assertFalse([s for s in self.signals(code)[mark:] if not s["active"]], "cleared without evidence")
        # A genuine recovery: two connected Ready reads.
        self.cloud.at(self.clock.t, isConnected=True, apparatusStatus=1)
        self.run_for(1800)
        self.assertNotIn(code, self.active())
        return raised

    def test_a_fault_survives_link_loss_unknown_status_and_restart(self):
        s = self._hold_through_link_loss("fault", apparatusStatus=5, alarmEcodeLabel="Overcrank")
        self.assertIn("Overcrank", s["text"])

    def test_switched_off_survives_link_loss_unknown_status_and_restart(self):
        self._hold_through_link_loss("switched_off", apparatusStatus=8, statusLabel="Switched off")


class MaintenanceAndCheckInTests(Rig):
    start = ts(2026, 12, 9, 12)

    def test_maintenance_due_is_maintenance_severity(self):
        self.connect()
        self.cloud.at(self.clock.t, hasMaintenanceAlert=True)
        self.run_for(600)
        self.assertEqual(self.active()["maintenance"]["severity"], ap.MAINTENANCE)

    def test_not_heard_follows_last_seen_and_the_setting(self):
        self.settings["not_heard_h"] = "36"
        self.connect()
        self.cloud.at(self.clock.t, lastSeen=self.clock.t - 37 * 3600)
        self.run_for(600)
        self.assertEqual(self.active()["not_heard"]["severity"], ap.CHECK)
        self.cloud.at(self.clock.t, lastSeen=self.clock.t)
        self.run_for(600)
        self.assertNotIn("not_heard", self.active())


class BatteryTests(Rig):
    start = ts(2026, 12, 9, 12)

    def _report(self, v, gap=3600):
        """A new daily-style vendor report (distinct lastSeen) with battery ``v``."""
        self.clock.advance(gap)
        self.cloud.at(self.clock.t, battery=v, lastSeen=self.clock.t)
        self.run_for(600)

    def test_low_on_two_distinct_reports_then_clears_with_margin(self):
        self.connect()
        self._report(12.0)
        self.assertNotIn("battery_low", self.active())
        self._report(12.0)
        s = self.active()["battery_low"]
        self.assertEqual((s["severity"], s["family"]), (ap.PROBLEM, "readiness"))
        self._report(12.3)  # above 12.2 but inside the 0.3 V margin: stays
        self.assertIn("battery_low", self.active())
        self._report(12.6)
        self.assertNotIn("battery_low", self.active())

    def test_repeated_polls_of_one_report_count_once(self):
        self.connect()
        self._report(11.9)
        self.run_for(6 * 3600)  # same lastSeen polled many times
        self.assertNotIn("battery_low", self.active())

    def test_cranking_dip_after_a_run_is_ignored(self):
        self.connect()
        t = self.clock.t
        self.cloud.at(t + 60, apparatusStatus=3)
        self.cloud.at(t + 60 + 720, apparatusStatus=1, battery=11.5, lastSeen=t + 800)
        self.cloud.at(t + 60 + 900, lastSeen=t + 1000)
        self.run_for(1800)
        self.assertEqual(self.signals("battery_low"), [s for s in self.signals("battery_low") if not s["active"]])

    def test_the_threshold_is_a_setting(self):
        self.settings["low_battery_v"] = "11.8"
        self.connect()
        self._report(12.0)
        self._report(12.0)
        self.assertNotIn("battery_low", self.active())


class FamilyPinTests(unittest.TestCase):
    def test_families_are_pinned(self):
        self.assertEqual(signals.FAMILIES["switched_off"], "readiness")
        self.assertEqual(signals.FAMILIES["battery_low"], "readiness")
        self.assertEqual(signals.FAMILIES["outage_not_running"], "readiness")
        self.assertEqual(signals.FAMILIES["fault"], "vendor_alarm")
        self.assertEqual(signals.FAMILIES["maintenance"], "maintenance")
        self.assertEqual(signals.FAMILIES["device_link"], "device_link")

    def test_every_signal_builds(self):
        for code in signals.FAMILIES:
            signals.clear(code)
            signals.make(code, ap.CHECK, "x", "y")


if __name__ == "__main__":
    unittest.main()
