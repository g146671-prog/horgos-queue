#!/usr/bin/env python3
"""Тесты сборщика официального ZLA: обход разрыва в нумерации.

Playwright и сеть не нужны: портал подменяется FakePortal.
Запуск: python -m unittest discover -s scraper/tests -v
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime as dt
from datetime import timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import official_zla as Z  # noqa: E402

TMP_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_tmp")
os.makedirs(TMP_ROOT, exist_ok=True)


def remove(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


class FakePortal:
    def __init__(self, statuses, default="未放行"):
        self.statuses = statuses
        self.default = default
        self.calls = []
        self.delay = 0

    def query(self, n, tries=3):
        self.calls.append(n)
        return self.statuses.get(n, self.default)


class AdvanceTest(unittest.TestCase):
    def setUp(self):
        self.saved_log = Z.log
        Z.log = lambda *a, **k: None

    def tearDown(self):
        Z.log = self.saved_log

    def test_window_advance(self):
        portal = FakePortal({101: "未放行", 102: "未放行", 103: Z.PASSED})
        last, _checks, results = Z.advance(portal, 100, 110, delay=0)
        self.assertEqual(last, 103)
        self.assertEqual(results[103], Z.PASSED)

    def test_gap_resyncs_down_from_hint(self):
        statuses = {n: "未放行" for n in range(101, 109)}
        statuses[150] = "未放行"
        statuses[149] = Z.PASSED
        portal = FakePortal(statuses)
        last, _checks, results = Z.advance(portal, 100, 150, delay=0)
        self.assertEqual(last, 149)
        self.assertIn(150, results)
        self.assertIn(149, results)

    def test_booked_status_is_not_passed(self):
        self.assertIn("已预约", Z.KNOWN)
        portal = FakePortal({150: "已预约", 149: Z.PASSED})
        last, _checks, results = Z.advance(portal, 100, 150, delay=0)
        self.assertEqual(last, 149)
        self.assertEqual(results[150], "已预约")

    def test_no_hint_keeps_last(self):
        portal = FakePortal({})
        last, _checks, _results = Z.advance(portal, 100, None, delay=0)
        self.assertEqual(last, 100)

    def test_close_hint_does_not_resync(self):
        portal = FakePortal({})
        last, _checks, _results = Z.advance(portal, 100, 105, delay=0)
        self.assertEqual(last, 100)

    def test_rejected_number_is_not_passed(self):
        portal = FakePortal({150: "已退回"}, default="未放行")
        last, _checks, _results = Z.advance(portal, 100, 150, delay=0)
        self.assertEqual(last, 100)
        self.assertIn(150, portal.calls)

    def test_resync_budget_is_bounded(self):
        portal = FakePortal({}, default="未放行")
        last, checks, _results = Z.advance(portal, 100, 300, delay=0)
        self.assertEqual(last, 100)
        self.assertLessEqual(checks, Z.MAX_CHECKS + Z.RESYNC_CHECKS)


class BoardHintTest(unittest.TestCase):
    def setUp(self):
        self.saved = Z.load_json

    def tearDown(self):
        Z.load_json = self.saved

    def test_prefers_board_right(self):
        Z.load_json = lambda path, default: {
            "types": {"ZLA": {"current": 6050, "right": 6210}},
        }
        self.assertEqual(Z.board_hint("data.json"), 6210)

    def test_falls_back_to_current(self):
        Z.load_json = lambda path, default: {
            "types": {"ZLA": {"current": 6050}},
        }
        self.assertEqual(Z.board_hint("data.json"), 6050)

    def test_missing_zla(self):
        Z.load_json = lambda path, default: {"types": {}}
        self.assertIsNone(Z.board_hint("data.json"))


class SaneStateTest(unittest.TestCase):
    def setUp(self):
        self.saved = Z.log
        Z.log = lambda *a, **k: None

    def tearDown(self):
        Z.log = self.saved

    def test_resets_state_above_fresh_board(self):
        last, hint = Z.sane_state(8040, 6774, 600, 8040)
        self.assertEqual(last, 6773)
        self.assertEqual(hint, 6774)

    def test_allows_queue_hint_within_margin(self):
        last, hint = Z.sane_state(6773, 6774, 600, 6800)
        self.assertEqual(last, 6773)
        self.assertEqual(hint, 6800)

    def test_allows_hint_when_board_is_stale(self):
        last, hint = Z.sane_state(6773, 6774, 9000, 6900)
        self.assertEqual(last, 6773)
        self.assertEqual(hint, 6900)

    def test_without_board_uses_queue(self):
        last, hint = Z.sane_state(6773, None, None, 6800)
        self.assertEqual(last, 6773)
        self.assertEqual(hint, 6800)

    def test_board_age(self):
        now = dt.now(timezone.utc) + timedelta(hours=8)
        self.saved_load = Z.load_json
        Z.load_json = lambda path, default: {
            "board_time": now.strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            self.assertLess(Z.board_age("data.json"), 10)
        finally:
            Z.load_json = self.saved_load


class QueueHintTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(TMP_ROOT, "official-hint-test.json")
        remove(self.path)

    def tearDown(self):
        remove(self.path)

    def test_reads_last_passed(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"last_passed": 6725}, f)
        self.assertEqual(Z.queue_hint(self.path), 6725)

    def test_missing_is_none(self):
        self.assertIsNone(Z.queue_hint(self.path))


if __name__ == "__main__":
    unittest.main()
