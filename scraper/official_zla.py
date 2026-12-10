#!/usr/bin/env python3
"""
Сборщик ZLA с официального портала horgoseport.com.

Страница «重车预约查询» (#/public/zcyy) умеет искать только по конкретному
номеру брони, списков нет. Поэтому храним последний подтверждённый прошедший
номер и каждый запуск проверяем небольшое окно номеров за ним, беря максимум
из 已放行. Окно нужно потому, что машины проходят не строго по порядку:
вызванные, но не погруженные номера могут стоять перед уже прошедшим.

Запускается из scrape-and-push.sh до сбора xorgos. Пишет два файла:
  --state  состояние (последний прошедший номер, журнал проверок);
  --out    снимок для scrape.py (last_passed + fetched_utc).

Особенности портала:
  * капча Tencent на каждый запрос, но обычно проходит без слайдера;
  * один и тот же метод нельзя вызывать чаще, чем раз в 5 секунд;
  * «нет такого номера» приходит как HTTP 400 «查询无数据».

Если капча потребовала слайдер, скрипт завершается с кодом 3 и ничего не
перезаписывает — scrape.py продолжит брать ZLA с xorgos.
"""
import argparse
import datetime as dt
import json
import os
import sys
import time

PAGE_URL = "https://www.horgoseport.com/#/public/zcyy"
API_MARK = "getHeavyResById"

DELAY = 6.0             # портал не принимает два запроса чаще, чем раз в 5 с
WINDOW = 8              # сколько номеров впереди проверять за цикл
MAX_CHECKS = 12        # жёсткий предел запросов за цикл (догон после простоя)
MAX_SPAN = 40           # насколько далеко вперёд уходить от старого значения
RESYNC_CHECKS = 25      # сколько номеров проверять вниз от подсказки при разрыве
BOOTSTRAP_BACK = 25     # на сколько шагов назад искать при первом запуске
QUEUE_HINT = os.environ.get("Q05_QUEUE_HINT", "/opt/q05-tracker/data/official-hint.json")

PASSED = "已放行"
# 已预约 — бронь подтверждена, но машина ещё не прошла: это ожидание, не ошибка.
QUEUE = {"未放行", "已叫号，未登车", "已预约"}
REJECTED = {"已退回"}
KNOWN = {PASSED, "无此预约编号"} | QUEUE | REJECTED


