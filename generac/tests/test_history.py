"""Finding 3: status history pages are validated before they can prove anything.

Only Mobile Link's real envelope, ``{"statusHistory": [...]}``, is a page. An
unknown envelope, a malformed item, a 204 or a failed page is never an empty
(complete) page, so it can never prove a missed exercise.
"""

import unittest

from generac.connector import client

from .rig import SUNDAY, Rig

MIN = 60
H = 3600
ISO = "2026-12-13T19:04:00.000Z"


class ParseHistoryPageTests(unittest.TestCase):
    def test_the_real_shape(self):
        page = client.parse_history_page({"statusHistory": [
            {"type": 1, "message": "Ready to run", "eventOccurred": "2026-12-13T19:16:00.000Z"},
            {"type": 3, "message": "Exercising", "eventOccurred": ISO}]})
        self.assertEqual(page.count, 2)
        self.assertEqual([e.status for e in page.entries], [1, 3])
        self.assertEqual(page.entries[1].at, SUNDAY)

    def test_an_empty_page_is_valid_and_complete(self):
        page = client.parse_history_page({"statusHistory": []})
        self.assertEqual((page.entries, page.count), ((), 0))

    def test_anything_else_is_not_a_page(self):
        good = {"type": 3, "message": "Exercising", "eventOccurred": ISO}
        for bad in (None, {}, [], [good], "x", {"items": [good]}, {"statusHistory": None},
                    {"statusHistory": {"0": good}}, {"statusHistory": [good, "x"]},
                    {"statusHistory": [{"type": 3, "message": "Exercising"}]},
                    {"statusHistory": [{"type": 3, "eventOccurred": "yesterday"}]}):
            self.assertIsNone(client.parse_history_page(bad), bad)
            self.assertEqual(client.parse_history(bad), [])


class HistoryCoverageTests(Rig):
    """Details reads fail over the exercise, so only a history read can show what happened."""

    def setUp(self):
        super().setUp()
        self.connect()
        self.run_for(SUNDAY - 20 * MIN - self.clock.t)
        self.cloud.fail["details"] = 500
        self.cloud.sticky.add("details")
        self.run_for(2 * H + 30 * MIN)
        self.cloud.sticky.discard("details")
        self.cloud.fail.pop("details", None)

    def result(self):
        self.run_for(SUNDAY + 5 * H - self.clock.t)
        return self.conn.state["exercise"]["occ"][str(int(SUNDAY))]["result"]

    def test_a_valid_empty_history_after_a_blackout_proves_nothing(self):
        # History alone can't tell "didn't run" from "not recorded": a miss needs connected reads.
        self.assertEqual(self.result(), "unconfirmed")
        self.assertNotIn("exercise_missed", self.active())

    def test_an_unknown_envelope_proves_nothing(self):
        self.cloud.history_shape = lambda entries: {"items": entries}
        self.assertEqual(self.result(), "unconfirmed")

    def test_a_204_proves_nothing(self):
        self.cloud.history_status = 204
        self.assertEqual(self.result(), "unconfirmed")

    def test_a_malformed_item_proves_nothing(self):
        self.cloud.history_shape = lambda entries: {"statusHistory": [{"type": 1, "eventOccurred": None}]}
        self.assertEqual(self.result(), "unconfirmed")

    def _entries(self):
        # The exercise, then 22 newer rows: the run is on the second page of 20.
        self.cloud.add_history(SUNDAY, 3, "Exercising")
        self.cloud.add_history(SUNDAY + 12 * MIN, 1, "Ready to run")
        for i in range(22):
            self.cloud.add_history(SUNDAY + 20 * MIN + i * MIN, 1, "Ready to run")

    def test_the_run_on_the_second_page_is_found(self):
        self._entries()
        self.assertEqual(self.result(), "ok")
        self.assertGreaterEqual(self.cloud.calls.count("history"), 2)

    def test_a_bad_second_page_proves_nothing(self):
        self._entries()
        self.cloud.history_shape = lambda e: {"statusHistory": e} if len(e) == 20 else {"statusHistory": "x"}
        self.assertEqual(self.result(), "unconfirmed")


class UnclassifiedHistoryTests(Rig):
    """Connected reads all through the window, but a history row there has no status the hub can read."""

    def test_a_row_without_a_type_is_not_a_miss(self):
        self.connect()
        self.cloud.add_history(SUNDAY + 2 * MIN, None, "")
        self.run_for(SUNDAY + 5 * H - self.clock.t)
        self.assertEqual(self.conn.state["exercise"]["occ"][str(int(SUNDAY))]["result"], "unconfirmed")
        self.assertNotIn("exercise_missed", self.active())

    def test_without_such_a_row_it_is_a_miss(self):
        self.connect()
        self.run_for(SUNDAY + 5 * H - self.clock.t)
        self.assertEqual(self.conn.state["exercise"]["occ"][str(int(SUNDAY))]["result"], "missed")
