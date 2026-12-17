# Трекер очереди Хоргоса: где что живёт

Публичный сайт: **https://g146671-prog.github.io/horgos-queue/**

```
GitHub (main)
  web/                 страница и данные, отсюда собирается GitHub Pages
  .github/workflows/   деплой web/ на Pages при каждом изменении web/**
  scraper/             сборщик табло xorgos.com (Python, только stdlib)
  collector/           приёмник статистики, страница /stats/ и systemd-юниты (Beelink)
  scrape-and-push.sh   запуск сборщика + коммит data.json на Beelink
```

## Как это работает

1. На домашнем сервере **Beelink** (`ssh beelink`, каталог `/opt/q05-tracker`)
   cron каждые 15 минут запускает `scrape-and-push.sh`.
2. Скрипт читает табло, обновляет `data/history.json`, кладёт свежий
   `web/data/data.json` и коммитит его в `main`.
3. GitHub Actions по изменению `web/**` публикует каталог `web/` на GitHub Pages.
4. Страница сама раз в 5 минут перечитывает `data/data.json`; номер брони
   считается только в браузере и на сервер не уходит.
5. Анонимные события (`/open`, `/hit`, `/share`) страница отправляет на приёмник
   статистики на Beelink; подробности — в разделе «Статистика посещений».

Проверить, что цепочка жива:

```bash
ssh beelink "tail -5 /opt/q05-tracker/logs/cron.log"
curl -s https://g146671-prog.github.io/horgos-queue/data/data.json | head -c 200
```

В логе должны быть строки `ok board=... ZLA=...`, `push ok`, а в `data.json` —
свежий `board_time` (пекинское время, UTC+8).

## Beelink: первичная настройка

```bash
ssh beelink
sudo mkdir -p /opt/q05-tracker && sudo chown anton:anton /opt/q05-tracker
git clone https://github.com/g146671-prog/horgos-queue.git /opt/q05-tracker
cd /opt/q05-tracker
mkdir -p data logs
python3 scraper/scrape.py --once      # проверить, что табло читается
crontab -e
```

Строка cron:

```
*/15 * * * * bash /opt/q05-tracker/scrape-and-push.sh >> /opt/q05-tracker/logs/cron.log 2>&1
```

Git в клоне должен быть настроен на коммиты (`user.name`, `user.email`) и иметь
право пушить в `main`. `data/history.json` — рабочая история, в git не входит;
не удалять: из неё считаются средние скорости.

## GitHub Pages

- Источник: **GitHub Actions** (Settings → Pages → Build and deployment).
- Workflow `.github/workflows/pages.yml` публикует только `web/`.
- Деплой иногда падал с `Found 0 artifact(s)`: артефакт не успевал появиться в
  API. Перед `deploy-pages` теперь стоит шаг ожидания; если деплой всё же упал,
  достаточно перезапустить упавший job (Actions → Re-run failed jobs).
- Свежесть данных проверяется по `fetched_utc` в `data/data.json`. Pages кэширует
  файл на 10 минут, поэтому сразу после пуша он может быть ещё старым.

## Статистика посещений

Считаются те же метрики, что были на старом сайте: открытия, нажатия «Посчитать»,
уникальные за день, новые устройства, переходы по ссылке, копирования ссылки,
категории и часы по Москве. Плюс переходы по рекламному баннеру: страница шлёт
событие `/collect/ad?b=tiavto` с флагами `n` (первый раз на устройстве) и `d`
(первый раз за день), в `events.log` это строка `/ad`, а `gen-stats.sh` кладёт в
`stats.json` поля `ad` (клики), `adu` (уникальные за день), `adn` (уникальные
впервые вообще) и `ads` (по баннерам). Учитываются только посещения github.io;
старый сайт в эти цифры не попадает.

GitHub Pages статический, поэтому события принимает маленький сервис на Beelink:

```
web/index.html  --fetch no-cors-->  https://horgos-queue.pogovorim-chat.ru/collect/...
                                              |
                                     Caddy на VPS (TLS)
                                              |
                                     SSH-туннель 127.0.0.1:8091
                                              |
                               /opt/q05-stats/collector.py (Beelink)
                                              |
                               logs/events.log -> gen-stats.sh -> data/stats.json
```

- Приёмник: `/opt/q05-stats/collector.py`, systemd `q05-stats.service`, слушает
  только `127.0.0.1:8091`.
- Туннель: `q05-stats-tunnel.service` на Beelink, отдельно от управляющего
  `pogovorim-nl.service` — его не трогаем.
- Caddy на VPS: `/collect/*` и `/stats/*` идут на `127.0.0.1:8091`, остальное —
  на старую страницу. Блок в `/opt/familychat-entry/Caddyfile`.
