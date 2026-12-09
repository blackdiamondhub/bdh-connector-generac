"""Finding 2: an account or data-source change invalidates the whole binding.

Nothing learned under the old account - the cached generator, its registration
key, route and timing state, signal counters, the exercise ledger, unsent events
and queued notes - may reach the hub or the phone. Nothing leaves at all until a
list under the current account succeeds and the hub connects that generator.
"""

from unittest import mock

from generac.connector import fake, session, worker

from .rig import UTC, Rig, ts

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

    def test_sample_ids_never_collide_with_live_ones(self):
        self.mark = len(self.hub.reports)
        self.assertIn(("generac", "100001"), self.hub.proposals)  # live: the vendor's id as is
        self.settings["vendor"] = "sample"
        self.run_for(H)
        self.assertIn(("generac", "sample-100001"), self.hub.proposals)
        self.assertEqual(self.after_all(self.key), [])  # the made-up generator never reports under the real key

    def after_all(self, key):
        return [r for r in self.hub.reports[self.mark:] if r.get("key") == key]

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

    # -- follow-up review: the binding fails closed --------------------------------------------

    def test_a_vault_outage_holds_queued_notes(self):
        """The queued note goes out only after the saved credentials are read again this pass."""
        self.assertTrue(self.conn.state["notes"]["outbox"])
        self.vault.fail = True
        self.phone.up = True
        self.mark = len(self.hub.reports)
        self.run_for(H)
        self.assertEqual(self.phone.sent, [])
        self.assertEqual(self.after(), [])
        self.assertTrue(self.conn.state["notes"]["outbox"])  # kept, not dropped
        self.vault.fail = False
        self.run_for(600)
        self.assertEqual(self.conn.state["notes"]["outbox"], [])

    def test_details_for_another_generator_are_never_reported_under_the_cached_key(self):
        self.mark = len(self.hub.reports)
        # The listing still says 100001, but the details answer is another generator's, Ready with a weak battery.
        self.cloud.at(self.clock.t, apparatusId=100003, apparatusStatus=1, statusLabel="Ready to run",
                      alarmEcodeLabel=None, battery=11.0)
        self.run_for(2 * H)
        self.assertEqual(self.after(), [])
        self.assertIn("fault", self.active())  # the old generator's fault isn't cleared by another's Ready
        self.assertNotIn("battery_low", self.active())


class StrictEmailTests(Rig):
    """The email that names the account is asked of the hub now, never taken from a settings cache."""

    class Store:
        def __init__(self, fresh):
            self._fresh = fresh

        def __call__(self, app_id, key):
            if key != "email":
                raise KeyError(key)
            return "old@example.invalid"  # what a cache would still say

        def fresh(self, app_id, key, deadline=None):
            if key != "email":
                raise KeyError(key)
            if isinstance(self._fresh, Exception):
                raise self._fresh
            return self._fresh

    def vault_email(self, store):
        from bdh_sdk import settings as sdk_settings

        from generac.connector import session

        sdk_settings.set_store(store)
        self.addCleanup(sdk_settings.set_store, None)
        return session.Vault(secrets_module=object()).email()

    def test_the_email_is_read_fresh(self):
        self.assertEqual(self.vault_email(self.Store("new@example.invalid")), "new@example.invalid")

    def test_an_unreachable_store_is_a_vault_error_not_the_cached_email(self):
        from generac.connector import session

        with self.assertRaises(session.VaultError):
            self.vault_email(self.Store(OSError("hub down")))


class SampleRestartTests(Rig):
    """A restart is not an account change, even when the session lived only in memory (the sample source's
    vault): the account epoch is saved with the sign-in, so the binding, registration and ledger survive."""

    start = ts(2026, 12, 9, 12)  # a Wednesday: no exercise near

    def make(self):
        # As on a hub: the worker builds the sample cloud and its in-memory vault itself.
        self.settings["vendor"] = "sample"
        return worker.Connector(clock=self.clock, vault=None, deliver=None, data=self.dir,
                                settings=self.get_setting, tz=UTC, send=self.phone, durable=False)

    def connect(self):
        self.run_for(1)
        key = self.hub.connect("sample-100001")
        self.conn.next_register = 0
        self.run_for(1)
        return key

    def test_the_epoch_is_saved_with_the_sign_in(self):
        self.run_for(1)
        epoch = self.conn.gate.epoch
        self.assertTrue(epoch)
        reread = session.AuthGate(fake.MemoryVault(), None, self.conn.auth_file, self.clock)
        self.assertEqual(reread.epoch, epoch)

    def test_a_sample_restart_keeps_the_binding(self):
        key = self.connect()
        self.run_for(600)
        epoch, bound = self.conn.state["epoch"], dict(self.conn.state["bound"])
        mark = len(self.hub.reports)
        self.restart()
        with mock.patch.object(worker.Connector, "_reset_binding", autospec=True,
                               side_effect=worker.Connector._reset_binding) as reset:
            self.run_for(30 * 60)
        reset.assert_not_called()
        self.assertEqual(self.conn.state["epoch"], epoch)
        self.assertEqual(self.conn.state["bound"], bound)
        sent = [r for r in self.hub.reports[mark:] if r["op"] == "report" and r.get("key") == key]
        self.assertTrue(sent)  # reporting resumes under the same key with no new Connect

    def test_two_restarts_in_a_row_keep_it_too(self):
        self.connect()
        epoch = self.conn.state["epoch"]
        for _ in range(2):
            self.restart()
            self.run_for(20 * 60)
        self.assertEqual(self.conn.state["epoch"], epoch)
        self.assertTrue(self.conn.state.get("bound"))
