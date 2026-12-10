#!/usr/bin/env python3
"""Тесты сборщика табло (scrape.py): разметка, история, официальный ZLA.

Сеть не нужна: страница табло — локальная строка, файлы — в scraper/tests/_tmp.
Запуск: python -m unittest discover -s scraper/tests -v
"""
import datetime as dt
import json
import os
import sys
import unittest
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import scrape as S  # noqa: E402

# Песочница может запрещать запись в системный %TEMP% и создание вложенных
# каталогов, поэтому тестовые файлы кладём плоско рядом с тестами.
TMP_ROOT = os.path.join(HERE, "_tmp")
os.makedirs(TMP_ROOT, exist_ok=True)


def tmp_path(name):
    """Уникальный путь для тестового файла (каталог не создаётся)."""
    return os.path.join(TMP_ROOT, "%s-%s" % (uuid.uuid4().hex[:10], name))


def remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


PAGE = """<!DOCTYPE html><html><body>
<div id="board-time">2026-11-30 16:31:05</div>
<div class="tn">Car Carrier Trailer (ZLA)</div>
<div class="tnum" id="num-ZLA">4 879</div>
<div class="trange">4 860 — 4 879</div>
<div class="tstats">
  <div>сегодня <b>91</b></div>
  <div>вчера <b>160</b></div>
  <div>позавчера <b>142</b></div>
</div>
<div class="tn">Bonded (ZBA)</div>
<div class="tnum" id="num-ZBA">14 047</div>
<div class="trange" data-x="1">14 009 - 14 047</div>
<div class="tstats">
  <div>сегодня <b>60</b></div>
  <div>вчера <b>51</b></div>
  <div>позавчера <b>60</b></div>
</div>
</body></html>"""

INCOMPLETE = PAGE.replace(
    '<div class="tnum" id="num-ZBA">14 047</div>',
    '<div class="tnum" id="num-ZBA">xorgos.com</div>',
)


class ParseTest(unittest.TestCase):
    def test_parse_tiles(self):
        board_time, types, incomplete = S.parse(PAGE)
        self.assertEqual(board_time, "2026-11-30 16:31:05")
        self.assertEqual(incomplete, 0)
        self.assertEqual(set(types), {"ZLA", "ZBA"})

        zla = types["ZLA"]
        self.assertEqual(zla["name"], "Car Carrier Trailer")
        self.assertEqual(zla["current"], 4879)   # пробелы внутри числа снимаются
        self.assertEqual(zla["left"], 4860)
        self.assertEqual(zla["right"], 4879)
        self.assertEqual(zla["today"], 91)
        self.assertEqual(zla["yesterday"], 160)
        self.assertEqual(zla["day_before"], 142)

    def test_incomplete_tile_is_skipped(self):
        _board, types, incomplete = S.parse(INCOMPLETE)
        self.assertEqual(incomplete, 1)
        self.assertEqual(set(types), {"ZLA"})  # категория не публикуется частично

    def test_parse_without_board_time_fails(self):
        with self.assertRaises(ValueError):
            S.parse(PAGE.replace('id="board-time"', 'id="board-clock"'))

    def test_digits_and_count_strip_scraping_marker(self):
        self.assertEqual(S.digits("xorgos.com 14 047"), 14047)
        self.assertEqual(S.digits("4 879"), 4879)
        self.assertEqual(S.count("xorgos.com"), None)
        self.assertEqual(S.count("91 шт."), 91)


