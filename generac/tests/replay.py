"""The connector's side of the hub handoff, recorded: ``knowledge/replay/*.json``.

Each scenario runs the real connector against the fake cloud and records what
it sent the hub, in order: ``{"t": seconds from the start, "op": "report" |
"signal" | "event", ...}``. Every ``*_at`` time in the values is made
relative to the start too, so the hub's tests can replay a file on their own
clock (``t0 + t``). The data is synthetic (apparatus 100001); no live values.

Regenerate after a deliberate change with::

    python -m generac.tests.replay --write

``test_replay`` fails when a committed file no longer matches what the
connector produces.
"""

import json
import sys
from pathlib import Path

from generac.tests.rig import SUNDAY, Rig

REPLAY = Path(__file__).resolve().parents[1] / "connector" / "knowledge" / "replay"
H = 3600


def _rel(value, start):
    return None if value is None else round(float(value) - start, 3)


def _clean(entry, start):
    out = {k: v for k, v in entry.items() if k not in ("app", "key")}
    if "values" in out:
        out["values"] = {k: (_rel(v, start) if k.endswith("_at") and isinstance(v, (int, float)) else v)
                         for k, v in out["values"].items()}
    if "observed_at" in out and isinstance(out["observed_at"], (int, float)):
        out["observed_at"] = _rel(out["observed_at"], start)
    if "data" in out and isinstance(out["data"], dict):
        out["data"] = {k: (_rel(v, start) if k.endswith("_at") and isinstance(v, (int, float)) else v)
                       for k, v in out["data"].items()}
    return out


class _Recorder(Rig):
    """A Rig used as a library (not collected as a test)."""

    __test__ = False
    start = SUNDAY - 2 * H

    def runTest(self):  # pragma: no cover - required by TestCase, never run
        pass

    def record(self, seconds):
        start = self.clock.t
        out = []
        seen = len(self.hub.reports)
        end = start + seconds
        while self.clock.t < end:
            d = self.conn.pass_once()
            for entry in self.hub.reports[seen:]:
                out.append({"t": round(self.clock.t - start, 3), **_clean(entry, start)})
            seen = len(self.hub.reports)
            self.clock.advance(min(d, max(1.0, end - self.clock.t)))
        return out


def _scenario(setup, seconds):
    r = _Recorder()
    r.setUp()
    try:
        r.settings["exercise_mode"] = "schedule"
        r.connect()
        setup(r, r.clock.t)
        return r.record(seconds)
    finally:
        r.doCleanups()


def exercise_ok(r, t):
    """A normal weekly exercise: Sunday 12:04 MST, 12 minutes, back to Ready."""
    r.cloud.at(SUNDAY, apparatusStatus=3, statusLabel="Exercising")
    r.cloud.at(SUNDAY + 12 * 60, apparatusStatus=1, statusLabel="Ready")


def fault(r, t):
    """Ready, a fault for an hour (urgent after two reads), then cleared."""
    r.cloud.at(t + 30 * 60, apparatusStatus=5, statusLabel="Fault", alarmEcodeLabel="Low Oil Pressure")
    r.cloud.at(t + 90 * 60, apparatusStatus=1, statusLabel="Ready", alarmEcodeLabel=None)


def comms_lost(r, t):
    """Mobile Link loses the generator for 8 hours (check, then problem at 6 h), then it's back."""
    r.cloud.at(t + 30 * 60, isConnected=False, apparatusStatus=7, statusLabel="Disconnected",
               lastSeen=t + 25 * 60)
    r.cloud.at(t + 8.5 * H, isConnected=True, apparatusStatus=1, statusLabel="Ready", lastSeen=t + 8.5 * H)


SCENARIOS = {
    "exercise_ok": (exercise_ok, 4 * H),
    "fault": (fault, 3 * H),
    "comms_lost": (comms_lost, 10 * H),
}


def produce(name):
    setup, seconds = SCENARIOS[name]
    return _scenario(setup, seconds)


def dump(entries):
    return "[\n" + ",\n".join(json.dumps(e, sort_keys=True, separators=(",", ":")) for e in entries) + "\n]\n"


if __name__ == "__main__":
    if "--write" in sys.argv:
        REPLAY.mkdir(parents=True, exist_ok=True)
        for name in SCENARIOS:
            (REPLAY / f"{name}.json").write_text(dump(produce(name)), encoding="utf-8", newline="\n")
            print("wrote", name)
