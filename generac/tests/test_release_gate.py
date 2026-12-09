"""Nothing is released until the owner's manual references are explicitly verified (plan §8.1).

release.yml's manual-gate job runs scripts/manual-gate.sh. The script must fail when the
references file is missing, pending, lacks the verified marker, names no edition, or has a row
without a page or without "yes"; and pass on the committed file.
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RELEASE = ROOT / ".github" / "workflows" / "release.yml"
GATE = ROOT / "scripts" / "manual-gate.sh"
REFS = ROOT / "generac" / "connector" / "knowledge" / "manual-refs.md"


@unittest.skipUnless(RELEASE.exists() and GATE.exists(), "needs the source tree, not an installed wheel")
@unittest.skipUnless(shutil.which("sh") and shutil.which("awk") and shutil.which("grep"), "needs sh, grep and awk")
class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.yml = RELEASE.read_text(encoding="utf-8")
        self.good = REFS.read_text(encoding="utf-8")
        self.dir = Path(tempfile.mkdtemp(prefix="gate-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def gate(self, text=None, path=None):
        """The gate's exit code on ``text`` (or on ``path`` as given, which may not exist)."""
        if path is None:
            path = self.dir / "manual-refs.md"
            path.write_text(text, encoding="utf-8", newline="\n")
        return subprocess.run(["sh", str(GATE), str(path)], capture_output=True, text=True).returncode

    def test_the_release_job_needs_the_manual_gate(self):
        release = self.yml.split("\n  release:", 1)
        self.assertEqual(len(release), 2, "release job missing")
        self.assertIn("\n    needs: manual-gate", release[1])
        gate = self.yml.split("\n  manual-gate:", 1)
        self.assertEqual(len(gate), 2, "manual-gate job missing")
        self.assertIn("run: sh scripts/manual-gate.sh generac/connector/knowledge/manual-refs.md",
                      gate[1].split("\n  release:", 1)[0])

    def test_the_committed_references_pass(self):
        self.assertEqual(self.gate(self.good), 0)
        self.assertEqual(self.gate(path=REFS), 0)

    def test_a_missing_file_fails(self):
        self.assertEqual(self.gate(path=self.dir / "nope.md"), 1)

    def test_pending_fails(self):
        self.assertEqual(self.gate(self.good.replace("**Status: verified.**", "**Status: pending.**")), 1)
        self.assertEqual(self.gate(self.good + "\nStatus: pending\n"), 1)

    def test_no_verified_marker_fails(self):
        self.assertEqual(self.gate(self.good.replace("**Status: verified.**", "**Status: checked.**")), 1)
        self.assertEqual(self.gate(self.good.replace("**Status: verified.**", "Status: verified")), 1)
        self.assertEqual(self.gate("# Owner's manual references\n"), 1)

    def test_no_edition_fails(self):
        lines = [ln for ln in self.good.splitlines() if not ln.startswith("Manual edition:")]
        self.assertEqual(self.gate("\n".join(lines) + "\n"), 1)

    def test_an_unchecked_row_fails(self):
        row = next(ln for ln in self.good.splitlines() if ln.startswith("| `HOWTO_AUTO`"))
        self.assertEqual(self.gate(self.good.replace(row, row[: row.rindex("yes")] + "no |")), 1)
        self.assertEqual(self.gate(self.good.replace(row, row[: row.rindex("yes")] + " |")), 1)

    def test_a_row_without_a_page_fails(self):
        row = next(ln for ln in self.good.splitlines() if ln.startswith("| `HOWTO_AUTO`"))
        cells = row.split("|")
        cells[3] = " "
        self.assertEqual(self.gate(self.good.replace(row, "|".join(cells))), 1)

    def test_no_rows_fails(self):
        text = "\n".join(ln for ln in self.good.splitlines() if not ln.startswith("|")) + "\n"
        self.assertEqual(self.gate(text), 1)
