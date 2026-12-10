#!/usr/bin/env python3
"""Тесты сервиса точного места в очереди (queue_api.py).

Playwright и сеть не нужны: портал подменяется FakePortal.
Запуск: python -m unittest discover -s scraper/tests -v
"""
import json
import os
import queue as queue_mod
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import queue_api as Q  # noqa: E402
from official_zla import CaptchaRequired  # noqa: E402

TMP_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_tmp")
os.makedirs(TMP_ROOT, exist_ok=True)


def remove(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def drain(q):
    while True:
        try:
            q.get_nowait()
        except queue_mod.Empty:
            return


def reset_state():
    with Q.CACHE_LOCK:
        Q.CACHE.clear()
    with Q.HITS_LOCK:
        Q.HITS.clear()
        Q.HITS_PRUNED = 0.0
    with Q.REFRESH_LOCK:
        Q.REFRESHING.clear()
    drain(Q.JOBS)
    drain(Q.REFRESH)
    Q.STATE.update(browser=False, last_ok=None, cooldown_until=0, started=time.time())


class AApiUnitTest(unittest.TestCase):
    """Чистые функции: результат, кэш, лимиты, фоновая очередь."""

    def setUp(self):
        reset_state()
        self.saved = (Q.PER_IP_GAP, Q.PER_IP_HOUR, Q.CACHE_MAX, Q.FRESH_TTL, Q.MAX_AGE,
                      Q.MAX_OPEN_FAILS, Q.log)
        Q.log = lambda *a, **k: None
        with Q.OPEN_FAILS_LOCK:
            Q.OPEN_FAILS = 0

    def tearDown(self):
        Q.PER_IP_GAP, Q.PER_IP_HOUR, Q.CACHE_MAX, Q.FRESH_TTL, Q.MAX_AGE = self.saved[:5]
        Q.MAX_OPEN_FAILS, Q.log = self.saved[5], self.saved[6]
        with Q.OPEN_FAILS_LOCK:
            Q.OPEN_FAILS = 0
        reset_state()

    def test_open_failures_give_up_for_systemd_restart(self):
        Q.MAX_OPEN_FAILS = 2
        with patch.object(Q, "open_portal", side_effect=RuntimeError("boom")):
            with patch.object(Q.os, "_exit") as ex:
                self.assertIsNone(Q.try_open())
                self.assertIsNone(Q.try_open())
                ex.assert_called_once_with(1)

    def test_open_success_resets_failures(self):
        with Q.OPEN_FAILS_LOCK:
            Q.OPEN_FAILS = 3
        with patch.object(Q, "open_portal", return_value=object()):
            self.assertIsNotNone(Q.try_open())
        self.assertEqual(Q.OPEN_FAILS, 0)

    def test_write_hint_keeps_max(self):
        path = os.path.join(TMP_ROOT, "queue-hint-test.json")
        remove(path)
        saved = Q.HINT_FILE
        Q.HINT_FILE = path
        try:
            Q.write_hint(6725)
            Q.write_hint(6700)
            with open(Q.HINT_FILE, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["last_passed"], 6725)
            Q.write_hint(6730)
            with open(Q.HINT_FILE, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["last_passed"], 6730)
        finally:
            Q.HINT_FILE = saved
            remove(path)

    def test_result_for(self):
        passed = Q.result_for("ZLA000001", {"status": "已放行", "ranking": 0})
        self.assertEqual(passed["ahead"], 0)
        waiting = Q.result_for("ZLA000001", {"status": "未放行", "ranking": 774})
        self.assertEqual(waiting["ahead"], 774)
        unknown = Q.result_for("ZLA000001", {"status": "无数据", "ranking": None})
        self.assertIsNone(unknown["ahead"])
        self.assertFalse(unknown["cached"])

    def test_booked_status_is_waiting(self):
        booked = Q.result_for("ZLA000001", {"status": "已预约", "ranking": 12})
        self.assertEqual(booked["ahead"], 12)
        unknown = Q.result_for("ZLA000001", {"status": "已预约", "ranking": None})
        self.assertIsNone(unknown["ahead"])

    def test_cache_payload_marks_fresh_and_stale(self):
        Q.cache_put("ZLA000001", Q.result_for("ZLA000001", {"status": "未放行", "ranking": 10}))
        now = time.time()
        fresh = Q.cached_payload(Q.cache_get("ZLA000001"), now)
        self.assertTrue(fresh["cached"])
        self.assertFalse(fresh["stale"])
        self.assertEqual(fresh["age"], 0)

        Q.CACHE["ZLA000001"]["ts"] = now - Q.FRESH_TTL - 100
        stale = Q.cached_payload(Q.cache_get("ZLA000001"), now)
        self.assertTrue(stale["stale"])
        self.assertGreaterEqual(stale["age"], Q.FRESH_TTL + 100)

    def test_cache_evicts_oldest(self):
        Q.CACHE_MAX = 2
        for n in (1, 2, 3):
            num = "ZLA%06d" % n
            Q.cache_put(num, Q.result_for(num, {"status": "未放行", "ranking": n}))
            Q.CACHE[num]["ts"] = 100 + n
        self.assertNotIn("ZLA000001", Q.CACHE)
        self.assertEqual(set(Q.CACHE), {"ZLA000002", "ZLA000003"})

    def test_rate_limit_gap_and_hour(self):
        Q.PER_IP_GAP, Q.PER_IP_HOUR = 10, 100
        self.assertEqual(Q.allowed("1.1.1.1"), 0)
        retry = Q.allowed("1.1.1.1")
        self.assertGreater(retry, 0)
        self.assertLessEqual(retry, 11)

        Q.HITS["1.1.1.1"][-1] -= 20  # пауза прошла
        self.assertEqual(Q.allowed("1.1.1.1"), 0)

        Q.PER_IP_GAP, Q.PER_IP_HOUR = 0, 2
        Q.HITS.clear()
        self.assertEqual(Q.allowed("2.2.2.2"), 0)
        self.assertEqual(Q.allowed("2.2.2.2"), 0)
        self.assertGreater(Q.allowed("2.2.2.2"), 1000)  # часовой лимит исчерпан

    def test_prune_hits_forgets_idle_ips(self):
        now = time.time()
        Q.HITS["9.9.9.9"] = [now - 7200]
        Q.PER_IP_GAP, Q.PER_IP_HOUR = 0, 100
        self.assertEqual(Q.allowed("8.8.8.8"), 0)
        self.assertNotIn("9.9.9.9", Q.HITS)

    def test_schedule_refresh_is_idempotent(self):
        Q.schedule_refresh("ZLA000001")
        Q.schedule_refresh("ZLA000001")
        self.assertEqual(Q.REFRESH.qsize(), 1)
        self.assertIn("ZLA000001", Q.REFRESHING)
        drain(Q.REFRESH)
        Q.REFRESHING.clear()


class FakePortal:
    """Подменяет headless-браузер: отдаёт заранее заданный ranking."""

    def __init__(self):
        self.calls = []
        self.behavior = {}
        self.lock = threading.Lock()

    def query_data(self, n):
        with self.lock:
            self.calls.append(n)
            value = self.behavior.get(n, self.behavior.get("*", 42))
        if isinstance(value, Exception):
            raise value
        return {"status": "未放行", "ranking": value, "raw": {"ranking": value}}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class ZHttpTest(unittest.TestCase):
    """HTTP-обвязка целиком: сервер + воркер с фальшивым порталом."""

    @classmethod
    def setUpClass(cls):
        cls.fake = FakePortal()
        cls.orig_open = Q.open_portal
        cls.orig_log = Q.log
        cls.orig_gap = Q.MIN_GAP

        def open_fake():
            Q.STATE["browser"] = True
            return cls.fake

        Q.open_portal = open_fake
        Q.log = lambda *a, **k: None
        Q.MIN_GAP = 0.0
        Q.MAX_WAIT = 20

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Q.Handler)
        cls.server.daemon_threads = True
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        threading.Thread(target=Q.worker, daemon=True).start()
        for _ in range(200):
            if Q.STATE["browser"]:
                break
            time.sleep(0.02)
        else:
            raise AssertionError("воркер не поднял портал")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        Q.open_portal = cls.orig_open
        Q.log = cls.orig_log
        Q.MIN_GAP = cls.orig_gap

    def setUp(self):
        reset_state()
        Q.STATE["browser"] = True
        Q.PER_IP_GAP, Q.PER_IP_HOUR = 0, 10000
        Q.MAX_PENDING = 4
        self.fake.calls.clear()
        self.fake.behavior.clear()

    def get(self, path, headers=None):
        url = "http://127.0.0.1:%d%s" % (self.port, path)
        req = urllib.request.Request(url, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.status, json.loads(r.read() or b"{}"), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}"), dict(e.headers)

    def test_fresh_query_then_cache_hit(self):
        self.fake.behavior[123] = 7
        code, body, _ = self.get("/queue?num=ZLA000123")
        self.assertEqual(code, 200)
        self.assertEqual(body["ahead"], 7)
        self.assertFalse(body["cached"])
        calls = list(self.fake.calls)

        code, body, _ = self.get("/queue?num=ZLA000123")
        self.assertEqual(code, 200)
        self.assertTrue(body["cached"])
        self.assertGreaterEqual(body["age"], 0)
        self.assertEqual(body["ahead"], 7)
        self.assertEqual(self.fake.calls, calls)  # на портал второй раз не ходили

    def test_health(self):
        self.get("/queue?num=ZLA000124")
        code, body, _ = self.get("/health")
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["browser"])
        self.assertGreaterEqual(body["cached"], 1)
        for key in ("fresh", "refreshing", "refresh_queue", "ips", "uptime"):
            self.assertIn(key, body)

    def test_bad_number(self):
        code, body, _ = self.get("/queue?num=ZLA12")
        self.assertEqual(code, 400)
        self.assertEqual(body["error"], "bad_num")

    def test_rate_limit_returns_retry_after(self):
        Q.PER_IP_GAP = 10
        ip = {"X-Forwarded-For": "198.51.100.7"}
        code, body, _ = self.get("/queue?num=ZLA000456", ip)
        self.assertEqual(code, 200)
        code, body, headers = self.get("/queue?num=ZLA000457", ip)
        self.assertEqual(code, 429)
        self.assertEqual(body["error"], "rate_limited")
        self.assertGreater(body["retry_after"], 0)
        self.assertIn("Retry-After", headers)

    def test_captcha_sets_cooldown(self):
        self.fake.behavior[789] = CaptchaRequired("слайдер")
        try:
            code, body, _ = self.get("/queue?num=ZLA000789")
            self.assertEqual(code, 503)
            self.assertEqual(body["error"], "captcha")
            self.assertGreater(body["retry_after"], 0)
            self.assertGreater(Q.STATE["cooldown_until"], time.time())
        finally:
            Q.STATE["cooldown_until"] = 0

    def test_stale_cache_is_served_and_refresh_scheduled(self):
        num = "ZLA000321"
        Q.cache_put(num, Q.result_for(num, {"status": "未放行", "ranking": 5}))
        Q.CACHE[num]["ts"] = time.time() - Q.FRESH_TTL - 60

        scheduled = []
        orig = Q.schedule_refresh
        Q.schedule_refresh = scheduled.append
        try:
            code, body, _ = self.get("/queue?num=" + num)
        finally:
            Q.schedule_refresh = orig
        self.assertEqual(code, 200)
        self.assertTrue(body["cached"])
        self.assertTrue(body["stale"])
        self.assertEqual(scheduled, [num])

    def test_expired_cache_goes_to_portal(self):
        num = "ZLA000654"
        Q.cache_put(num, Q.result_for(num, {"status": "未放行", "ranking": 5}))
        Q.CACHE[num]["ts"] = time.time() - Q.MAX_AGE - 60
        self.fake.behavior[654] = 9

        code, body, _ = self.get("/queue?num=" + num)
        self.assertEqual(code, 200)
        self.assertFalse(body["cached"])
        self.assertEqual(body["ahead"], 9)
        self.assertIn(654, self.fake.calls)

    def test_portal_error_is_reported(self):
        self.fake.behavior[555] = RuntimeError("страница залипла")
        code, body, _ = self.get("/queue?num=ZLA000555")
        self.assertEqual(code, 502)
        self.assertEqual(body["error"], "portal")

    def test_busy_when_queue_is_full(self):
        Q.MAX_PENDING = 0
        try:
            code, body, _ = self.get("/queue?num=ZLA000888")
        finally:
            Q.MAX_PENDING = 4
        self.assertEqual(code, 429)
        self.assertEqual(body["error"], "busy")


if __name__ == "__main__":
    unittest.main()
