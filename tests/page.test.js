// Прогоняет настоящий inline-скрипт страницы в минимальном DOM.
// Ловит опечатки в id, вызовах Q05.* и проверяет два пути расчёта:
// точный ответ таможни и запасной — по последнему прошедшему номеру.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const Q05 = require("../web/q05-math.js");

const ROOT = path.join(__dirname, "..");
const HTML = fs.readFileSync(path.join(ROOT, "web", "index.html"), "utf8");
const DATA = JSON.parse(fs.readFileSync(path.join(ROOT, "web", "data", "data.json"), "utf8"));
const CODE = HTML.match(/<script>\s*(\(function \(\)[\s\S]*?)<\/script>/)[1];

// Номер «впереди табло»: данные обновляются каждые 15 минут, поэтому
// конкретное число брать нельзя — считаем от текущего last passed.
const AHEAD = DATA.types.ZLA.current + 100;
const AHEAD_CODE = "ZLA" + String(AHEAD).padStart(6, "0");
const AHEAD_SHORT = String(AHEAD);

function makeEl(id) {
  return {
    id,
    textContent: "",
    innerHTML: "",
    hidden: false,
    className: "",
    value: "",
    dataset: id === "ad-link" ? { ad: "tiavto" } : id === "ad-link-galaktika" ? { ad: "galaktika" } : {},
    style: {},
    classList: { toggle() {}, add() {}, remove() {} },
    appendChild(child) { (this.children = this.children || []).push(child); return child; },
    listeners: {},
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    getBoundingClientRect() { return { x: 0, y: 0, width: 0, height: 0 }; }
  };
}

function memoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k)
  };
}

// queue(url) решает, что вернуть на запрос точного места; возвращает Promise.
function render(queue, hash) {
  const els = new Map();
  const byId = (id) => {
    if (!els.has(id)) els.set(id, makeEl(id));
    return els.get(id);
  };
  const tbody = makeEl("board-body");
  const calls = [];
  const document = {
    visibilityState: "visible",
    getElementById: byId,
    querySelector: (sel) => (sel === "#board tbody" ? tbody : null),
    querySelectorAll: () => [],
    createElement: (tag) => makeEl(tag)
  };

  function fetchStub(url) {
    url = String(url);
    calls.push(url);
    if (url.includes("data/data.json")) {
      return Promise.resolve({ ok: true, json: () => Promise.resolve(DATA) });
    }
    if (url.includes("/collect/queue")) return queue(url);
    return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
  }

  const ctx = {
    document,
    location: { hash, href: "https://example.test/" + hash },
    history: { replaceState() {} },
    localStorage: memoryStorage(),
    sessionStorage: memoryStorage(),
    fetch: fetchStub,
    // Таймеры ускоряем: страница ждёт таможню 7 секунд, тест — миллисекунды.
    setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms, 5)),
    clearTimeout,
    setInterval: () => 0,
    navigator: {},
    Intl, Date, Math, JSON, AbortController,
    console
  };
  ctx.window = ctx;
  ctx.globalThis = ctx;
  ctx.Q05 = Q05;

  vm.createContext(ctx);
  vm.runInContext(CODE, ctx, { filename: "web/index.html" });
  return { byId, calls, ctx };
}

const wait = (ms = 120) => new Promise((resolve) => setTimeout(resolve, ms));

test("page: короткий номер в адресе нормализуется и уходит на портал", async () => {
  const page = render(
    () => Promise.resolve({
      ok: true,
      json: () => Promise.resolve({
        num: AHEAD_CODE, status: "未放行", ahead: 16, ranking: 16,
        cached: false, age: 0, stale: false
      })
    }),
    "#zla" + AHEAD_SHORT
  );
  await wait();
  assert.equal(page.byId("num").value, AHEAD_CODE);
  assert.ok(page.calls.some((u) => u.includes("/collect/queue?num=" + AHEAD_CODE)));
  assert.equal(page.byId("r-ahead").textContent, "16");
  assert.match(page.byId("r-eta").textContent, /^≈/);
  assert.match(page.byId("r-cat").textContent, new RegExp(AHEAD_CODE));
  assert.equal(page.byId("board").hidden, false);
});

test("page: без ответа таможни считает по последнему прошедшему номеру", async () => {
  const page = render(
    () => Promise.reject(new Error("customs is down")),
    "#" + AHEAD_CODE
  );
  await wait();
  const expected = String(AHEAD - DATA.types.ZLA.current);
  assert.equal(page.byId("r-ahead").textContent, expected);
  assert.match(page.byId("r-ahead-note").textContent, /оценка по номерам/);
});

