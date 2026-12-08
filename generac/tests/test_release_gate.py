"""Finding 9: nothing is released while the owner's manual references are pending (plan §8.1)."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RELEASE = ROOT / ".github" / "workflows" / "release.yml"
REFS = ROOT / "generac" / "connector" / "knowledge" / "manual-refs.md"


def gate_blocks(text):
    """What the release.yml manual-gate step does (grep -qi 'Status: pending')."""
    return re.search(r"status: pending", text, re.I) is not None


@unittest.skipUnless(RELEASE.exists(), "needs the source tree, not an installed wheel")
class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.yml = RELEASE.read_text(encoding="utf-8")

    def test_the_release_job_needs_the_manual_gate(self):
        release = self.yml.split("\n  release:", 1)
        self.assertEqual(len(release), 2, "release job missing")
        self.assertIn("\n    needs: manual-gate", release[1])
        gate = self.yml.split("\n  manual-gate:", 1)
        self.assertEqual(len(gate), 2, "manual-gate job missing")
        self.assertIn("grep -qi 'Status: pending'", gate[1])
        self.assertIn("knowledge/manual-refs.md", gate[1])
        self.assertIn("exit 1", gate[1])

    def test_the_gate_matches_the_pending_marker(self):
        self.assertTrue(gate_blocks("**Status: pending.** The how-to steps"))
        self.assertFalse(gate_blocks("**Status: checked.** Edition 2024-03"))

    def test_checked_refs_name_an_edition_and_a_page_for_every_row(self):
        text = REFS.read_text(encoding="utf-8")
        if gate_blocks(text):
            self.skipTest("references pending: the release gate blocks publishing")
        self.assertNotIn("_(to fill in)_", text)
        rows = [r for r in text.splitlines() if r.startswith("| ") and "---" not in r][1:]
        self.assertTrue(rows)
        for row in rows:
            cells = [c.strip() for c in row.strip("|").split("|")]
            self.assertTrue(cells[2], row)
            self.assertEqual(cells[3], "yes", row)
