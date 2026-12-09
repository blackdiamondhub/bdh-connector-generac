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

    BLACKOUT_END = SUNDAY + 2 * H + 10 * MIN

    def assert_not_advanced(self):
        """A failed page never counts as a complete read: history coverage stays where it was before the blackout."""
        cov = self.conn.state["exercise"].get("hist_cov") or {}
        self.assertLess(cov.get("read_at", 0), self.BLACKOUT_END)

    def test_a_valid_empty_history_after_a_blackout_proves_nothing(self):
        # History alone can't tell "didn't run" from "not recorded": a miss needs connected reads.
        self.assertEqual(self.result(), "unconfirmed")
        self.assertNotIn("exercise_missed", self.active())
        # ...but a valid empty page is a complete read, so coverage does advance (the control for assert_not_advanced).
        self.assertGreater(self.conn.state["exercise"]["hist_cov"]["read_at"], self.BLACKOUT_END)

    def test_an_unknown_envelope_proves_nothing(self):
        self.cloud.history_shape = lambda entries: {"items": entries}
        self.assertEqual(self.result(), "unconfirmed")
        self.assert_not_advanced()

    def test_a_204_proves_nothing(self):
        self.cloud.history_status = 204
        self.assertEqual(self.result(), "unconfirmed")
        self.assert_not_advanced()

    def test_a_malformed_item_proves_nothing(self):
        self.cloud.history_shape = lambda entries: {"statusHistory": [{"type": 1, "eventOccurred": None}]}
        self.assertEqual(self.result(), "unconfirmed")
        self.assert_not_advanced()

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
        # Later reads stop at page one (it reaches back past the cursor), so coverage may move; it never reaches the run.
        self.assertGreater(self.conn.state["exercise"]["hist_cov"]["back_to"], SUNDAY + 15 * MIN)


class UnclassifiedHistoryTests(Rig):
    """Connected reads all through the window, but a history row there has no status the hub can read.

    Every unknown form is folded to "no status" in one place (client.known_status): a missing or
    null type, Mobile Link's own 0 "Unknown", a code it hasn't used, a non-integer.
    """

    def _row_in_window(self, **row):
        self.connect()
        self.cloud.add_history(SUNDAY + 2 * MIN, None, "")
        self.cloud.history[0] = {k: v for k, v in self.cloud.history[0].items() if k != "type"}
        self.cloud.history[0].update(row)
        self.run_for(SUNDAY + 5 * H - self.clock.t)
        self.assertEqual(self.conn.state["exercise"]["occ"][str(int(SUNDAY))]["result"], "unconfirmed")
        self.assertNotIn("exercise_missed", self.active())

    def test_a_row_without_a_type_is_not_a_miss(self):
        self._row_in_window()

    def test_a_row_with_a_null_type_is_not_a_miss(self):
        self._row_in_window(type=None)

    def test_a_row_with_type_0_unknown_is_not_a_miss(self):
        self._row_in_window(type=0)

    def test_a_row_with_an_unmapped_type_is_not_a_miss(self):
        self._row_in_window(type=99)

    def test_a_row_with_a_non_integer_type_is_not_a_miss(self):
        self._row_in_window(type="Exercising")

    def test_without_such_a_row_it_is_a_miss(self):
        self.connect()
        self.run_for(SUNDAY + 5 * H - self.clock.t)
        self.assertEqual(self.conn.state["exercise"]["occ"][str(int(SUNDAY))]["result"], "missed")

    def test_a_ready_row_in_the_window_is_still_a_miss(self):
        """The control: a row with a known, non-running status doesn't block a proved miss."""
        self.connect()
        self.cloud.add_history(SUNDAY + 2 * MIN, 1, "Ready to run")
        self.run_for(SUNDAY + 5 * H - self.clock.t)
        self.assertEqual(self.conn.state["exercise"]["occ"][str(int(SUNDAY))]["result"], "missed")


class KnownStatusTests(unittest.TestCase):
    def test_every_unknown_form_is_none(self):
        from generac.connector import client

        for v in (None, 0, 9, 99, -1, "x", "", 1.5, [], {}):
            self.assertIsNone(client.known_status(v), v)
        for v in range(1, 9):
            self.assertEqual(client.known_status(v), v)
            self.assertEqual(client.known_status(str(v)), v)