class HistoryTest(unittest.TestCase):
    def setUp(self):
        _board, self.types, _inc = S.parse(PAGE)

    def test_update_writes_daily_and_snapshot(self):
        hist = {}
        S.update(hist, "2026-11-30 16:31:05", self.types, "2026-11-30T08:31:42Z")
        self.assertEqual(hist["daily"]["ZLA"]["2026-11-29"], 160)
        self.assertEqual(hist["daily"]["ZLA"]["2026-11-28"], 142)
        self.assertEqual(len(hist["snapshots"]), 1)
        self.assertEqual(hist["snapshots"][0]["current"]["ZLA"], 4879)

        S.update(hist, "2026-11-30 16:31:05", self.types, "2026-11-30T08:46:00Z")
        self.assertEqual(len(hist["snapshots"]), 1)  # то же время табло — без дубля

        S.update(hist, "2026-12-01 00:05:00", self.types, "2026-12-01T16:05:00Z")
        self.assertEqual(len(hist["snapshots"]), 2)
        self.assertEqual(hist["last"]["board_time"], "2026-12-01 00:05:00")

    def test_public_view_excludes_today_and_limits_history(self):
        hist = {}
        for day in range(1, 31):
            hist.setdefault("daily", {}).setdefault("ZLA", {})[
                "2026-10-%02d" % day
            ] = day
        hist["daily"]["ZLA"]["2026-11-30"] = 999  # сегодняшний день неполный
        hist["last"] = {
            "board_time": "2026-11-30 16:31:05",
            "fetched_utc": "2026-11-30T08:31:42Z",
            "types": self.types,
        }
        view = S.public_view(hist)
        daily = view["types"]["ZLA"]["daily"]
        self.assertEqual(len(daily), 30)
        self.assertNotIn("2026-11-30", [d["date"] for d in daily])
        self.assertEqual(daily[-1]["date"], "2026-10-30")
        self.assertEqual(view["board_time"], "2026-11-30 16:31:05")


class OfficialZlaTest(unittest.TestCase):
    def setUp(self):
        self.path = tmp_path("official-zla.json")
        self.saved = (S.OFFICIAL_ZLA, S.OFFICIAL_MAX_AGE, S.log)
        S.OFFICIAL_ZLA = self.path
        S.OFFICIAL_MAX_AGE = 3600
        S.log = lambda *a, **k: None   # ожидаемые предупреждения не шумят в CI

    def tearDown(self):
        S.OFFICIAL_ZLA, S.OFFICIAL_MAX_AGE, S.log = self.saved
        remove(self.path)

    def write(self, fetched_utc):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"last_passed": 4879, "fetched_utc": fetched_utc}, f)

    def test_fresh_snapshot_is_used(self):
        self.write(dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual(S.official_zla(), 4879)
        self.assertEqual(S.official_snapshot()["last_passed"], 4879)

    def test_stale_snapshot_is_ignored(self):
        old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)
        self.write(old.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertIsNone(S.official_zla())

    def test_missing_file_is_not_an_error(self):
        self.assertIsNone(S.official_zla())


class OfficialPublishTest(unittest.TestCase):
    """Когда xorgos недоступен, публикуем хотя бы официальный ZLA."""

    def setUp(self):
        self.path = tmp_path("data.json")
        self.saved = (S.PUBLIC, S.DATA_DIR)
        S.PUBLIC = self.path
        self.snap = {"last_passed": 6711, "fetched_utc": "2026-12-10T10:45:00Z"}

    def tearDown(self):
        S.PUBLIC, S.DATA_DIR = self.saved
        remove(self.path)

    def write(self, obj):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)

    def read(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)

    def test_publishes_only_official_zla(self):
        self.write({
            "board_time": "2026-12-09 22:00:00",
            "fetched_utc": "2026-12-09T14:00:00Z",
            "types": {
                "ZLA": {"name": "Car Carrier Trailer", "current": 6700},
                "ZZA": {"name": "Oversized", "current": 1},
            },
        })
        self.assertTrue(S.publish_official_only(self.snap, "2026-12-10T11:00:00Z"))
        out = self.read()
        self.assertEqual(out["types"]["ZLA"]["current"], 6711)
        self.assertTrue(out["types"]["ZLA"]["official"])
        self.assertEqual(out["types"]["ZZA"]["current"], 1)
        self.assertEqual(out["board_time"], "2026-12-09 22:00:00")
        self.assertEqual(out["fetched_utc"], "2026-12-10T11:00:00Z")
        self.assertEqual(out["official_fetched_utc"], "2026-12-10T10:45:00Z")
        self.assertTrue(out["degraded"])

    def test_missing_data_json_is_not_an_error(self):
        self.assertFalse(S.publish_official_only(self.snap, "2026-12-10T11:00:00Z"))

    def test_prefers_newer_published_web_file(self):
        root = os.path.join(TMP_ROOT, "pub-" + uuid.uuid4().hex[:8])
        os.makedirs(os.path.join(root, "data"))
        os.makedirs(os.path.join(root, "web", "data"))
        self.addCleanup(remove, os.path.join(root, "web", "data", "data.json"))
        self.addCleanup(remove, os.path.join(root, "data", "data.json"))
        S.DATA_DIR = os.path.join(root, "data")
        S.PUBLIC = os.path.join(root, "data", "data.json")
        with open(S.PUBLIC, "w", encoding="utf-8") as f:
            json.dump({
                "board_time": "2026-12-09 05:01:18",
                "fetched_utc": "2026-12-09T21:01:55Z",
                "types": {"ZLA": {"current": 6600}, "ZZA": {"current": 1}},
            }, f)
        with open(os.path.join(root, "web", "data", "data.json"), "w", encoding="utf-8") as f:
            json.dump({
                "board_time": "2026-12-10 18:47:15",
                "fetched_utc": "2026-12-10T10:47:55Z",
                "types": {"ZLA": {"current": 6700}, "ZZA": {"current": 2}},
            }, f)
        self.assertTrue(S.publish_official_only(self.snap, "2026-12-10T11:00:00Z"))
        with open(S.PUBLIC, encoding="utf-8") as f:
            out = json.load(f)
        self.assertEqual(out["board_time"], "2026-12-10 18:47:15")
        self.assertEqual(out["types"]["ZZA"]["current"], 2)
        self.assertEqual(out["types"]["ZLA"]["current"], 6711)