- Страница статистики: `https://horgos-queue.pogovorim-chat.ru/stats/`, ключ —
  тот же, что был на старом сайте (`/opt/q05-stats/stats-key.conf`).
- `gen-stats.sh` пересобирает `data/stats.json` каждые 5 минут.

Установка на Beelink:

```bash
sudo mkdir -p /opt/q05-stats/logs /opt/q05-stats/data /opt/q05-stats/stats
sudo chown -R anton:anton /opt/q05-stats
cp /opt/q05-tracker/collector/collector.py /opt/q05-stats/
cp /opt/q05-tracker/collector/stats/index.html /opt/q05-stats/stats/
# ключ берём со старого VPS:
scp nl-vps:/opt/q05-tracker/stats-key.conf /opt/q05-stats/stats-key.conf
chmod 600 /opt/q05-stats/stats-key.conf
sudo cp /opt/q05-tracker/collector/q05-stats.service \
        /opt/q05-tracker/collector/q05-stats-tunnel.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now q05-stats q05-stats-tunnel
crontab -e
```

Приёмник отдаёт страницу `/stats/` из `/opt/q05-stats/stats/index.html`
(её копию из `collector/stats/`). На GitHub Pages по адресу
`https://g146671-prog.github.io/horgos-queue/stats/` лежит только
перенаправление на рабочую страницу.

Обновление приёмника статистики. `scrape-and-push.sh` (крон на Beelink) после
`git pull` сравнивает хеш `collector/collector.py` и `collector/stats/index.html`
с stamped-файлом `logs/.q05-stats.sha`; если код изменился, копирует оба файла в
`/opt/q05-stats/` и перезапускает `q05-stats.service` — отдельно ходить на сервер
не нужно. Если перезапуск не удался, в `logs/cron.log` будет строка
`stats collector update failed`.

Строка cron для пересборки статистики:

```
*/5 * * * * Q05_STATS_DIR=/opt/q05-stats sh /opt/q05-tracker/gen-stats.sh >> /opt/q05-stats/logs/gen.log 2>&1
```

На VPS (точка входа):

1. Ключу туннеля нужно разрешить слушать ещё один порт. В
   `/home/tunnel/.ssh/authorized_keys` в опциях ключа добавьте
   `permitlisten="127.0.0.1:8091"` рядом с уже разрешёнными 2222 и 8080:

   ```
   restrict,port-forwarding,permitopen="127.0.0.1:1",
   permitlisten="127.0.0.1:2222",permitlisten="127.0.0.1:8080",
   permitlisten="127.0.0.1:8091" ssh-ed25519 AAAA... personalserver-tunnel
   ```

   Без этого `q05-stats-tunnel` падает с `remote port forwarding failed for
   listen port 8091`.

2. В `/opt/familychat-entry/Caddyfile` блок сайта должен выглядеть так:

   ```
   horgos-queue.pogovorim-chat.ru {
       encode zstd gzip
       header Strict-Transport-Security "max-age=31536000"

       handle /collect/* {
           uri strip_prefix /collect
           reverse_proxy 127.0.0.1:8091
       }
       handle /stats/* {
           reverse_proxy 127.0.0.1:8091
       }
       handle {
           reverse_proxy 127.0.0.1:8090
       }
   }
   ```

   Применить: `docker exec fc-caddy caddy validate --config /etc/caddy/Caddyfile`
   и затем `docker exec fc-caddy caddy reload --config /etc/caddy/Caddyfile`.
   Готовый фрагмент лежит в репозитории: `Caddyfile.snippet`.

Проверка:

```bash
ssh beelink "curl -s -o /dev/null -w '%{http_code}\n' 'http://127.0.0.1:8091/open?h=1'; tail -3 /opt/q05-stats/logs/events.log"
ssh nl-vps "curl -s -o /dev/null -w '%{http_code}\n' 'https://horgos-queue.pogovorim-chat.ru/collect/open?h=1'"
ssh nl-vps "curl -s -o /dev/null -w '%{http_code}\n' https://horgos-queue.pogovorim-chat.ru/stats/"
```

`/collect/...` должен отвечать 204, `/stats/` — 200, `/stats/stats.json` без
заголовка `X-Key` — 401. Новое событие появляется в `events.log` сразу,
`stats.json` пересобирается cron раз в 5 минут (или вручную:
`Q05_STATS_DIR=/opt/q05-stats sh /opt/q05-tracker/gen-stats.sh`).

События не содержат IP, User-Agent и номера брони — только тип, флаги и категорию.

## Точное место в очереди ZLA (queue_api)

Портал таможни ищет только по номеру брони и требует капчу Tencent, поэтому на
Beelink живёт отдельный сервис с одним headless-браузером. Страница ходит в него
через уже существующий маршрут `/collect/*`:

```
web/index.html → https://horgos-queue.pogovorim-chat.ru/collect/queue?num=...
              → Caddy → туннель 8091 → collector.py → 127.0.0.1:8092/queue
```

- Код: `scraper/queue_api.py`; работа с порталом — `scraper/official_zla.py`.
- Слушает только `127.0.0.1:8092`, наружу не открыт.
- `GET /queue?num=ZLA004900` → `{"num","status","ahead","ranking","cached","age","stale"}`.
  `ahead` — реальные машины впереди, `0` — машина уже выехала.
- `GET /health` → браузер, размер кэша, очереди, кулдаун после капчи.
- Кэш в памяти: свежий ответ — 10 минут (`Q05_QUEUE_FRESH_TTL`), отдаётся до
  15 минут (`Q05_QUEUE_MAX_AGE`) с пометкой `stale` и фоновым обновлением.
  Поэтому повторный посетитель получает ответ сразу, а на портал уходим, когда
  данных нет или им больше 15 минут.
- Лимиты: один посетитель — не чаще раза в 10 с и 30 запросов в час, живых
  запросов одновременно не больше 4. Лимит считается по `X-Forwarded-For`,
  который прокидывают Caddy и `collector.py`.
- В лог попадает маска `ZLA***292`; полный номер брони не пишется.
- Отдельный профиль браузера (`/opt/q05-official/profile-api`), чтобы не мешать
  сборщику ZLA.
- Если Chromium не поднимается `Q05_QUEUE_MAX_OPEN_FAILS` раз подряд
  (по умолчанию 5), процесс завершается сам, а `systemd` (`Restart=always`)
  перезапускает сервис. Это лечит залипание Playwright в долгоживущем
  процессе (`Sync API inside the asyncio loop`).
- Код сервиса обновляется автоматически: `scrape-and-push.sh` после `git pull`
  перезапускает `q05-queue-api.service`, если изменился `scraper/queue_api.py`
  (штамп с хешем лежит в `logs/.queue-api.sha`).

После правок сервис нужно перезапустить (это долгоживущий процесс, cron его не
трогает):

```bash
ssh beelink "cd /opt/q05-tracker && git pull --rebase"
ssh beelink "systemctl list-units --type=service | grep -i queue"   # найти юнит
ssh beelink "sudo systemctl restart <юнит>"
ssh beelink "curl -s http://127.0.0.1:8092/health"
```

Проверка снаружи:

```bash
curl -s 'https://horgos-queue.pogovorim-chat.ru/collect/queue?num=ZLA004900'
```

Если сервис недоступен, страница не ломается: показывает оценку по номерам с
пометкой «таможня не ответила».

## Тесты

```bash
python3 -m unittest discover -s scraper/tests -v   # сборщик и queue_api, без сети
node --test                                       # расчёт числа машин, ETA и страница
```

Тесты ZLA-сервиса поднимают HTTP-сервер и воркер, подменяя браузер, поэтому
проверяют кэш, лимиты, капчу и фоновое обновление без обращений к таможне.
GitHub Actions (`.github/workflows/tests.yml`) гоняет оба набора на каждый push
и pull request.

## Старый VPS

На `nl-vps` в `/opt/q05-tracker` ещё работает прежняя копия (nginx + сборщик в
Docker) и отдаёт `https://horgos-queue.pogovorim-chat.ru`. На странице сверху
висит красное предупреждение со ссылкой на github.io.

Когда старый адрес решено будет закрыть:

```bash
ssh nl-vps
cd /opt/q05-tracker && docker compose down
# убрать блок horgos-queue из /opt/familychat-entry/Caddyfile и перечитать:
cd /opt/familychat-entry && docker compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
```

`docker compose down` в `/opt/q05-tracker` мессенджер не затрагивает. Не выполнять
`docker system prune --volumes` — это уничтожит данные мессенджера.

## Обслуживание

```bash
ssh beelink "cd /opt/q05-tracker && git log --oneline -3 && tail -20 logs/cron.log"
ssh beelink "cd /opt/q05-tracker && bash scrape-and-push.sh"   # запуск вручную
ssh beelink "cd /opt/q05-tracker && git pull --rebase"          # после правок в GitHub
```

Если на табло поменяют разметку, в логе появится
`не найдено ... сайт поменял разметку?` — сайт продолжит показывать последние
данные с предупреждением об устаревании, пока парсер не поправят.

Сайт также периодически подменяет числа строкой `xorgos.com` (защита от
скрейпинга). Сборщик делает до пяти попыток, снимает суффикс, а если часть
плиток всё же пришла неполной — берёт прошлые значения и пишет в лог
`внимание: ... плиток пришли неполными`. Отдельных действий это не требует.