class CaptchaRequired(RuntimeError):
    """Портал показал слайдер — без человека запрос не пройдёт."""


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def code(n):
    return "ZLA%06d" % n


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_atomic(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


class Portal:
    def __init__(self, profile_dir, headless=True, delay=DELAY):
        self.profile_dir = profile_dir
        self.headless = headless
        self.delay = delay
        self._pw = None
        self.ctx = None
        self.page = None
        self.input = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self.ctx = self._pw.chromium.launch_persistent_context(
            self.profile_dir,
            channel="chromium",
            headless=self.headless,
            args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            viewport={"width": 1280, "height": 900},
        )
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.page.set_default_timeout(60000)
        self.page.goto(PAGE_URL, wait_until="domcontentloaded", timeout=90000)
        self.page.wait_for_selector("input", timeout=90000)
        # Виджет капчи появляется в DOM не сразу (иногда через 10–15 с). Пока его
        # нет, клик «查询» вообще не отправляет запрос. Ждём именно attached:
        # iframe специально висит за экраном на -9999,-9999 и не является visible.
        try:
            self.page.wait_for_selector("iframe[src*='tcaptcha']", state="attached", timeout=20000)
        except Exception:
            pass
        self.page.wait_for_timeout(1000)
        self.input = self.page.locator("input").first
        return self

    def __exit__(self, *exc):
        try:
            if self.ctx is not None:
                self.ctx.close()
        finally:
            if self._pw is not None:
                self._pw.stop()

    def _captcha_visible(self):
        try:
            rects = self.page.eval_on_selector_all(
                "iframe",
                "els => els.map(i => { const b = i.getBoundingClientRect();"
                " return [b.x, b.y, b.width, b.height]; })",
            )
        except Exception:
            return False
        return any(x >= 0 and y >= 0 and w > 0 and h > 0 for x, y, w, h in rects)

    def query_data(self, n, tries=3):
        """Возвращает {"status", "ranking", "raw"}.

        status: 已放行 / 未放行 / 已叫号，未登车 / 已退回 / 无数据.
        ranking: реальное число машин впереди (только у не-прошедших), иначе None.
        """
        c = code(n)
        last_error = None
        for attempt in range(1, tries + 1):
            self.input.fill("")
            self.input.fill(c)
            try:
                with self.page.expect_response(
                    lambda r: API_MARK in r.url and r.request.method == "GET",
                    timeout=45000,
                ) as ri:
                    self.page.get_by_role("button", name="查询").first.click()
                resp = ri.value
                body = resp.text()
            except Exception as e:  # таймаут — скорее всего капча не отдала токен
                last_error = e
                if self._captcha_visible():
                    raise CaptchaRequired("портал показывает слайдер капчи")
                log(f"{c}: нет ответа ({type(e).__name__}), попытка {attempt}/{tries}")
                time.sleep(self.delay)
                continue

            if resp.status == 200:
                try:
                    data = json.loads(body)
                except ValueError:
                    raise RuntimeError(f"{c}: ответ не JSON: {body[:200]}")
                st = (data.get("status") or "").strip()
                if not st:
                    raise RuntimeError(f"{c}: пустой статус в ответе")
                if st not in KNOWN:
                    # Портал уже добавлял 已预约 и может добавить ещё что-то.
                    # Неизвестный статус считаем ожиданием, а не сбоем.
                    log(f"{c}: новый статус {st!r}, считаем ожиданием")
                raw_rank = data.get("ranking") or data.get("rankingNum") or ""
                raw_rank = str(raw_rank).strip()
                ranking = int(raw_rank) if raw_rank.isdigit() else None
                return {"status": st, "ranking": ranking, "raw": data}

            text = body.strip().strip('"')
            if "5s内不能重复调用" in text:
                log(f"{c}: сработал лимит 5 с, пауза")
                time.sleep(self.delay + 1)
                continue
            if "查询无数据" in text:
                return {"status": "无数据", "ranking": None, "raw": None}
            if "验证未通过" in text:
                # Токен капчи иногда не успевает обновиться — пробуем ещё раз.
                # Если же портал реально показывает слайдер, нужен человек.
                if self._captcha_visible():
                    raise CaptchaRequired(f"{c}: портал показывает слайдер капчи")
                log(f"{c}: капча не принята ({text[:40]}), попытка {attempt}/{tries}")
                time.sleep(self.delay)
                continue
            raise RuntimeError(f"{c}: HTTP {resp.status}: {text[:200]}")

        raise RuntimeError(f"{c}: нет результата за {tries} попыток: {last_error}")

    def query(self, n, tries=3):
        """Статус строкой — для сборщика (ranking ему не нужен)."""
        return self.query_data(n, tries)["status"]


def bootstrap(portal, hint):
    """Первый запуск: подтверждаем подсказку от xorgos и идём назад, пока не найдём 已放行."""
    if not hint:
        raise RuntimeError("нет сохранённого состояния и нет подсказки из data.json")
    pos = hint
    for i in range(BOOTSTRAP_BACK):
        st = portal.query(pos)
        log(f"старт {code(pos)}: {st}")
        if st == PASSED:
            return pos
        pos -= 1
        if i + 1 < BOOTSTRAP_BACK:
            time.sleep(portal.delay)
    raise RuntimeError(f"не нашли прошедший номер за {BOOTSTRAP_BACK} шагов от {code(hint)}")


def board_hint(path):
    """Подсказка с табло. right (максимум диапазона) надёжнее current:
    current мог быть перезаписан официальным значением прошлого запуска."""
    t = (load_json(path, {}).get("types", {}).get("ZLA", {}) or {})
    for key in ("right", "current"):
        value = t.get(key)
        if isinstance(value, int) and value > 0:
            return value
    return None


def board_age(path):
    """Возраст табло в секундах (board_time пекинское, UTC+8)."""
    data = load_json(path, {})
    value = data.get("board_time")
    if not value:
        return None
    try:
        ts = dt.datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
        ts = ts.replace(tzinfo=dt.timezone(dt.timedelta(hours=8)))
        return (dt.datetime.now(dt.timezone.utc) - ts).total_seconds()
    except (ValueError, TypeError):
        return None


def sane_state(last, board, age, queue, fresh=7200, margin=50):
    """Не даёт старой брони утащить официальный номер за пределы свежего табло.

    Портал отвечает 已放行 и на старые номера из прошлых диапазонов (например,
    8040 при текущем табло 6774). Если табло свежее, last passed не может быть
    выше его right + margin, а такую подсказку queue API игнорируем.
    """
    if board and age is not None and age < fresh:
        if last and last > board + margin:
            log(f"состояние {last} выше свежего табло {board}, сбрасываю на {board - 1}")
            last = max(0, board - 1)
        if queue and queue > board + margin:
            log(f"подсказка queue API {queue} выше свежего табло {board}, игнорирую")
            queue = None
    hint = max([x for x in (board, queue) if x], default=None)
    return last, hint


def queue_hint(path):
    """Номер, который queue API уже увидел как 已放行.

    Это спасает, когда табло xorgos лежит и board_hint показывает старую
    границу: пользовательский запрос уже знает, что очередь ушла вперёд.
    """
    try:
        with open(path, encoding="utf-8") as f:
            value = int(json.load(f).get("last_passed") or 0)
        return value if value > 0 else None
    except (FileNotFoundError, ValueError, TypeError, OSError):
        return None


def advance(portal, start, hint, max_checks=MAX_CHECKS, max_span=MAX_SPAN, delay=DELAY,
            resync_checks=RESYNC_CHECKS):
    """Возвращает (последний прошедший номер, число запросов, результаты).

    Сначала смотрит WINDOW номеров вперёд. Если там нет ни одного 已放行,
    значит в нумерации разрыв (отменённые брони): спускаемся вниз от подсказки
    табло, пока не найдём реально прошедший номер. Без этого сборщик навсегда
    застревает на последнем найденном номере.
    """
    checks = 0
    results = {}
    last = start
    pos = start + 1
    limit = start + WINDOW

    def probe(num):
        nonlocal checks
        st = portal.query(num)
        checks += 1
        results[num] = st
        log(f"{code(num)}: {st}")
        return st

    while checks < max_checks and pos <= limit and pos <= start + max_span:
        st = probe(pos)
        if st == PASSED:
            last = pos
            # Держим окно впереди найденного прошедшего: так догоняем,
            # если сборщик пропустил несколько циклов.
            limit = max(limit, pos + WINDOW)
        pos += 1
        if checks < max_checks and pos <= limit and pos <= start + max_span:
            time.sleep(delay)

    if last == start and hint and hint > start + WINDOW:
        num = int(hint)
        budget = checks + resync_checks
        while checks < budget and num > start + WINDOW:
            if probe(num) == PASSED:
                last = num
                break
            num -= 1
            if checks < budget and num > start + WINDOW:
                time.sleep(delay)

    return last, checks, results


def main():
    ap = argparse.ArgumentParser(description="Сбор последнего прошедшего ZLA с horgoseport.com")
    ap.add_argument("--state", required=True, help="файл состояния (last_passed)")
    ap.add_argument("--out", required=True, help="снимок для scrape.py")
    ap.add_argument("--hint-file", default="", help="data.json с текущим ZLA (для первого запуска)")
    ap.add_argument("--queue-hint", default=QUEUE_HINT, help="подсказка от queue API (уже прошедший номер)")
    ap.add_argument("--profile", default=os.environ.get("OFFICIAL_PROFILE", "/opt/q05-official/profile"))
    ap.add_argument("--max-checks", type=int, default=MAX_CHECKS)
    ap.add_argument("--max-span", type=int, default=MAX_SPAN)
    ap.add_argument("--delay", type=float, default=DELAY)
    ap.add_argument("--headful", action="store_true", help="запустить браузер с окном (отладка)")
    a = ap.parse_args()

    state = load_json(a.state, {})
    last = state.get("last_passed")
    board = board_hint(a.hint_file) if a.hint_file else None
    age = board_age(a.hint_file) if a.hint_file else None
    qh = queue_hint(a.queue_hint) if a.queue_hint else None
    last, hint = sane_state(last, board, age, qh)
    if qh and hint == qh:
        log(f"подсказка queue API: {qh}")

    started = time.time()
    with Portal(a.profile, headless=not a.headful, delay=a.delay) as portal:
        if not last:
            last = bootstrap(portal, hint)
            time.sleep(a.delay)  # последний запрос bootstrap тоже считается лимитом

        last, checks, results = advance(portal, last, hint, a.max_checks, a.max_span, a.delay)

    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    snapshot = {"last_passed": last, "fetched_utc": now, "checks": checks}
    write_atomic(a.state, {
        "last_passed": last,
        "fetched_utc": now,
        "checks": checks,
        "last_run": {str(k): v for k, v in results.items()},
    })
    write_atomic(a.out, snapshot)
    log(f"ok last_passed={last} checks={checks} за {time.time() - started:.0f} с")


if __name__ == "__main__":
    try:
        main()
    except CaptchaRequired as e:
        log(f"капча: {e}")
        sys.exit(3)
    except Exception as e:
        log(f"ошибка: {e}")
        sys.exit(1)
