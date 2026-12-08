"""The committed replays (knowledge/replay) are what the connector produces now, and cover the hub handoff."""

import json
import unittest

from generac.tests.replay import REPLAY, SCENARIOS, dump, produce


class ReplayTests(unittest.TestCase):
    def test_committed_replays_match_the_connector(self):
        for name in SCENARIOS:
            with self.subTest(name):
                path = REPLAY / f"{name}.json"
                self.assertTrue(path.exists(), f"missing {path.name}: run python -m generac.tests.replay --write")
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), json.loads(dump(produce(name))),
                                 f"{path.name} is stale: run python -m generac.tests.replay --write")

    def test_the_replays_cover_the_handoff(self):
        fault_codes = {(e["signal"]["code"], e["signal"]["severity"], e["signal"]["active"])
                       for e in json.loads((REPLAY / "fault.json").read_text(encoding="utf-8")) if e["op"] == "signal"}
        self.assertIn(("fault", "critical", True), fault_codes)
        self.assertTrue(any(c == "fault" and not a for c, _, a in fault_codes))  # a clear (closed by code)
        link = [e["signal"] for e in json.loads((REPLAY / "comms_lost.json").read_text(encoding="utf-8"))
                if e["op"] == "signal" and e["signal"]["code"] == "device_link"]
        self.assertIn("problem", [s["severity"] for s in link if s["active"]])
        ex = json.loads((REPLAY / "exercise_ok.json").read_text(encoding="utf-8"))
        self.assertIn("exercise_completed", [e.get("kind") for e in ex if e["op"] == "event"])
