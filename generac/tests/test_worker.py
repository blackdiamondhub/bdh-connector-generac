"""The worker end to end on a fake clock: proposal, readings, runs, notes, restarts and survival."""

import os
import threading
import unittest
from unittest import mock

from bdh_sdk import appliances as ap
from bdh_sdk.testing.appliances import FakeHubError

from generac.connector import worker

from .rig import SUNDAY, Rig, ts


class FirstContactTests(Rig):
    def test_the_generator_is_proposed_then_reported_once_connected(self):
        self.run_for(1)
        self.assertIn(("generac", "100001"), self.hub.proposals)
        p = self.hub.proposals[("generac", "100001")]
        self.assertEqual((p["type"], p["extends"]), ("generator/1", "generac.generator/1"))
        self.assertEqual(p["identity"]["model"], "TEST-MODEL-1")
        self.assertEqual([r for r in self.hub.reports if r["op"] == "report"], [])
        key = self.connect()
        v = self.values(key)
        self.assertIs(v["online"], True)
        self.assertEqual(v["state"], "ready")
        self.assertEqual(v["battery_v"], 13.2)
        self.assertEqual(v["run_hours"], 77)

    def test_a_ready_generator_raises_nothing(self):
        self.connect()
        self.run_for(6 * 3600)
        self.assertEqual(self.active(), {})
        self.assertEqual(self.phone.sent, [])

    def test_no_credentials_means_no_vendor_calls(self):
        self.vault.values.clear()
        self.vault._email = ""
        self.run_for(3600)
        self.assertEqual(self.cloud.calls, [])

    def test_a_vault_error_means_no_vendor_calls(self):
        self.vault.fail = True
        self.run_for(3600)
        self.assertEqual(self.cloud.calls, [])

    def test_steady_state_polls_every_five_minutes(self):
        self.connect()
        n = self.cloud.calls.count("details")
        self.run_for(3600)
        self.assertLessEqual(self.cloud.calls.count("details") - n, 13)
        self.assertEqual(self.cloud.calls.count("authorize"), 1)  # one sign-in, ever


class SurvivalTests(Rig):
    def test_every_step_failing_never_ends_the_loop(self):
        self.connect()
        for target in ("_step_main", "_step_settings", "_step_notes", "_step_save"):
            with mock.patch.object(worker.Connector, target, side_effect=RuntimeError("boom")):
                self.assertGreaterEqual(self.conn.pass_once(), 1)

    def test_the_thread_survives_a_connector_that_raises(self):
        stop = threading.Event()
        calls = []

        class Bad:
            def pass_once(self):
                calls.append(1)
                if len(calls) >= 3:
                    stop.set()
                raise RuntimeError("boom")

        with mock.patch.object(worker, "RETRY_S", (0.01, 0.01, 0.01)):
            t = threading.Thread(target=worker._run, args=(stop, Bad()), daemon=True)
            t.start()
            t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(calls), 3)

    def test_the_thread_sleeps_to_a_deadline_not_after_the_pass(self):
        """A 20 s pass with a 300 s cadence sleeps 280 s: passes start 300 s apart."""
        t = [0.0]
        waits = []

        class Stop:
            def is_set(self):
                return len(waits) >= 3

            def wait(self, s):
                waits.append(s)
                t[0] += s

        class Slow:
            def pass_once(self):
                t[0] += 20.0
                return 300.0

        worker._run(Stop(), Slow(), mono=lambda: t[0])
        self.assertEqual(waits, [280.0, 280.0, 280.0])

    def test_garbage_from_the_vendor_is_survived(self):
        self.connect()
        for junk in (None, [], "x", {"apparatusId": "nope"}, {"apparatusId": 100001, "apparatusStatus": "?"}):
            with mock.patch.object(self.cloud, "current", return_value=junk):
                self.run_for(600)
        self.run_for(600)
        self.assertEqual(self.active(), {})

    def test_the_hub_being_down_is_survived(self):
        key = self.connect()
        self.hub.unreachable = True
        self.run_for(1800)
        self.hub.unreachable = False
        self.run_for(600)
        self.assertEqual(self.values(key)["state"], "ready")

    def test_a_settings_read_error_keeps_the_last_settings(self):
        self.settings["low_battery_v"] = "12.4"
        self.connect()
        self.settings_error = RuntimeError("db down")
        self.run_for(600)
        self.assertEqual(self.conn.settings["low_battery_v"], 12.4)

    def test_the_poll_starts_only_in_its_own_container(self):
        with mock.patch.dict(os.environ, {"BDH_APP_ID": "someone_else"}):
            self.assertIsNone(worker.start())


