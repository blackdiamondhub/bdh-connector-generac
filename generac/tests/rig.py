"""Shared test rig: a fake clock, the fake Mobile Link cloud, the SDK's fake hub and a phone that records."""

import datetime as dt
import shutil
import tempfile
import unittest

from bdh_sdk import appliances as ap
from bdh_sdk.testing import FakeAppliances

from generac.connector import client, contract, fake, worker

UTC = dt.timezone.utc


def ts(y, mo, d, h=0, mi=0, s=0):
    return dt.datetime(y, mo, d, h, mi, s, tzinfo=UTC).timestamp()


# Sunday 2026-12-13 19:04 UTC: the fixture schedule's exercise (fixtures/exercise_schedule.json). The
# vendor's time is the controller's wall clock, and the rig's site zone is UTC, so it lands at 19:04 UTC.
SUNDAY = ts(2026, 12, 13, 19, 4)


class Clock:
    def __init__(self, t):
        self.t = float(t)

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class Phone:
    def __init__(self):
        self.sent = []
        self.up = True

    def __call__(self, title, body, **kw):
        if not self.up:
            return False
        self.sent.append({"title": title, "body": body, **kw})
        return True

    def keys(self, prefix=""):
        return [n["key"] for n in self.sent if n["key"].startswith(prefix)]


def _ensure_extension():
    try:
        ap.register_extension(contract.GENERAC_GENERATOR)
    except ValueError:
        pass  # already registered by an earlier test


class Rig(unittest.TestCase):
    """A connector wired to fakes. ``self.settings`` is read every pass."""

    start = SUNDAY - 3 * 86400

    def setUp(self):
        _ensure_extension()
        client._logged_once.clear()
        self.dir = tempfile.mkdtemp(prefix="generac-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clock = Clock(self.start)
        self.cloud = fake.FakeCloud(self.clock)
        self.vault = fake.MemoryVault()
        self.phone = Phone()
        self.settings = {"exercise_mode": "unavailable"}
        self.settings_error = None
        self.hub = FakeAppliances("generac")
        cm = self.hub.installed()
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        self.conn = self.make()

    def get_setting(self, key, default):
        if self.settings_error:
            raise self.settings_error
        return self.settings.get(key, default)

    def make(self):
        """A connector process (call again to model a restart: the files in ``self.dir`` persist)."""
        return worker.Connector(clock=self.clock, vault=self.vault, deliver=self.cloud.deliver, data=self.dir,
                                settings=self.get_setting, tz=UTC, send=self.phone, durable=False)

    def restart(self):
        self.conn = self.make()
        return self.conn

    #: Seconds each pass itself takes (added after it, as the poll thread would see) and a callable
    #: giving each wake-up's lateness. Both 0 by default.
    pass_time = 0.0
    wake_late = None

    def run_for(self, seconds, conn=None):
        """Passes until ``seconds`` of fake time have gone by, paced like ``worker._run``; returns the delays used."""
        conn = conn or self.conn
        end = self.clock.t + seconds
        delays = []
        while self.clock.t < end:
            started = self.clock.t
            d = conn.pass_once()
            delays.append(d)
            self.clock.advance(self.pass_time)
            sleep = worker.next_wait(started, d, self.clock.t) + (self.wake_late() if self.wake_late else 0.0)
            self.clock.advance(min(sleep, max(1.0, end - self.clock.t)))
        return delays

    def connect(self):
        """Run until the generator is proposed, connect it like an admin, and read once more."""
        self.run_for(1)
        key = self.hub.connect("100001")
        self.conn.next_register = 0
        self.run_for(1)
        return key

    def signals(self, code=None):
        out = [r["signal"] for r in self.hub.reports if r["op"] == "signal"]
        return [s for s in out if code is None or s["code"] == code]

    def active(self):
        """The hub's current view: code -> the last signal dict sent for it, active ones only."""
        last = {}
        for s in self.signals():
            last[s["code"]] = s
        return {c: s for c, s in last.items() if s["active"]}

    def events(self, kind=None):
        return [r for r in self.hub.reports if r["op"] == "event" and (kind is None or r["kind"] == kind)]

    def values(self, key):
        return self.hub.appliances[key]["values"]
