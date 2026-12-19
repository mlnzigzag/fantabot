#!/bin/sh
# FantaBot — aggiornamento automatico da origin/main. Vedi docs/deploy-alpine.md, sezione 9.
#
# Da cron, come utente fantabot (crontab -e):
#   */5 * * * * /home/fantabot/app/deploy/update.sh
#
# Se su origin/main c'è un commit nuovo: lo scarica (solo fast-forward), aggiorna le dipendenze
# se requirements*.txt è cambiato, lancia i test e riavvia il servizio. Se i test falliscono
# torna al commit precedente e non riprova quel commit. Log in ~/logs/update.log; i problemi
# arrivano anche a ADMIN_CHAT_ID.
set -u
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

APP=$(cd "$(dirname "$0")/.." && pwd)
FANTABOT_HOME=${FANTABOT_HOME:-$(dirname "$APP")}
VENV=${FANTABOT_VENV:-$FANTABOT_HOME/.venv}
BRANCH=${FANTABOT_BRANCH:-main}
LOG=${FANTABOT_UPDATE_LOG:-$FANTABOT_HOME/logs/update.log}
FAILED=$FANTABOT_HOME/data/update-failed   # commit scartato: non si riprova finché non ne arriva uno nuovo
LOCK=/tmp/fantabot-update.lock

# Stesso fuso orario del bot: TZ dall'ambiente o dal .env (default Europe/Rome), così gli orari
# di update.log coincidono con quelli di fantabot.log. Sotto cron TZ di solito non è impostata.
[ -n "${TZ:-}" ] || TZ=$(sed -n 's/^TZ=//p' "$APP/.env" 2>/dev/null | tail -n 1 | tr -d "\"' \r")
export TZ="${TZ:-Europe/Rome}"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }
alert() {
    log "$*"
    (cd "$APP" && "$VENV/bin/python" -m fantabot notify-admin "$*") >> "$LOG" 2>&1 || true
}

mkdir -p "$(dirname "$LOG")"
mkdir "$LOCK" 2>/dev/null || exit 0   # un aggiornamento è già in corso
trap 'rmdir "$LOCK"' EXIT
cd "$APP" || exit 1

git fetch -q origin "$BRANCH" >> "$LOG" 2>&1 || { log "git fetch fallito"; exit 1; }
old=$(git rev-parse HEAD)
new=$(git rev-parse "origin/$BRANCH")
[ "$old" = "$new" ] && exit 0
[ -f "$FAILED" ] && [ "$(cat "$FAILED")" = "$new" ] && exit 0
old_s=$(git rev-parse --short "$old")
new_s=$(git rev-parse --short "$new")

skip() {
    echo "$new" > "$FAILED"
    alert "Aggiornamento a $new_s non applicato: $1"
    exit 1
}

[ "$(git rev-parse --abbrev-ref HEAD)" = "$BRANCH" ] || skip "il codice sul server non è sul branch $BRANCH"
[ -z "$(git status --porcelain --untracked-files=no)" ] || skip "ci sono modifiche locali in $APP"
git merge -q --ff-only "origin/$BRANCH" >> "$LOG" 2>&1 || skip "non è un fast-forward di $old_s"

rollback() {
    git reset -q --hard "$old"
    skip "$1. Resto su $old_s"
}

if git diff --name-only "$old" "$new" | grep -q '^requirements'; then
    "$VENV/bin/pip" install -q -r requirements-dev.txt >> "$LOG" 2>&1 || rollback "pip install fallito"
fi
"$VENV/bin/python" -m pytest -q -p no:cacheprovider >> "$LOG" 2>&1 || rollback "test falliti (dettagli in $LOG)"

rm -f "$FAILED"
log "aggiornato $old_s -> $new_s (versione $(cat VERSION 2>/dev/null))"

# I file installati in /etc non si aggiornano da soli: vanno ricopiati da root (docs/deploy-alpine.md).
system=$(git diff --name-only "$old" "$new" -- deploy/openrc deploy/doas deploy/logrotate | tr '\n' ' ')
[ -z "$system" ] || alert "Aggiornato a $new_s: sono cambiati file da reinstallare a mano da root: $system"
doas rc-service fantabot restart >> "$LOG" 2>&1 || alert "Aggiornato a $new_s ma il riavvio del servizio è fallito"