test("page: 已预约 без места показывает бронь и оценку", async () => {
  const page = render(
    () => Promise.resolve({
      ok: true,
      json: () => Promise.resolve({
        num: AHEAD_CODE, status: "已预约", ahead: null, ranking: null,
        cached: false, age: 0, stale: false
      })
    }),
    "#" + AHEAD_CODE
  );
  await wait();
  assert.match(page.byId("r-ahead-note").textContent, /бронь подтверждена/);
});

test("page: 429 показывает причину, а не «таможня не ответила»", async () => {
  const page = render(
    () => Promise.resolve({
      ok: false,
      status: 429,
      json: () => Promise.resolve({ error: "rate_limited", retry_after: 7 })
    }),
    "#" + AHEAD_CODE
  );
  await wait();
  assert.match(page.byId("r-ahead-note").textContent, /слишком часто/);
});

test("page: 未放行 без места — не «таможня не отвечает»", async () => {
  const page = render(
    () => Promise.resolve({
      ok: true,
      json: () => Promise.resolve({
        num: AHEAD_CODE, status: "未放行", ahead: null, ranking: null,
        cached: false, age: 0, stale: false
      })
    }),
    "#" + AHEAD_CODE
  );
  await wait();
  assert.match(page.byId("r-ahead-note").textContent, /место в очереди ещё не назначено/);
});

test("page: устаревший ответ перезапрашивается и обновляется", async () => {
  let calls = 0;
  const page = render(() => {
    calls += 1;
    const body = calls === 1
      ? { num: AHEAD_CODE, status: "已预约", ahead: 74, ranking: 74, cached: true, age: 2400, stale: true }
      : { num: AHEAD_CODE, status: "已预约", ahead: 70, ranking: 70, cached: false, age: 0, stale: false };
    return Promise.resolve({ ok: true, json: () => Promise.resolve(body) });
  }, "#" + AHEAD_CODE);
  await wait(300);
  assert.equal(page.byId("r-ahead").textContent, "70");
});

test("page: клик по рекламному баннеру шлёт событие /ad с его id и флагами уникальности", async () => {
  const page = render(() => Promise.reject(new Error("no queue")), "");
  await wait();
  const link = page.byId("ad-link");
  assert.equal(link.dataset.ad, "tiavto");
  assert.ok(link.listeners.click && link.listeners.click.length > 0);
  link.listeners.click.forEach((fn) => fn({}));
  const first = page.calls.filter((u) => u.includes("/collect/ad"));
  assert.equal(first.length, 1);
  assert.match(first[0], /b=tiavto/);
  assert.match(first[0], /&n=1/);
  assert.match(first[0], /&d=1/);
  // повторный клик в тот же день — уже не первый раз
  link.listeners.click.forEach((fn) => fn({}));
  const again = page.calls.filter((u) => u.includes("/collect/ad"));
  assert.equal(again.length, 2);
  assert.doesNotMatch(again[1], /&n=1/);
  assert.doesNotMatch(again[1], /&d=1/);
});

test("page: клик по баннеру Галактики шлёт /ad с b=galaktika", async () => {
  const page = render(() => Promise.reject(new Error("no queue")), "");
  await wait();
  const link = page.byId("ad-link-galaktika");
  assert.equal(link.dataset.ad, "galaktika");
  assert.ok(link.listeners.click && link.listeners.click.length > 0);
  link.listeners.click.forEach((fn) => fn({}));
  const calls = page.calls.filter((u) => u.includes("/collect/ad"));
  assert.equal(calls.length, 1);
  assert.match(calls[0], /b=galaktika/);
  assert.match(calls[0], /&n=1/);
  assert.match(calls[0], /&d=1/);
});

test("page: у TIAVTO и Галактики отдельные флаги уникальности", async () => {
  const page = render(() => Promise.reject(new Error("no queue")), "");
  await wait();
  page.byId("ad-link").listeners.click.forEach((fn) => fn({}));
  page.byId("ad-link-galaktika").listeners.click.forEach((fn) => fn({}));
  const t = page.calls.filter((u) => u.includes("/collect/ad") && u.includes("b=tiavto"));
  const g = page.calls.filter((u) => u.includes("/collect/ad") && u.includes("b=galaktika"));
  assert.equal(t.length, 1);
  assert.equal(g.length, 1);
  assert.match(g[0], /&n=1/);
  assert.match(g[0], /&d=1/);
});

test("page: старый ответ таможни подписывается возрастом", async () => {
  const page = render(
    () => Promise.resolve({
      ok: true,
      json: () => Promise.resolve({
        num: AHEAD_CODE, status: "未放行", ahead: 16, ranking: 16,
        cached: true, age: 720, stale: true
      })
    }),
    "#" + AHEAD_CODE
  );
  await wait();
  assert.equal(page.byId("r-ahead").textContent, "16");
  assert.match(page.byId("r-ahead-note").textContent, /12 минут назад/);
});
