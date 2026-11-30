/* Чистая математика очереди: без DOM, сети и глобального состояния.
 *
 * Здесь живёт всё, что страница считает сама:
 *   * разбор номера брони (ZLA4900 и ZLA004900 — один и тот же номер);
 *   * сколько машин впереди: номер минус последний прошедший;
 *   * средняя скорость по полным суткам и ожидаемая дата выезда.
 *
 * Файл подключается обычным <script> и одновременно экспортируется для
 * Node, чтобы те же функции проверялись в tests/q05-math.test.js.
 */
(function (root, factory) {
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.Q05 = api;
}(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  var DAY_MS = 86400000;

  // Кириллица, похожая на латиницу, — частая опечатка при вводе номера.
  var LOOK = {
    "А": "A", "В": "B", "С": "C", "Е": "E", "Н": "H", "К": "K", "М": "M",
    "О": "O", "Р": "P", "Т": "T", "Х": "X", "У": "Y", "З": "Z"
  };

  function pad6(digits) {
    var s = String(digits);
    while (s.length < 6) s = "0" + s;
    return s;
  }

  // "zla 4900" → {prefix:"ZLA", n:4900, code:"ZLA004900"}.
  // Номер на портале всегда шестизначный, поэтому код нормализуется сразу:
  // иначе портал отвечает «нет такого номера» на ZLA4900.
  function parseNum(raw) {
    var s = String(raw == null ? "" : raw).toUpperCase()
      .replace(/\s|-/g, "")
      .replace(/[А-ЯЁ]/g, function (c) { return LOOK[c] || c; });
    var m = /^([A-Z]{3})(\d{1,9})$/.exec(s);
    if (!m) return null;
    return {
      prefix: m[1],
      n: parseInt(m[2], 10),
      code: m[1] + pad6(m[2])
    };
  }

  function plural(n, one, few, many) {
    var m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return one;
    if (m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20)) return few;
    return many;
  }

  // Сколько машин стоит между вами и табло. <= 0 — номер уже прошёл.
  function ahead(userN, lastPassed) {
    return userN - lastPassed;
  }

  // Скорость по последним полным суткам: средняя за три дня, диапазон — за две недели.
  function stats(type) {
    var full = ((type && type.daily) || []).map(function (d) { return d.count; });
    var last3 = full.slice(-3);
    var last14 = full.slice(-14).filter(function (x) { return x > 0; });
    var avg = last3.length
      ? last3.reduce(function (a, b) { return a + b; }, 0) / last3.length
      : 0;
    return {
      avg: avg,
      n: last3.length,
      fast: last14.length ? Math.max.apply(null, last14) : 0,
      slow: last14.length ? Math.min.apply(null, last14) : 0
    };
  }

  // Ожидаемый выезд при текущей средней скорости и диапазон по быстрым/медленным суткам.
  // null — если машин впереди нет или скорости ещё не набралось.
  function eta(vehiclesAhead, s, boardAt) {
    if (!(vehiclesAhead > 0) || !s || !(s.avg > 0) || !boardAt) return null;
    var days = Math.ceil(vehiclesAhead / s.avg);
    return {
      days: days,
      date: new Date(boardAt.getTime() + vehiclesAhead / s.avg * DAY_MS),
      fast: s.fast > s.avg ? new Date(boardAt.getTime() + vehiclesAhead / s.fast * DAY_MS) : null,
      slow: s.slow > 0 && s.slow < s.avg
        ? new Date(boardAt.getTime() + vehiclesAhead / s.slow * DAY_MS)
        : null
    };
  }

  // Насколько свежие данные таможни. Пустая строка — возраст не стоит показывать.
  function ageNote(age) {
    if (!age || age < 90) return "";
    var min = Math.round(age / 60);
    if (min < 60) return "данные таможни " + min + " " + plural(min, "минуту", "минуты", "минут") + " назад";
    var h = Math.round(min / 60);
    return "данные таможни " + h + " " + plural(h, "час", "часа", "часов") + " назад — таможня не отвечает";
  }

  // Время табло — пекинское (UTC+8) → момент UTC.
  function beijingToDate(s) {
    var m = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})$/.exec(s || "");
    if (!m) return null;
    return new Date(Date.UTC(+m[1], m[2] - 1, +m[3], m[4] - 8, +m[5], +m[6]));
  }

  return {
    DAY_MS: DAY_MS,
    parseNum: parseNum,
    plural: plural,
    ahead: ahead,
    stats: stats,
    eta: eta,
    ageNote: ageNote,
    beijingToDate: beijingToDate
  };
}));
