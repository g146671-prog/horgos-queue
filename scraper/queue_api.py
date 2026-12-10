#!/usr/bin/env python3
"""Онлайн-запрос реального места в очереди ZLA на официальном портале.

Страница на GitHub Pages не может сама дёргать API таможни: нужна капча
Tencent и нет гарантии CORS. Поэтому здесь живёт один headless-браузер,
который по запросу вводит номер и возвращает `ranking` — реальное число
машин впереди.

    GET /queue?num=ZLA005292
    → {"num":"ZLA005292","status":"未放行","ahead":774,"ranking":774,
       "cached":true,"age":143,"stale":false}

    GET /health
    → {"ok":true,"browser":true,"pending":0,"cached":90,...}

Особенности:
  * один воркер и один браузер: портал не любит чаще раза в 5 секунд,
    а Playwright sync API нельзя дёргать из разных потоков;
  * кэш только в памяти (номер не пишется на диск);
  * последние данные отдаются сразу, даже если им больше 10 минут:
    до FRESH_TTL — молча, до MAX_AGE (15 минут) — с пометкой stale и
    фоновым обновлением. На таможню идём, когда данных нет или они
    старше MAX_AGE, поэтому оценка по номерам появляется лишь тогда,
    когда таможня реально молчит;
  * в лог попадает маска ZLA***292, без полного номера;
  * отдельный профиль браузера, чтобы не мешать сборщику ZLA.
"""
import json
import os
import queue
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from official_zla import CaptchaRequired, Portal, log  # noqa: E402

HOST = os.environ.get("Q05_QUEUE_HOST", "127.0.0.1")
PORT = int(os.environ.get("Q05_QUEUE_PORT", "8092"))
PROFILE = os.environ.get("Q05_QUEUE_PROFILE", "/opt/q05-official/profile-api")
HINT_FILE = os.environ.get("Q05_QUEUE_HINT_FILE", "/opt/q05-tracker/data/official-hint.json")

FRESH_TTL = int(os.environ.get("Q05_QUEUE_FRESH_TTL", "600"))    # 10 минут
MAX_AGE = int(os.environ.get("Q05_QUEUE_MAX_AGE", "900"))        # 15 минут
MAX_OPEN_FAILS = int(os.environ.get("Q05_QUEUE_MAX_OPEN_FAILS", "5"))  # затем рестарт сервиса
CACHE_MAX = 500
MAX_WAIT = 45            # сколько HTTP-запрос ждёт результат
MAX_PENDING = 4          # больше в очередь не берём
MIN_GAP = 6.0            # портал: не чаще раза в 5 с
PER_IP_GAP = 10          # один посетитель — не чаще раза в 10 с
PER_IP_HOUR = 30

NUM_RE = re.compile(r"^ZLA\d{6}$")

CACHE = {}               # num -> {"res": {...}, "ts": время получения}
CACHE_LOCK = threading.Lock()
JOBS = queue.Queue()     # живые запросы посетителей
REFRESH = queue.Queue()  # фоновое обновление устаревших записей
REFRESHING = set()       # какие номера уже обновляются
REFRESH_LOCK = threading.Lock()
HITS = {}
HITS_LOCK = threading.Lock()
HITS_PRUNED = 0.0
OPEN_FAILS = 0
OPEN_FAILS_LOCK = threading.Lock()
STATE = {
    "browser": False,
    "last_ok": None,
    "cooldown_until": 0,
    "started": time.time(),
}


def mask(num):
    return num[:3] + "***" + num[-3:]


def result_for(num, data):
    st = data["status"]
    ranking = data.get("ranking")
    if st == "已放行":
        ahead = 0
    elif ranking is not None:
        ahead = ranking
    else:
        ahead = None
    return {
        "num": num,
        "status": st,
        "ahead": ahead,
        "ranking": ranking,
        "cached": False,
        "age": 0,
        "stale": False,
    }


def cache_get(num):
    with CACHE_LOCK:
        entry = CACHE.get(num)
        return None if entry is None else dict(entry)


def cache_put(num, res):
    with CACHE_LOCK:
        if len(CACHE) >= CACHE_MAX and num not in CACHE:
            oldest = min(CACHE, key=lambda k: CACHE[k]["ts"])
            CACHE.pop(oldest, None)
        CACHE[num] = {"res": res, "ts": time.time()}