class RunTests(Rig):
    start = ts(2026, 12, 9, 12)  # a Wednesday: no exercise near

    def test_an_outage_run_notes_start_and_stop_and_records_events(self):
        key = self.connect()
        t0 = self.clock.t + 60
        self.cloud.at(t0, apparatusStatus=2, statusLabel="Running")
        self.cloud.at(t0 + 3 * 3600, apparatusStatus=1, statusLabel="Ready to run")
        self.run_for(4 * 3600)
        self.assertEqual(len(self.phone.keys("engine_start:")), 1)
        self.assertEqual(len(self.phone.keys("engine_stop:")), 1)
        self.assertEqual([n["priority"] for n in self.phone.sent], ["low", "low"])
        for n in self.phone.sent:
            for word in ("power", "outage", "utility"):
                self.assertNotIn(word, (n["title"] + n["body"]).lower())
        self.assertEqual(len(self.events("engine_stopped")), 1)
        self.assertEqual(self.active(), {})
        self.assertEqual(self.values(key)["state"], "ready")

    def test_a_short_blip_sends_no_start_note(self):
        self.connect()
        t0 = self.clock.t + 60
        self.cloud.at(t0, apparatusStatus=2)
        self.cloud.at(t0 + 200, apparatusStatus=1)
        self.run_for(3600)
        self.assertEqual(self.phone.keys("engine_start:"), [])

    def test_notes_respect_their_switches(self):
        self.settings.update(confirm_power_out=False, confirm_power_back=False)
        self.connect()
        t0 = self.clock.t + 60
        self.cloud.at(t0, apparatusStatus=2)
        self.cloud.at(t0 + 3600, apparatusStatus=1)
        self.run_for(2 * 3600)
        self.assertEqual(self.phone.sent, [])
        self.assertEqual(len(self.events("engine_stopped")), 1)


class RestartTests(Rig):
    start = ts(2026, 12, 9, 12)

    def test_a_restart_raises_and_notes_nothing_new(self):
        self.connect()
        self.run_for(3600)
        before = (len(self.signals()), len(self.phone.sent))
        for _ in range(3):
            self.restart()
            self.run_for(900)
        self.assertEqual(self.active(), {})
        self.assertEqual(len(self.phone.sent), before[1])
        self.assertEqual(self.cloud.calls.count("authorize"), 1)  # the saved session is reused

    def test_a_restart_mid_run_doesnt_repeat_the_start_note(self):
        self.connect()
        t0 = self.clock.t + 60
        self.cloud.at(t0, apparatusStatus=2)
        self.cloud.at(t0 + 2 * 3600, apparatusStatus=1)
        self.run_for(1800)
        self.restart()
        self.run_for(3 * 3600)
        self.assertEqual(len(self.phone.keys("engine_start:")), 1)
        self.assertEqual(len(self.phone.keys("engine_stop:")), 1)

    def test_lost_state_doesnt_backfill_notes(self):
        self.connect()
        t0 = self.clock.t + 60
        self.cloud.at(t0, apparatusStatus=2)
        self.run_for(1800)
        sent = len(self.phone.sent)
        for name in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, name))
        self.restart()
        self.run_for(600)
        self.assertEqual(len(self.phone.sent), sent)

    def test_a_fault_present_at_restart_is_not_re_announced(self):
        self.connect()
        self.cloud.at(self.clock.t, apparatusStatus=5, alarmEcodeLabel="Overcrank")
        self.run_for(1800)
        raised = [s for s in self.signals("fault") if s["active"]]
        self.restart()
        self.run_for(1800)
        again = [s for s in self.signals("fault") if s["active"]]
        # Re-asserted (same code, same severity) - the hub dedupes; never cleared in between.
        self.assertTrue(raised)
        self.assertEqual({s["severity"] for s in again}, {ap.CRITICAL})
        codes = [s["active"] for s in self.signals("fault")]
        first = codes.index(True)
        self.assertNotIn(False, codes[first:])  # never cleared between the raise and the re-assert


