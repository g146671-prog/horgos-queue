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

function makeEl(id) {
  return {
    id,
    textContent: "",
    innerHTML: "",
    hidden: false,
    className: "",
    value: "",
    dataset: {},
    style: {},
    classList: { toggle() {}, add() {}, remove() {} },
    appendChild(child) { (this.children = this.children || []).push(child); return child; },
    addEventListener() {},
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
        num: "ZLA004900", status: "未放行", ahead: 16, ranking: 16,
        cached: false, age: 0, stale: false
      })
    }),
    "#zla4900"
  );
  await wait();
  assert.equal(page.byId("num").value, "ZLA004900");
  assert.ok(page.calls.some((u) => u.includes("/collect/queue?num=ZLA004900")));
  assert.equal(page.byId("r-ahead").textContent, "16");
  assert.match(page.byId("r-eta").textContent, /^≈/);
  assert.match(page.byId("r-cat").textContent, /ZLA004900/);
  assert.equal(page.byId("board").hidden, false);
});

test("page: без ответа таможни считает по последнему прошедшему номеру", async () => {
  const page = render(
    () => Promise.reject(new Error("customs is down")),
    "#ZLA004900"
  );
  await wait();
  const expected = String(4900 - DATA.types.ZLA.current);
  assert.equal(page.byId("r-ahead").textContent, expected);
  assert.match(page.byId("r-ahead-note").textContent, /оценка по номерам/);
});

test("page: старый ответ таможни подписывается возрастом", async () => {
  const page = render(
    () => Promise.resolve({
      ok: true,
      json: () => Promise.resolve({
        num: "ZLA004900", status: "未放行", ahead: 16, ranking: 16,
        cached: true, age: 720, stale: true
      })
    }),
    "#ZLA004900"
  );
  await wait();
  assert.equal(page.byId("r-ahead").textContent, "16");
  assert.match(page.byId("r-ahead-note").textContent, /12 минут назад/);
});
