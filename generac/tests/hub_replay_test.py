"""Cross-repo replay: the connector's recorded payloads through the real hub (not collected here).

``knowledge/replay/*.json`` is what the connector sends the hub (``python -m generac.tests.replay
--write``). This module runs those files, unchanged, through the hub's real registration and admin
Connect, the broker RPC (``/_broker/rpc/appliances.*``), the generator/1 rules and the push outbox.

It needs a BlackDiamondHub checkout with the connector installed next to it. Copy it in and run::

    cp generac/tests/hub_replay_test.py <hub>/appliances/tests/test_generac_replay.py
    GENERAC_REPLAY_DIR=<connector>/generac/connector/knowledge/replay \
        python manage.py test appliances.tests.test_generac_replay

The names (family ``maintenance``, the fault clear's ``check`` severity) are the connector's as
shipped; the hub's rules must take them as they are.
"""
import json
import os
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from bdh_sdk import appliance_contracts as contracts
from bdh_sdk import appliances as ap
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from appliances import connector_ops, outbox, registry, rules
from appliances.models import DELIVERED, LIVE_STATES, RESOLVED, ApplianceProposal, CurrentValue, Delivery, Incident
from broker.tests.base import auth, make_install, manifest, reset_broker

from appliances.tests.base import limiter_on_clock

from generac.connector.contract import BASE, GENERAC_GENERATOR

LODGE = ZoneInfo("America/Phoenix")  # Sun Peaks: UTC-7 all year
NIGHT = (22 * 60, 7 * 60)
MINUTE = 60


def _dt(epoch):
    return datetime.fromtimestamp(epoch, tz=dt_timezone.utc)


def _replay_dir():
    env = os.environ.get("GENERAC_REPLAY_DIR")
    if env:
        return Path(env)
    import generac.connector

    return Path(generac.connector.__file__).resolve().parent / "knowledge" / "replay"


def load(name):
    return json.loads((_replay_dir() / f"{name}.json").read_text(encoding="utf-8"))


def _shift(d, t0):
    return {k: (v + t0 if k.endswith("_at") and isinstance(v, (int, float)) else v) for k, v in d.items()}


