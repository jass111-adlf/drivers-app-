#!/bin/sh
set -eu

: "${FLEET_MONITOR_HOST:?Set the application's HTTPS hostname}"
: "${FLEET_MONITOR_PING_URL:?Set the private Healthchecks.io ping URL}"
case "$FLEET_MONITOR_PING_URL" in
    https://hc-ping.com/*) ;;
    *)
        printf '%s\n' 'Expected a Healthchecks.io ping URL.' >&2
        exit 2
        ;;
esac

worker=$(docker compose --env-file .env.production ps -q retention) || worker=
worker_health=unavailable
if [ -n "$worker" ]; then
    worker_health=$(docker inspect --format '{{.State.Health.Status}}' "$worker") || worker_health=unavailable
fi

http_status=$(curl --silent --show-error --max-time 10 --output /dev/null --write-out '%{http_code}' \
    --resolve "$FLEET_MONITOR_HOST:443:127.0.0.1" "https://$FLEET_MONITOR_HOST/healthz/") || http_status=000

ping_url=$FLEET_MONITOR_PING_URL
if [ "$worker_health" != healthy ] || [ "$http_status" != 200 ]; then
    printf 'Fleet check failed. Retention %s, HTTPS status %s.\n' "$worker_health" "$http_status" >&2
    ping_url="$ping_url/fail"
fi

printf 'url = "%s"\n' "$ping_url" | curl --config - --fail --silent --show-error --max-time 10 --output /dev/null
