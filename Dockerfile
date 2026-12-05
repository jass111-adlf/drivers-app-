FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FLEET_RUNTIME_DIR=/srv/fleet/runtime
WORKDIR /srv/fleet

RUN groupadd --gid 10001 fleet \
    && useradd --uid 10001 --gid fleet --no-create-home --shell /usr/sbin/nologin fleet \
    && install -d -m 0700 -o fleet -g fleet /srv/fleet/runtime

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY --chown=fleet:fleet manage.py .
COPY --chown=fleet:fleet fleet/ fleet/
COPY --chown=fleet:fleet operations/ operations/
COPY --chown=fleet:fleet static/ static/
COPY --chown=fleet:fleet templates/ templates/
COPY --chown=fleet:fleet deploy/healthcheck.py deploy/healthcheck.py

USER fleet
RUN FLEET_DEMO=1 python manage.py collectstatic --noinput --verbosity 0

EXPOSE 8000
CMD ["gunicorn", "fleet.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "4", "--timeout", "75", "--no-control-socket"]