class ReplayBase(TestCase):
    """The real generac extension, registered and connected the way an admin does it."""

    def setUp(self):
        reset_broker()
        self.addCleanup(reset_broker)
        self.clock = timezone.now().timestamp() + 60
        limiter_on_clock(self, lambda: self.clock)
        ext = {"contract": GENERAC_GENERATOR.to_dict(), "schema_digest": contracts.schema_digest(GENERAC_GENERATOR)}
        m = manifest(id="generac", name="Generac", kind="connector", appliance_types=[BASE, GENERAC_GENERATOR.id],
                     tiles=[], hooks=[], settings=[], settings_pages=[],
                     permissions=["appliances.report", "appliances.register"], extensions=[ext])
        self.install = make_install("generac", manifest=m)
        registry.record("generac", "", self.install.manifest)
        admin = get_user_model().objects.create_user("stefan", is_staff=True)
        got = self.ok("appliances.register", {"local_id": "100001", "type": BASE, "name": "Generator",
                                              "extends": GENERAC_GENERATOR.id,
                                              "identity": {"brand": "Generac", "model": "TEST-MODEL-1"}})
        self.assertEqual(got, {"status": "proposed"})
        self.gen = connector_ops.connect(ApplianceProposal.objects.get(local_id="100001").pk, admin)
        self.key = self.gen.key
        real = rules.evaluate
        self._evaluate = real
        p = mock.patch.object(rules, "evaluate", side_effect=lambda a, now=None: real(a, now or _dt(self.clock)))
        p.start()
        self.addCleanup(p.stop)
        for name, value in (("site_tz", LODGE), ("night_window", NIGHT)):
            p = mock.patch.object(outbox, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        self.sender = mock.Mock(return_value=(True, "HTTP 200"))

    def call(self, op, payload):
        return self.client.post(f"/_broker/rpc/{op}", json.dumps(payload), content_type="application/json",
                                SERVER_PORT="8099", HTTP_AUTHORIZATION=auth(self.install))

    def ok(self, op, payload):
        resp = self.call(op, payload)
        self.assertEqual(resp.status_code, 200, resp.content)
        return resp.json()["result"]

    def tick(self, at):
        """The hub's minute tick: rules, then the outbox."""
        self.clock = at
        self._evaluate(self.gen, _dt(at))
        outbox.run_due(_dt(at), self.sender)
        self.gen.refresh_from_db()

    def replay(self, name, t0, after=0, each=None):
        """Feed ``name`` at ``t0`` + its offsets, ticking every minute; returns the last time."""
        entries = load(name)
        t = t0
        for e in entries:
            at = t0 + e["t"]
            while t + MINUTE < at:
                t += MINUTE
                self.tick(t)
            self.clock = at
            if e["op"] == "report":
                self.last_values = _shift(e["values"], t0)
                self.ok("appliances.report", {"key": self.key, "values": self.last_values,
                                              "observed_at": e["observed_at"] + t0})
            elif e["op"] == "signal":
                self.ok("appliances.signal", {"key": self.key, "signal": e["signal"]})
            elif e["op"] == "event":
                self.ok("appliances.event", {"key": self.key, "kind": e["kind"], "observed_at": e["observed_at"] + t0,
                                             "data": _shift(e["data"], t0)})
            else:
                self.fail(f"unknown op {e['op']}")
            if each:
                each(e, at)
            t = max(t, at)
        end = t + after
        while t < end:
            t += MINUTE
            self.tick(t)
        return t

    def fresh(self, at):
        """One more reading like the last one, at ``at``, then a tick: the connector keeps reporting
        after a replay ends, so the verdict is judged on a fresh reading, not a stale one."""
        self.clock = at
        self.ok("appliances.report", {"key": self.key, "values": self.last_values, "observed_at": at})
        self.tick(at)

    def lodge_time(self, hour, minute=0):
        """The next ``hour:minute`` lodge time after now, as epoch seconds."""
        now = datetime.fromtimestamp(self.clock, LODGE)
        at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if at <= now:
            at += timedelta(days=1)
        return at.timestamp()

    def incidents(self, family):
        return list(Incident.objects.filter(appliance=self.gen, family=family).order_by("pk"))


class NightUrgentTests(ReplayBase):
    def test_a_fault_at_night_is_pushed_at_once(self):
        t0 = self.lodge_time(2)
        sent = []

        def each(e, at):
            if e["op"] == "signal" and e["signal"]["code"] == "fault" and e["signal"]["active"] and not sent:
                self.tick(at)
                sent.append((at, self.sender.call_count))
        self.replay("night_fault", t0, each=each)
        inc = self.incidents(ap.VENDOR_ALARM)[0]
        self.assertEqual(inc.severity, ap.CRITICAL)
        d = Delivery.objects.get(incident=inc)
        self.assertEqual((d.priority, d.status), ("urgent", DELIVERED))
        self.assertEqual(sent[0][1], 1)  # sent on the tick the fault arrived, at 02:xx, not held to 07:00
        self.assertEqual(self.sender.call_args[0][2], "urgent")
        self.assertIn("Overcrank", str(self.sender.call_args))

    def test_switched_off_at_night_is_pushed_at_once_then_clears(self):
        t0 = self.lodge_time(2)
        self.replay("night_off", t0, after=int(rules.CLEAR_AFTER.total_seconds()) + 600)
        inc = self.incidents("readiness")[0]
        self.assertEqual(inc.severity, ap.CRITICAL)
        d = Delivery.objects.get(incident=inc)
        self.assertEqual((d.priority, d.status), ("urgent", DELIVERED))
        self.assertEqual(self.sender.call_args_list[0][0][2], "urgent")
        inc.refresh_from_db()
        self.assertEqual(inc.state, RESOLVED)
        self.assertEqual(Delivery.objects.filter(incident=inc).count(), 1)  # the clear sends nothing


class FaultClearTests(ReplayBase):
    def test_a_fault_then_its_clear_resolves_the_incident(self):
        t0 = self.lodge_time(10)
        end = self.replay("fault", t0, after=int(rules.CLEAR_AFTER.total_seconds()) + 600)
        inc = self.incidents(ap.VENDOR_ALARM)[0]
        self.assertEqual(inc.severity, ap.CRITICAL)
        self.assertEqual(inc.state, RESOLVED)
        self.assertEqual(Delivery.objects.filter(incident=inc).count(), 1)
        self.fresh(end + MINUTE)
        self.assertEqual(self.gen.verdict, ap.GOOD)


class DeviceLinkTests(ReplayBase):
    def test_link_loss_escalates_then_recovers(self):
        t0 = self.lodge_time(10)
        seen = []

        def each(e, at):
            for i in Incident.objects.filter(appliance=self.gen, family="device_link"):
                seen.append((i.severity, i.state))
        end = self.replay("comms_lost", t0, after=int(rules.CLEAR_AFTER.total_seconds()) + 600, each=each)
        sev = {s for s, st in seen if st in LIVE_STATES}
        self.assertIn(ap.CHECK, sev)
        self.assertIn(ap.PROBLEM, sev)
        self.assertFalse(any(i.severity == ap.CRITICAL for i in Incident.objects.filter(appliance=self.gen)))
        inc = self.incidents("device_link")[-1]
        self.assertEqual(inc.state, RESOLVED)
        self.fresh(end + MINUTE)
        self.assertEqual(self.gen.verdict, ap.GOOD)


class MaintenanceTests(ReplayBase):
    def test_maintenance_is_shown_but_never_pushed(self):
        t0 = self.lodge_time(10)
        self.replay("maintenance", t0)
        inc = self.incidents("maintenance")
        self.assertTrue(inc)
        self.assertEqual(inc[0].severity, ap.MAINTENANCE)
        self.assertIn(inc[0].state, LIVE_STATES)
        self.assertFalse(Delivery.objects.filter(incident__in=inc).exclude(status="pending").exists())
        self.assertFalse(any(c[0][2] in ("urgent", "high") for c in self.sender.call_args_list))
        self.assertEqual(self.sender.call_count, 0)


class ExerciseTests(ReplayBase):
    def test_the_exercise_event_and_report_land(self):
        t0 = self.lodge_time(10)
        self.replay("exercise_ok", t0)
        got = dict(CurrentValue.objects.filter(appliance=self.gen).values_list("sensor", "value"))
        self.assertEqual(got["exercise_result"], "ok")
        self.assertAlmostEqual(got["exercise_minutes"], 12, delta=1)
        kinds = [(e.get("kind"), (e.get("data") or {}).get("result")) for e in self.gen.recent_events]
        self.assertIn(("exercise_completed", "ok"), kinds)
        self.assertFalse(Incident.objects.filter(appliance=self.gen, state__in=LIVE_STATES).exists())
        self.assertEqual(self.sender.call_count, 0)


class FreshnessTests(ReplayBase):
    """The connector's cadence (5 min, 1 min in the exercise window) is inside the 600 s push freshness."""

    def test_the_recorded_cadence_is_never_stale_and_the_boundary_is_600_s(self):
        self.assertEqual(rules.PUSH_FRESHNESS, 600)
        t0 = self.lodge_time(10)
        reports = [e["t"] for e in load("exercise_ok") if e["op"] == "report"]
        self.assertLessEqual(max(b - a for a, b in zip(reports, reports[1:])), rules.PUSH_FRESHNESS)
        end = self.replay("exercise_ok", t0)
        self.assertFalse(Incident.objects.filter(appliance=self.gen, family=ap.STALE).exists())
        last = t0 + reports[-1]
        self.assertLessEqual(end, last + MINUTE)
        self._evaluate(self.gen, _dt(last + rules.PUSH_FRESHNESS))
        self.assertFalse(Incident.objects.filter(appliance=self.gen, family=ap.STALE).exists())
        self._evaluate(self.gen, _dt(last + rules.PUSH_FRESHNESS + 1))
        self.assertTrue(Incident.objects.filter(appliance=self.gen, family=ap.STALE).exists())
