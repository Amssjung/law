#!/bin/sh
set -eu
if [ "${APP_ENV:-}" != "production" ]; then
  echo "production entrypoint refuses APP_ENV other than production" >&2
  exit 1
fi
if [ "${DJANGO_DEBUG:-}" != "0" ]; then
  echo "production entrypoint refuses DJANGO_DEBUG" >&2
  exit 1
fi
case "${1:-serve}" in
  worker) exec python manage.py run_worker ;;
  serve)
    python manage.py migrate --noinput
    python manage.py collectstatic --noinput
    exec uvicorn config.asgi:application --host 0.0.0.0 --port 8000
    ;;
  *) exec "$@" ;;
esac
