#!/bin/bash
# Раз в неделю делает снимок базы. Если сервер настроен как git-клон, ещё и пушит его в репозиторий.
set -euo pipefail
cd /opt/feed-platform/map

if [ ! -d .git ]; then
    venv/bin/python -m app.backup
    echo "снимок сохранён на сервере, git не настроен"
    exit 0
fi

git pull --ff-only --quiet
venv/bin/python -m app.backup
git add seed/map.db.gz
if git diff --cached --quiet; then
    echo "база не менялась"
    exit 0
fi
git commit --quiet -m "Снимок базы $(date +%F)"
git push --quiet origin main
echo "снимок отправлен"
