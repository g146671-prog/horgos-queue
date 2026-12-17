#!/bin/bash
# Сборка данных на Beelink и публикация на GitHub Pages.
# Запускается по cron каждые 15 минут:
#   */15 * * * * bash /opt/q05-tracker/scrape-and-push.sh >> /opt/q05-tracker/logs/cron.log 2>&1
set -euo pipefail

REPO_DIR=/opt/q05-tracker
DATA_DIR="$REPO_DIR/data"
OFFICIAL_PY=/opt/q05-official/venv/bin/python
VPS_HOST=80.71.224.99
VPS_USER=root
VPS_KEY=/home/anton/.ssh/q05_vps
XORGOS_FILE="$DATA_DIR/xorgos.html"
export DATA_DIR
export SEED_FILE="$REPO_DIR/scraper/seed.json"
export OFFICIAL_ZLA_FILE="$DATA_DIR/official-zla.json"
LOG=$(date -u +"%Y-%m-%d %H:%M:%S")

# Если предыдущий запуск ещё не закончился — тихо выходим.
exec 9>"$REPO_DIR/logs/.scrape.lock"
flock -n 9 || { echo "$LOG previous run still active"; exit 0; }

# ZLA — с официального портала (headless Chromium). Если не получилось,
# scrape.py возьмёт ZLA с xorgos, как раньше.
if [ -x "$OFFICIAL_PY" ]; then
  if "$OFFICIAL_PY" "$REPO_DIR/scraper/official_zla.py" \
      --state "$DATA_DIR/official-zla-state.json" \
      --out "$OFFICIAL_ZLA_FILE" \
      --hint-file "$DATA_DIR/data.json" \
      >> "$REPO_DIR/logs/official.log" 2>&1; then
    echo "$LOG official zla ok"
  else
    echo "$LOG official zla failed (see logs/official.log)"
  fi
else
  echo "$LOG official python missing, ZLA from xorgos"
fi

# xorgos с VPS: с домашнего ISP сайт недоступен, а VPS его видит.
# -p сохраняет mtime файла на VPS, чтобы проверить свежесть, а не время scp.
if timeout 25 scp -p -q -i "$VPS_KEY" -o BatchMode=yes -o StrictHostKeyChecking=accept-new \
     "$VPS_USER@$VPS_HOST:/opt/q05-xorgos/index.html" "$XORGOS_FILE.tmp" 2>>"$REPO_DIR/logs/xorgos.log"; then
  mv "$XORGOS_FILE.tmp" "$XORGOS_FILE"
else
  echo "$LOG xorgos pull failed"
fi

XORGOS_AGE=999999
if [ -f "$XORGOS_FILE" ]; then
  XORGOS_AGE=$(( $(date +%s) - $(stat -c %Y "$XORGOS_FILE") ))
fi
if [ "$XORGOS_AGE" -lt 2700 ]; then
  export SOURCE_URL="file://$XORGOS_FILE"
  echo "$LOG xorgos file age ${XORGOS_AGE}s"
else
  echo "$LOG xorgos file stale (${XORGOS_AGE}s), using network"
fi

python3 "$REPO_DIR/scraper/scrape.py" --once
echo "$LOG scraper ok"
cp "$DATA_DIR/data.json" "$REPO_DIR/web/data/data.json"
cd "$REPO_DIR"

# Подхватить правки, сделанные в репозитории (workflow, документация).
# Локальный data.json при необходимости уходит в autostash и возвращается после rebase.
git pull --rebase --autostash --quiet origin main

# Сервис точного места в очереди долгоживущий: после обновления кода его надо
# перезапустить. Штамп с хешем не даёт дёргать сервис на каждом запуске cron.
QUEUE_STAMP="$REPO_DIR/logs/.queue-api.sha"
QUEUE_HASH=$(sha256sum "$REPO_DIR/scraper/queue_api.py" | cut -d' ' -f1)
if [ -n "$QUEUE_HASH" ] && [ "$(cat "$QUEUE_STAMP" 2>/dev/null)" != "$QUEUE_HASH" ]; then
  if sudo -n systemctl restart q05-queue-api.service 2>/dev/null; then
    printf '%s\n' "$QUEUE_HASH" > "$QUEUE_STAMP"
    echo "$LOG queue api restarted"
  else
    echo "$LOG queue api restart failed"
  fi
fi

# Приёмник статистики и его страница тоже обновляются из репозитория:
# копируем в /opt/q05-stats и перезапускаем q05-stats.service.
STATS_STAMP="$REPO_DIR/logs/.q05-stats.sha"
STATS_HASH=$(cat "$REPO_DIR/collector/collector.py" "$REPO_DIR/collector/stats/index.html" | sha256sum | cut -d' ' -f1)
if [ -n "$STATS_HASH" ] && [ "$(cat "$STATS_STAMP" 2>/dev/null)" != "$STATS_HASH" ]; then
  if [ -d /opt/q05-stats ] && \
     cp "$REPO_DIR/collector/collector.py" /opt/q05-stats/collector.py && \
     mkdir -p /opt/q05-stats/stats && \
     cp "$REPO_DIR/collector/stats/index.html" /opt/q05-stats/stats/index.html && \
     sudo -n systemctl restart q05-stats.service 2>/dev/null; then
    printf '%s\n' "$STATS_HASH" > "$STATS_STAMP"
    echo "$LOG stats collector updated"
  else
    echo "$LOG stats collector update failed"
  fi
fi

if git diff --quiet -- web/data/data.json; then
  echo "$LOG no change"
  exit 0
fi

git add web/data/data.json
git commit -m "data: $(date -u +%Y-%m-%dT%H:%M:%SZ)" --no-gpg-sign
git push --quiet origin main || {
  # Кто-то успел запушить между pull и push — ещё раз подтянуть и повторить.
  git pull --rebase --autostash --quiet origin main
  git push --quiet origin main
}
echo "$LOG push ok"