def write_hint(num):
    """Запоминает номер, который портал уже пропустил.

    Официальному сборщику не хватает подсказки, когда табло xorgos лежит:
    он видит только свою старую границу. Queue API видит 已放行 по номерам
    пользователей и оставляет максимальный номер в файле-подсказке.
    """
    try:
        prev = 0
        try:
            with open(HINT_FILE, encoding="utf-8") as f:
                prev = int(json.load(f).get("last_passed") or 0)
        except (FileNotFoundError, ValueError, OSError):
            pass
        if num <= prev:
            return
        parent = os.path.dirname(HINT_FILE)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = HINT_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({
                "last_passed": num,
                "fetched_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }, f)
        os.replace(tmp, HINT_FILE)
    except OSError as e:
        log(f"hint: не смог записать {HINT_FILE}: {e}")


def cached_payload(entry, now):
    """Готовая запись кэша в том же формате, что и свежий ответ."""
    age = max(0, int(now - entry["ts"]))
    res = dict(entry["res"])
    res["cached"] = True
    res["age"] = age
    res["stale"] = age > FRESH_TTL
    return res


def schedule_refresh(num):
    """Ставит номер в фоновое обновление; повторно один и тот же не берём."""
    with REFRESH_LOCK:
        if num in REFRESHING:
            return
        REFRESHING.add(num)
    REFRESH.put(num)


def close_portal(portal):
    try:
        if portal is not None:
            portal.__exit__(None, None, None)
    except Exception:
        pass
    return None


def open_portal():
    portal = Portal(PROFILE, headless=True).__enter__()
    STATE["browser"] = True
    return portal


def try_open():
    """Поднимает браузер. После MAX_OPEN_FAILS неудач подряд завершает
    процесс: Playwright в долгоживущем процессе иногда залипает
    («Sync API inside the asyncio loop»), и сам он уже не восстановится.
    systemd с Restart=always поднимет сервис заново."""
    global OPEN_FAILS
    try:
        portal = open_portal()
    except Exception as e:
        with OPEN_FAILS_LOCK:
            OPEN_FAILS += 1
            fails = OPEN_FAILS
        log(f"queue: браузер не поднялся ({fails}/{MAX_OPEN_FAILS}): {str(e)[:160]}")
        if fails >= MAX_OPEN_FAILS:
            log("queue: сдаёмся, выходим для перезапуска через systemd")
            os._exit(1)
        return None
    with OPEN_FAILS_LOCK:
        OPEN_FAILS = 0
    log("queue: браузер прогрет")
    return portal


def worker():
    portal = None
    last_query = 0.0
    retry_at = 0.0
    # Прогрев сразу при старте: иначе первый посетитель ждёт запуск Chromium.
    portal = try_open()
    if portal is None:
        retry_at = time.time() + 60

    while True:
        box = None
        is_refresh = False
        # Живые запросы всегда впереди фонового обновления.
        try:
            num, box = JOBS.get(timeout=1)
        except queue.Empty:
            try:
                num = REFRESH.get_nowait()
                is_refresh = True
            except queue.Empty:
                # Простой: заранее поднимаем браузер, чтобы первый посетитель
                # не ждал 20–30 секунд. Если не вышло — пробуем раз в минуту.
                now = time.time()
                if (portal is None and now >= retry_at
                        and STATE["cooldown_until"] <= now):
                    portal = try_open()
                    retry_at = 0.0 if portal is not None else time.time() + 60
                continue

        now = time.time()
        entry = cache_get(num)

        if is_refresh:
            # Пока номер ждал в фоне, его могли обновить. И не задерживаем
            # живых посетителей: если появилась очередь — вернёмся позже.
            if entry is not None and now - entry["ts"] <= FRESH_TTL:
                with REFRESH_LOCK:
                    REFRESHING.discard(num)
                continue
            if STATE["cooldown_until"] > now:
                # Капча ещё не отпустила: запрос всё равно не пройдёт, а пауза
                # только продлится. Вернёмся к номеру по следующему обращению.
                with REFRESH_LOCK:
                    REFRESHING.discard(num)
                continue
            if not JOBS.empty():
                REFRESH.put(num)
                time.sleep(1)
                continue
        else:
            # Пока запрос стоял в очереди, другой воркер его уже посчитал.
            if entry is not None and now - entry["ts"] <= MAX_AGE:
                box["result"] = cached_payload(entry, now)
                box["event"].set()
                continue
            if STATE["cooldown_until"] > now:
                box["result"] = {
                    "error": "captcha",
                    "retry_after": int(STATE["cooldown_until"] - now),
                }
                box["event"].set()
                continue

        try:
            if portal is None and now >= retry_at:
                portal = try_open()
                retry_at = 0.0 if portal is not None else time.time() + 60
            if portal is None:
                result = {"error": "portal", "detail": "браузер ещё не готов"}
            else:
                wait = MIN_GAP - (time.time() - last_query)
                if wait > 0:
                    time.sleep(wait)

                try:
                    res = result_for(num, portal.query_data(int(num[3:])))
                except CaptchaRequired:
                    raise
                except Exception:
                    # Браузер мог умереть или страница «залипла» — один раз
                    # перезапускаем и повторяем запрос.
                    portal = close_portal(portal)
                    STATE["browser"] = False
                    time.sleep(2)
                    portal = try_open()
                    if portal is None:
                        raise RuntimeError("браузер не поднялся после сбоя")
                    time.sleep(MIN_GAP)
                    res = result_for(num, portal.query_data(int(num[3:])))
                last_query = time.time()

                cache_put(num, res)
                if res.get("status") == "已放行":
                    write_hint(int(num[3:]))
                STATE["last_ok"] = time.time()
                log("queue%s %s: %s ahead=%s" % (
                    " refresh" if is_refresh else "",
                    mask(num), res["status"], res["ahead"],
                ))
                result = res
            if box is not None:
                box["result"] = result
        except CaptchaRequired as e:
            log(f"queue: капча-слайдер: {str(e)[:160]}")
            STATE["cooldown_until"] = time.time() + 300
            portal = close_portal(portal)
            STATE["browser"] = False
            if box is not None:
                box["result"] = {"error": "captcha", "retry_after": 300}
        except Exception as e:
            log(f"queue {mask(num)}: ошибка {str(e)[:200]}")
            portal = close_portal(portal)
            STATE["browser"] = False
            if box is not None:
                box["result"] = {"error": "portal", "detail": str(e)[:200]}
        finally:
            if box is not None:
                box["event"].set()
            if is_refresh:
                with REFRESH_LOCK:
                    REFRESHING.discard(num)


def prune_hits(now):
    """Выкидывает из памяти адреса, не приходившие час: иначе словарь растёт
    на каждый новый IP и никогда не уменьшается."""
    global HITS_PRUNED
    if now - HITS_PRUNED < 600:
        return
    HITS_PRUNED = now
    for ip in [k for k, v in HITS.items() if not v or now - v[-1] > 3600]:
        del HITS[ip]


def allowed(ip):
    """0 — можно идти на портал; иначе — через сколько секунд повторить."""
    now = time.time()
    with HITS_LOCK:
        prune_hits(now)
        arr = [t for t in HITS.get(ip, []) if now - t < 3600]
        if arr and now - arr[-1] < PER_IP_GAP:
            HITS[ip] = arr
            return int(PER_IP_GAP - (now - arr[-1])) + 1
        if len(arr) >= PER_IP_HOUR:
            HITS[ip] = arr
            return int(3600 - (now - arr[0])) + 1
        arr.append(now)
        HITS[ip] = arr
        return 0


class Handler(BaseHTTPRequestHandler):
    server_version = "q05-queue/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # Не пишем в лог query-строку: там номер брони.
        pass

    def cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "600")

    def reply(self, code, obj=None, headers=None):
        body = b"" if obj is None else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.cors()
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.cors()
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path.rstrip("/") or "/"

        if path == "/health":
            now = time.time()
            with CACHE_LOCK:
                cached = len(CACHE)
                fresh = sum(1 for e in CACHE.values() if now - e["ts"] <= FRESH_TTL)
            with REFRESH_LOCK:
                refreshing = len(REFRESHING)
            return self.reply(200, {
                "ok": True,
                "browser": STATE["browser"],
                "pending": JOBS.qsize(),
                "cached": cached,
                "fresh": fresh,
                "refreshing": refreshing,
                "refresh_queue": REFRESH.qsize(),
                "ips": len(HITS),
                "fresh_ttl": FRESH_TTL,
                "max_age": MAX_AGE,
                "last_ok": STATE["last_ok"],
                "cooldown_until": STATE["cooldown_until"],
                "uptime": int(time.time() - STATE["started"]),
            })

        if path != "/queue":
            return self.reply(404, {"error": "not_found"})

        num = (parse_qs(u.query).get("num") or [""])[0].upper().strip()
        if not NUM_RE.match(num):
            return self.reply(400, {"error": "bad_num"})

        # Сначала кэш: отдать последние данные с таможни можно без лимита,
        # на портал это не ходит. Лимит — только на реальные запросы.
        now = time.time()
        entry = cache_get(num)
        if entry is not None and now - entry["ts"] <= MAX_AGE:
            payload = cached_payload(entry, now)
            if payload["stale"]:
                schedule_refresh(num)
            return self.reply(200, payload)

        ip = (self.headers.get("X-Forwarded-For") or
              self.client_address[0]).split(",")[0].strip()
        retry_after = allowed(ip)
        if retry_after:
            return self.reply(429, {"error": "rate_limited", "retry_after": retry_after},
                              {"Retry-After": str(retry_after)})
        if JOBS.qsize() >= MAX_PENDING:
            return self.reply(429, {"error": "busy"}, {"Retry-After": "10"})

        box = {"event": threading.Event(), "result": None}
        JOBS.put((num, box))
        if not box["event"].wait(MAX_WAIT):
            return self.reply(504, {"error": "timeout"})

        res = box["result"] or {"error": "portal"}
        if res.get("error") == "captcha":
            return self.reply(503, res)
        if res.get("error"):
            return self.reply(502, res)
        return self.reply(200, res)


def main():
    threading.Thread(target=worker, name="portal", daemon=True).start()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    srv.daemon_threads = True
    log(f"queue api: слушаю http://{HOST}:{PORT}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
