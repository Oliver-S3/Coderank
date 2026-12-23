"""Parsing tests for the recon-app-11 verifier's <file path> blocks."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sandboxes" / "recon"))

import server  # noqa: E402


class TestFileBlockParsing(unittest.TestCase):
    def _parse(self, text):
        return [(m.group("path"), m.group("body"))
                for m in server.FILE_BLOCK.finditer(text)]

    def test_canonical_closing_tag(self):
        self.assertEqual(self._parse('<file path="a.py">\nx=1\n</file>'),
                         [("a.py", "x=1")])

    def test_closing_tag_repeating_the_path(self):
        # qwen4 closes with </file path="...">; it must still materialize.
        text = ('<file path="a.py">\nx=1\n</file path="a.py">\n'
                '<file path="b.py">\ny=2\n</file path="b.py">')
        self.assertEqual(self._parse(text), [("a.py", "x=1"), ("b.py", "y=2")])

    def test_single_quotes_and_spaced_close(self):
        self.assertEqual(self._parse("<file path='c.py'>\nz=3\n</file >"),
                         [("c.py", "z=3")])

    def test_body_with_inner_markup(self):
        text = ('<file path="d.py">\nprint("<x>")\n</file path="d.py">')
        self.assertEqual(self._parse(text), [("d.py", 'print("<x>")')])


if __name__ == "__main__":
    unittest.main()