class RunOnceFallbackTest(unittest.TestCase):
    def test_board_failure_publishes_official_and_returns(self):
        saved = (S.read_board, S.official_snapshot, S.publish_official_only, S.HISTORY)
        calls = []
        S.HISTORY = tmp_path("history.json")
        S.read_board = lambda: (_ for _ in ()).throw(RuntimeError("xorgos down"))
        S.official_snapshot = lambda: {"last_passed": 6711, "fetched_utc": "2026-12-10T10:45:00Z"}
        S.publish_official_only = lambda snap, fetched: calls.append((snap, fetched)) or True
        try:
            S.run_once()
        finally:
            S.read_board, S.official_snapshot, S.publish_official_only, S.HISTORY = saved
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0]["last_passed"], 6711)


class FetchTest(unittest.TestCase):
    def test_file_url(self):
        path = tmp_path("board.html")
        with open(path, "w", encoding="utf-8") as f:
            f.write("<html>ZLA</html>")
        self.addCleanup(remove, path)
        self.assertEqual(S.fetch("file://" + path), "<html>ZLA</html>")


class SeedTest(unittest.TestCase):
    def test_seed_does_not_overwrite_working_history(self):
        path = tmp_path("seed.json")
        self.addCleanup(remove, path)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"daily": {"ZLA": {"2026-11-01": 100, "2026-11-02": 110}}}, f)
        saved = S.SEED_FILE
        S.SEED_FILE = path
        try:
            hist = {"daily": {"ZLA": {"2026-11-02": 111}}}
            S.seed(hist)
        finally:
            S.SEED_FILE = saved
        self.assertEqual(hist["daily"]["ZLA"]["2026-11-01"], 100)
        self.assertEqual(hist["daily"]["ZLA"]["2026-11-02"], 111)


if __name__ == "__main__":
    unittest.main()
