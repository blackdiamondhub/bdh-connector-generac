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

    def test_a_valid_empty_history_proves_the_miss(self):
        self.assertEqual(self.result(), "missed")

    def test_an_unknown_envelope_proves_nothing(self):
        self.cloud.history_shape = lambda entries: {"items": entries}
        self.assertEqual(self.result(), "unconfirmed")

    def test_a_204_proves_nothing(self):
        self.cloud.history_status = 204
        self.assertEqual(self.result(), "unconfirmed")

    def test_a_malformed_item_proves_nothing(self):
        self.cloud.history_shape = lambda entries: {"statusHistory": [{"type": 1, "eventOccurred": None}]}
        self.assertEqual(self.result(), "unconfirmed")

    def _ready_entries(self):
        for i in range(25):  # one a minute, D-10 min to D+14 min: two pages of 20
            self.cloud.add_history(SUNDAY - 10 * MIN + i * MIN, 1, "Ready to run")

    def test_two_good_pages_prove_the_miss(self):
        self._ready_entries()
        self.assertEqual(self.result(), "missed")
        self.assertGreaterEqual(self.cloud.calls.count("history"), 2)

    def test_a_bad_second_page_proves_nothing(self):
        self._ready_entries()
        self.cloud.history_shape = lambda e: {"statusHistory": e} if len(e) == 20 else {"statusHistory": "x"}
        self.assertEqual(self.result(), "unconfirmed")
