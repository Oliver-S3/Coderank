#!/usr/bin/env python3
"""Tests for the status API's record download route guard."""
import unittest
from pathlib import Path

import status_server


class TestPerfProbeStatus(unittest.TestCase):
    def test_perf_state_has_time_based_card(self):
        import time as _time
        started = _time.strftime("%Y-%m-%dT%H:%M:%S")
        current = status_server.current_from_state(
            {"pid": 1, "model": "m", "suite": "perf",
             "started": started, "log": "records/x-perf.log"})
        self.assertIsNotNone(current)
        self.assertEqual(current["suite"], "perf")
        self.assertEqual(current["model"], "m")
        self.assertIsNotNone(current["elapsed_s"])
        self.assertTrue(current["timed"])
        self.assertGreaterEqual(current["progress"], 0.02)
        self.assertLessEqual(current["progress"], 0.97)


class TestRecordPath(unittest.TestCase):
    def test_accepts_existing_record_json(self):
        records = list(status_server.RECORDS.glob("*-bench.json"))
        if not records:
            self.skipTest("no records on disk")
        path = status_server.record_path(records[0].name)
        self.assertIsNotNone(path)
        self.assertEqual(path.parent, status_server.RECORDS.resolve())

    def test_rejects_traversal_and_non_json(self):
        for name in ("../app.py", "x/../y.json", "app.py",
                     "/etc/passwd", "nope.json", ""):
            self.assertIsNone(status_server.record_path(name), name)


if __name__ == "__main__":
    unittest.main()