class EventQueueTests(Rig):
    """Finding 8: events the hub hasn't taken are kept and retried; stale start notes are dropped."""

    start = ts(2026, 12, 9, 12)

    def test_events_survive_a_hub_outage_and_a_restart_and_arrive_once(self):
        self.connect()
        t0 = self.clock.t + 60
        self.cloud.at(t0, apparatusStatus=2)
        self.cloud.at(t0 + 1800, apparatusStatus=1)
        self.run_for(1200)
        self.hub.unreachable = True
        self.run_for(1800)
        self.assertEqual(self.events("engine_stopped"), [])
        kinds = [e["kind"] for e in self.conn.state["events"]]
        self.assertEqual(kinds, ["engine_stopped", "run_recorded"])
        self.conn.save()
        self.restart()
        self.run_for(600)
        self.assertEqual([e["kind"] for e in self.conn.state["events"]], kinds)
        self.hub.unreachable = False
        self.run_for(1800)
        self.assertEqual(len(self.events("engine_stopped")), 1)
        self.assertEqual(len(self.events("run_recorded")), 1)
        self.assertEqual(self.conn.state["events"], [])
        self.restart()
        self.run_for(1800)
        self.assertEqual(len(self.events("engine_stopped")), 1)

    def test_an_event_the_hub_refuses_while_bound_is_kept_and_sent_later(self):
        # The hub takes reports and registrations but refuses events: the key stays live, so the
        # flush runs and gets False for every event. Those events must stay queued, not vanish.
        self.connect()
        real, down = self.hub.event, [True]

        def flaky(app_id, payload):
            if down[0]:
                raise FakeHubError("unavailable", "busy")
            return real(app_id, payload)
        self.hub.event = flaky
        t0 = self.clock.t + 60
        self.cloud.at(t0, apparatusStatus=2)
        self.cloud.at(t0 + 1800, apparatusStatus=1)
        self.run_for(2400)
        self.assertTrue(self.conn._live_key())
        self.assertEqual(self.events("engine_stopped"), [])
        self.assertIn("engine_stopped", [e["kind"] for e in self.conn.state["events"]])
        down[0] = False
        self.run_for(600)
        self.assertEqual(len(self.events("engine_stopped")), 1)
        self.assertEqual(len(self.events("run_recorded")), 1)
        self.assertEqual(self.conn.state["events"], [])

    def test_a_start_note_is_dropped_once_its_run_has_ended(self):
        self.connect()
        self.phone.up = False
        t0 = self.clock.t + 60
        self.cloud.at(t0, apparatusStatus=2)
        self.cloud.at(t0 + 1800, apparatusStatus=1)
        self.run_for(2400)
        self.phone.up = True
        self.run_for(3600)
        self.assertEqual(self.phone.keys("engine_start:"), [])
        self.assertEqual(len(self.phone.keys("engine_stop:")), 1)


