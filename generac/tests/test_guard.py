"""No live identifiers anywhere in the package: the Sun Peaks generator, its serial, real emails or tokens.

The live values are kept here only as SHA-256 digests, so this file doesn't carry them either.
"""

import hashlib
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # the repo (or the installed site-packages dir holding generac/)
PKG = Path(__file__).resolve().parents[1]

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ALLOWED_EMAIL_DOMAINS = ("example.invalid", "example.com", "example.org", "users.noreply.github.com")
JWT = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")
TEXT = {".py", ".json", ".md", ".toml", ".yml", ".yaml", ".txt", ".cfg", ".html"}


def _digests():
    from generac.tests import _live

    return set(_live.DIGESTS)


def _files():
    roots = [PKG]
    for extra in ("README.md", "CHANGELOG.md", "pyproject.toml", ".github"):
        p = ROOT / extra
        if p.exists():
            roots.append(p)
    for r in roots:
        for p in ([r] if r.is_file() else r.rglob("*")):
            if p.is_file() and p.suffix in TEXT and "__pycache__" not in p.parts:
                yield p


def _tokens(text):
    """Every digit run and every alphanumeric word of 6+ characters (what an id or serial looks like)."""
    return set(re.findall(r"[A-Za-z0-9]{6,}", text))


class NoLiveIdentifiersTests(unittest.TestCase):
    def test_no_live_apparatus_id_or_serial(self):
        digests = _digests()
        for path in _files():
            text = path.read_text(encoding="utf-8", errors="replace")
            for tok in _tokens(text):
                h = hashlib.sha256(tok.upper().encode()).hexdigest()
                self.assertNotIn(h, digests, f"a live identifier is in {path.name}")

    def test_only_example_emails(self):
        for path in _files():
            text = path.read_text(encoding="utf-8", errors="replace")
            for m in EMAIL.finditer(text):
                domain = m.group(0).rsplit("@", 1)[1].lower()
                self.assertTrue(domain.endswith(ALLOWED_EMAIL_DOMAINS), f"{path.name}: an email address")

    def test_no_tokens(self):
        for path in _files():
            text = path.read_text(encoding="utf-8", errors="replace")
            self.assertIsNone(JWT.search(text), f"{path.name}: something like a JWT")
            for kind in ("EC PRIVATE KEY", "PRIVATE KEY"):
                self.assertNotIn("-----BEGIN " + kind + "-----", text, path.name)

    def test_the_guard_catches_a_planted_identifier(self):
        """The class test: the scanner finds a digest-listed value wherever it is."""
        planted = "QQ1234567"
        digests = {hashlib.sha256(planted.encode()).hexdigest()}
        found = [t for t in _tokens(f'{{"serialNumber": "{planted.lower()}"}}')
                 if hashlib.sha256(t.upper().encode()).hexdigest() in digests]
        self.assertEqual(found, [planted.lower()])

    def test_the_live_list_is_not_empty(self):
        self.assertGreaterEqual(len(_digests()), 2)
