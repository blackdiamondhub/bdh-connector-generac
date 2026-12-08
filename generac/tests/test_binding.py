"""Finding 2: an account or data-source change invalidates the whole binding.

Nothing learned under the old account - the cached generator, its registration
key, route and timing state, signal counters, the exercise ledger, unsent events
and queued notes - may reach the hub or the phone. Nothing leaves at all until a
list under the current account succeeds and the hub connects that generator.
"""

from .rig import Rig, ts

H = 3600
OTHER = "other@example.invalid"


class BindingTests(Rig):
    start = ts(2026, 12, 9, 12)  # a Wednesday: no exercise near

    def setUp(self):
        super().setUp()
        self.key = self.connect()
        # A run whose notes wait for the phone, ending in an urgent fault on the old account's generator.
        self.phone.up = False
        self.cloud.at(self.clock.t, apparatusStatus=2, statusLabel="Running")
        self.cloud.at(self.clock.t + 10 * 60, apparatusStatus=5, statusLabel="Fault", alarmEcodeLabel="Overcrank")
        self.run_for(25 * 60)
        self.assertIn("fault", self.active())
        self.assertTrue(self.conn.state["notes"]["outbox"])  # the stop note waits for the phone

    def switch(self, new_id=None):
        """The admin saves another Mobile Link account (optionally with a different generator)."""
        self.cloud.email = OTHER
        self.vault._email = OTHER
        if new_id is not None:
            self.cloud.listing[0]["apparatusId"] = new_id
            self.cloud.listing[0]["serialNumber"] = f"TESTSERIAL{new_id}"
            self.cloud.details["apparatusId"] = new_id
        self.cloud.at(self.clock.t, apparatusStatus=1, statusLabel="Ready to run", alarmEcodeLabel=None)
        self.mark = len(self.hub.reports)
        self.phone.up = True

    def after(self, key=None):
        return [r for r in self.hub.reports[self.mark:] if r["op"] in ("report", "signal", "event")
                and (key is None or r.get("key") == key)]

    def test_a_different_generator_starts_from_nothing(self):
        self.switch(100003)
        self.run_for(600)
        self.assertEqual(self.after(), [])  # proposed, not connected: nothing leaves
        self.assertIn(("generac", "100003"), self.hub.proposals)
        self.assertEqual(self.phone.sent, [])  # the old start note is gone, not delivered late
        new = self.hub.connect("100003")
        self.conn.next_register = 0
        self.run_for(600)
        self.assertEqual(self.after(self.key), [])  # never a word about the old generator again
        sent = self.after(new)
        self.assertTrue(sent)
        fault = [r["signal"] for r in sent if r["op"] == "signal" and r["signal"]["code"] == "fault"]
        self.assertFalse(any(s["active"] for s in fault))  # the old fault isn't re-asserted on the new key
        self.assertEqual(self.conn.state["exercise"].get("occ", {}), {})
        self.assertFalse([e for e in self.after() if e["op"] == "event"])  # the old run's events are gone
        self.assertEqual(self.phone.sent, [])

    def test_the_same_generator_under_a_new_account_starts_afresh(self):
        self.switch()  # same generator id, and the new account lists it at once
        self.run_for(1)
        self.assertEqual(self.conn.state["notes"]["outbox"], [])
        self.assertEqual(self.conn.state["exercise"].get("occ", {}), {})
        sig = self.conn.state["signals"].get("codes", {})
        self.assertFalse(any(c.get("active") for c in sig.values()), sig)  # the old fault's record is gone
        self.run_for(900)
        self.assertEqual(self.phone.sent, [])  # the old account's queued note never goes out
        self.assertTrue(self.after(self.key))  # listed and connected again: the same key resumes
        self.assertNotIn("fault", self.active())

    def test_a_failed_discovery_sends_nothing(self):
        self.cloud.fail["list"] = 500
        self.cloud.sticky.add("list")
        self.switch()  # same generator id, but the new account hasn't listed it yet
        self.run_for(3 * H)
        self.assertEqual(self.after(), [])
        self.assertEqual(self.phone.sent, [])
        self.assertNotIn("details", self.cloud.calls[-20:])  # no reads of a generator nobody listed
        self.cloud.sticky.discard("list")
        self.cloud.fail.pop("list", None)
        self.run_for(900)
        self.assertTrue(self.after(self.key))  # listed again under the new account: the same key resumes
        self.assertNotIn("fault", self.active())

    def test_removing_the_credentials_sends_nothing(self):
        self.mark = len(self.hub.reports)
        self.phone.up = True
        self.vault.values.pop("password")
        self.run_for(2 * H)
        self.assertEqual(self.after(), [])
        self.assertEqual(self.phone.sent, [])
        self.vault.values["password"] = self.cloud.password
        self.cloud.at(self.clock.t, apparatusStatus=1, alarmEcodeLabel=None)
        self.run_for(900)
        self.assertTrue(self.after(self.key))
        self.assertEqual(self.phone.sent, [])  # the note queued before the removal never goes out

    def test_a_restart_after_the_switch_keeps_the_fence(self):
        self.switch(100003)
        self.run_for(1)
        self.restart()
        self.run_for(H)
        self.assertEqual(self.after(), [])
        self.assertEqual(self.phone.sent, [])
        self.assertEqual(self.conn.state["notes"]["outbox"], [])

    def test_switching_to_sample_data_and_back_resets_the_binding(self):
        self.mark = len(self.hub.reports)
        self.settings["vendor"] = "sample"
        self.run_for(1)
        self.assertEqual(self.conn.state["vendor"], "sample")
        self.assertEqual(self.conn.state["notes"]["outbox"], [])
        sig = self.conn.state["signals"].get("codes", {})
        self.assertFalse(any(c.get("active") for c in sig.values()))  # the live incidents were dropped
        self.phone.up = True
        self.run_for(H)
        self.assertEqual(self.phone.sent, [])  # the live account's queued note never went out
        self.settings["vendor"] = "mobilelink"
        self.run_for(1)
        self.assertEqual(self.conn.state["vendor"], "mobilelink")
        self.restart()
        self.run_for(900)
        sent = self.after(self.key)
        self.assertTrue(sent)  # listed again under the live source and still connected