class OptionalRouteTests(Rig):
    """Finding 5: optional routes respect cooldowns, a route refusal isn't a session rejection, budgets hold."""

    start = ts(2026, 12, 9, 12)

    def test_a_schedule_only_401_disables_the_route_without_signing_in_again(self):
        self.cloud.schedule_status = 401
        self.connect()
        self.run_for(6 * 3600)
        self.assertEqual(self.cloud.calls.count("authorize"), 1)
        self.assertEqual(self.cloud.calls.count("schedule"), 1)
        self.assertIn("schedule", self.conn.state["disabled"])
        self.assertGreater(self.cloud.calls.count("details"), 50)  # the core session carried on

    def test_a_429_on_an_optional_route_stops_every_request(self):
        self.cloud.fail["schedule"] = 429
        self.cloud.retry_after = 1800
        self.run_for(1)
        self.hub.connect("100001")
        at = self.clock.t
        n = len(self.cloud.calls)
        self.assertEqual(self.cloud.calls[-1], "schedule")
        self.run_for(1790)
        self.assertEqual(len(self.cloud.calls), n, self.cloud.calls[n:])
        self.run_for(600)
        self.assertGreater(len(self.cloud.calls), n)
        self.assertGreaterEqual(self.clock.t - at, 1800)

    def test_optional_work_never_delays_the_one_minute_exercise_reads(self):
        # Start inside the one-minute window with a week of history still to read (50 pages): the first
        # history read lands in the window and must stop when the next details read is due.
        self.clock.t = SUNDAY - 5 * 60 + 10
        self.conn = self.make()
        for i in range(1008):
            self.cloud.add_history(SUNDAY - 7 * 86400 + i * 600, 1, "Ready to run")
        self.cloud.latency = 20
        times = []
        real = self.cloud.current

        def spy():
            times.append(self.clock.t)
            return real()
        self.cloud.current = spy
        self.connect()
        self.run_for(60 * 60)
        hot = [t for t in times if SUNDAY - 5 * 60 <= t <= SUNDAY + 20 * 60]  # the 1-min window opens at D-5
        gaps = [b - a for a, b in zip(hot, hot[1:])]
        self.assertTrue(gaps)
        self.assertLessEqual(max(gaps), 80, gaps)
        self.assertGreater(self.cloud.calls.count("history"), 0)


class NamingTests(Rig):
    """ux-copy §0: the appliance is "Generator"; with several generators on the account, "Generator (<Mobile
    Link name>)". Mobile Link's own name (often the site's) is never the appliance name on its own."""

    def proposal(self, local_id="100001"):
        self.run_for(1)
        return self.hub.proposals[("generac", local_id)]

    def add_generator(self, name="Workshop", aid=100005):
        self.cloud.listing.append({"apparatusId": aid, "name": name, "serialNumber": f"TESTSERIAL{aid}",
                                   "modelNumber": "TEST-MODEL-2", "type": 0})

    def one(self, ml_name):
        self.cloud.listing[0]["name"] = ml_name
        self.cloud.details["name"] = ml_name
        self.assertEqual(self.proposal()["name"], "Generator")

    def test_one_generator_is_named_generator_not_the_mobile_link_name(self):
        self.one("Test Generator")

    def test_a_site_named_generator_is_still_generator(self):
        self.one("The Ski Lodge")

    def test_one_generator_with_no_mobile_link_name_is_generator(self):
        self.one(None)

    def test_several_generators_add_the_mobile_link_name(self):
        self.add_generator()
        self.assertEqual(self.proposal()["name"], "Generator (Test Generator)")

    def test_several_generators_without_a_usable_name_fall_back_to_generator(self):
        self.add_generator()
        self.cloud.listing[0]["name"] = "   "
        self.cloud.details["name"] = None
        self.assertEqual(self.proposal()["name"], "Generator")

    def test_a_long_mobile_link_name_fits_the_hub_limit(self):
        self.add_generator()
        self.cloud.listing[0]["name"] = "Lodge " * 30
        name = self.proposal()["name"]
        self.assertLessEqual(len(name), 80)
        self.assertTrue(name.startswith("Generator (Lodge ") and name.endswith("…)"), name)

    def test_a_listing_saved_by_an_older_build_is_read_again_before_naming(self):
        self.add_generator()
        self.run_for(1)
        self.conn.state["apparatus"] = {"id": 100001, "name": "Test Generator"}  # b3's record: no count
        self.hub.proposals.clear()
        self.conn.next_register = 0
        n = self.cloud.calls.count("list")
        self.run_for(1)
        self.assertEqual(self.cloud.calls.count("list"), n + 1)
        self.assertEqual(self.hub.proposals[("generac", "100001")]["name"], "Generator (Test Generator)")


