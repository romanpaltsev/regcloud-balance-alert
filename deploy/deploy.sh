#!/usr/bin/env bash
set -euo pipefail

revision=${SSH_ORIGINAL_COMMAND:-}
if [[ ! "$revision" =~ ^[0-9a-f]{40}$ ]]; then
    printf 'Ожидается SHA коммита.\n' >&2
    exit 2
fi

deployment_dir=/srv/regcloud-balance-alert
export BALANCE_ENV_FILE="$deployment_dir/.env"

exec 9>"$deployment_dir/deploy.lock"
flock -w 120 9
cd "$deployment_dir/source"
git fetch --no-tags origin refs/heads/main
if [[ "$revision" != "$(git rev-parse FETCH_HEAD)" ]]; then
    printf 'Коммит %s больше не является вершиной main.\n' "$revision"
    exit 0
fi
git checkout --detach --force "$revision"

compose=(docker compose --env-file "$BALANCE_ENV_FILE" --project-name regcloud-balance-alert)
"${compose[@]}" config --quiet
"${compose[@]}" build

status=0
"${compose[@]}" run --rm --no-deps -T --entrypoint python balance-alert - <<'PY' || status=$?
import os

from monitor import MailSettings, MonitorError, fetch_balance

required = ("REGCLOUD_TOKEN", "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM", "MAIL_TO")
missing = [key for key in required if not os.getenv(key, "").strip()]

try:
    if "REGCLOUD_TOKEN" not in missing:
        fetch_balance(os.environ["REGCLOUD_TOKEN"])
        print("Токен Рег.облако проверен.")
    if missing:
        print("Деплой подготовлен. Заполните серверный .env: " + ", ".join(missing))
        raise SystemExit(42)
    MailSettings.from_env()
except MonitorError as error:
    raise SystemExit(str(error)) from None
PY

case "$status" in
    0) ;;
    42) exit 0 ;;
    *) exit "$status" ;;
esac

"${compose[@]}" up -d --no-build --wait --wait-timeout 30
"${compose[@]}" ps balance-alert
