const test = require("node:test");
const assert = require("node:assert/strict");
const Q = require("../web/q05-math.js");

const BOARD = Date.UTC(2026, 10, 30, 8, 0, 0); // 16:00 по Пекину
const DAY = 86400000;

test("parseNum: короткий номер нормализуется до шести цифр", () => {
  assert.deepEqual(Q.parseNum("ZLA4900"), { prefix: "ZLA", n: 4900, code: "ZLA004900" });
  assert.equal(Q.parseNum("zla 4900").code, "ZLA004900");
  assert.equal(Q.parseNum("zla-004900").code, "ZLA004900");
});

test("parseNum: кириллическая опечатка исправляется", () => {
  assert.equal(Q.parseNum("ZLА4900").code, "ZLA004900"); // А — кириллица
});

test("parseNum: мусор не проходит", () => {
  assert.equal(Q.parseNum(""), null);
  assert.equal(Q.parseNum("ABC"), null);
  assert.equal(Q.parseNum("ZLA"), null);
  assert.equal(Q.parseNum("ZLA12Z"), null);
});

test("ahead: машины между вами и табло", () => {
  assert.equal(Q.ahead(5000, 4879), 121);
  assert.equal(Q.ahead(4879, 4879), 0);
  assert.equal(Q.ahead(4800, 4879), -79); // номер уже прошёл
});

test("stats: средняя за три полных дня и диапазон за две недели", () => {
  const daily = [];
  for (let i = 0; i < 20; i++) daily.push({ date: "2026-11-" + String(i + 1).padStart(2, "0"), count: 10 + i });
  const s = Q.stats({ daily });
  assert.equal(s.n, 3);
  assert.equal(s.avg, 28); // (27 + 28 + 29) / 3
  assert.equal(s.fast, 29);
  assert.equal(s.slow, 16); // последние 14 дней: 16..29
});

test("stats: пустая история не делит на ноль", () => {
  const s = Q.stats({});
  assert.deepEqual(s, { avg: 0, n: 0, fast: 0, slow: 0 });
});

test("eta: дата выезда и диапазон", () => {
  const s = { avg: 100, n: 3, fast: 150, slow: 50 };
  const e = Q.eta(250, s, new Date(BOARD));
  assert.equal(e.days, 3); // ceil(2.5)
  assert.equal(e.date.getTime(), BOARD + 2.5 * DAY);
  assert.equal(e.fast.getTime(), BOARD + (250 / 150) * DAY);
  assert.equal(e.slow.getTime(), BOARD + (250 / 50) * DAY);
});

test("eta: нет машин или скорости — нет прогноза", () => {
  const s = { avg: 100, fast: 150, slow: 50 };
  assert.equal(Q.eta(0, s, new Date(BOARD)), null);
  assert.equal(Q.eta(10, { avg: 0 }, new Date(BOARD)), null);
  assert.equal(Q.eta(10, s, null), null);
});

test("plural: русские формы", () => {
  assert.equal(Q.plural(1, "день", "дня", "дней"), "день");
  assert.equal(Q.plural(2, "день", "дня", "дней"), "дня");
  assert.equal(Q.plural(5, "день", "дня", "дней"), "дней");
  assert.equal(Q.plural(11, "день", "дня", "дней"), "дней");
  assert.equal(Q.plural(21, "день", "дня", "дней"), "день");
  assert.equal(Q.plural(22, "день", "дня", "дней"), "дня");
});

test("ageNote: свежие данные не подписываем, старые — честно", () => {
  assert.equal(Q.ageNote(0), "");
  assert.equal(Q.ageNote(30), "");
  assert.equal(Q.ageNote(120), "данные таможни 2 минуты назад");
  assert.equal(Q.ageNote(600), "данные таможни 10 минут назад");
  assert.equal(Q.ageNote(7200), "данные таможни 2 часа назад — таможня не отвечает");
});

test("beijingToDate: пекинское время переводится в UTC", () => {
  assert.equal(Q.beijingToDate("2026-11-30 16:31:05").toISOString(), "2026-11-30T08:31:05.000Z");
  assert.equal(Q.beijingToDate(""), null);
  assert.equal(Q.beijingToDate("30.11.2026"), null);
});