class OlderBuildUpgradeTests(Rig):
    """A b3 apparatus record (no count, no model) only makes the list due. If the list then fails, the generator
    already verified under this account and data source keeps being monitored."""

    start = ts(2026, 12, 9, 2)  # a Wednesday night: urgent signals go out at any hour

    def upgrade_with_list_down(self, status=503):
        key = self.connect()
        self.conn.state["apparatus"] = {"id": 100001, "name": "Test Generator"}  # as b3 saved it
        self.conn.save()
        self.cloud.fail["list"] = status
        self.cloud.sticky.add("list")
        self.restart()
        return key

    def test_a_fault_is_still_raised_when_the_list_fails_after_the_upgrade(self):
        self.upgrade_with_list_down()
        n = len(self.cloud.calls)
        self.conn.pass_once()  # the pass whose list refresh fails still reads the generator
        self.assertEqual(self.cloud.calls[n:].count("list"), 1)
        self.assertIn("details", self.cloud.calls[n:])
        n = self.cloud.calls.count("details")
        self.cloud.at(self.clock.t, apparatusStatus=5, alarmEcodeLabel="Overcrank")
        self.run_for(15 * 60)
        self.assertGreater(self.cloud.calls.count("details"), n)
        self.assertIn("fault", self.active())

    def test_the_metadata_refresh_is_retried_at_a_bounded_pace_and_then_completes(self):
        self.upgrade_with_list_down()
        n = self.cloud.calls.count("list")
        self.run_for(3600)
        tries = self.cloud.calls.count("list") - n
        self.assertGreaterEqual(tries, 2)
        self.assertLessEqual(tries, 3600 // worker.LIST_META_S + 1)
        self.cloud.sticky.discard("list")
        self.cloud.fail.pop("list", None)
        self.run_for(worker.LIST_META_S + 60)
        self.assertEqual(self.conn.state["apparatus"].get("count"), 1)
        self.assertEqual(self.conn.state["apparatus"].get("model"), "TEST-MODEL-1")

    def test_a_changed_account_is_not_polled_on_the_old_record(self):
        self.upgrade_with_list_down()
        self.cloud.email = self.vault._email = "someone-else@example.invalid"  # signs in fine; list still down
        n = self.cloud.calls.count("details")
        self.run_for(15 * 60)
        self.assertEqual(self.cloud.calls.count("details"), n)


class ModelTests(Rig):
    """The model comes from Mobile Link: details when it has one, else the apparatus list."""

    def test_the_listed_model_fills_in_when_details_leave_it_out(self):
        self.cloud.details.pop("modelNumber")
        self.run_for(1)
        self.assertEqual(self.hub.proposals[("generac", "100001")]["identity"]["model"], "TEST-MODEL-1")

    def test_a_details_model_wins_over_the_listed_one(self):
        self.cloud.details["modelNumber"] = "TEST-MODEL-9"
        self.run_for(1)
        self.assertEqual(self.hub.proposals[("generac", "100001")]["identity"]["model"], "TEST-MODEL-9")

    def test_no_model_anywhere_reports_none(self):
        self.cloud.details.pop("modelNumber")
        self.cloud.listing[0].pop("modelNumber")
        self.run_for(1)
        self.assertIsNone(self.hub.proposals[("generac", "100001")]["identity"].get("model"))


if __name__ == "__main__":
    unittest.main()
