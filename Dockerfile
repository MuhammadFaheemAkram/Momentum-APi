# ---------------------------------------------------------------------------
# Momentum API image (Phase 8). ONE image, run as several services by
# docker-compose.yml: migrate, api, worker, push (the fake provider).
# Built and run for real on Colima: docs/PHASE_8_SUMMARY.md.
#
# Android analogy: the release build. The same code, packaged once, then
# started with different "entry points" (like one APK with several activities).
# ---------------------------------------------------------------------------
FROM python:3.15-slim

# No .pyc files in the image; logs go straight to `docker logs` (no buffering).
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies FIRST, in their own layer: a code change doesn't reinstall them
# (the build reuses this layer from its cache: seconds instead of a minute).
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Never run as root inside the container. The export directory is created
# HERE, owned by that user: a named volume mounted on it copies this
# ownership the first time, so the worker can write and the API can read.
RUN useradd --create-home --uid 1000 momentum \
    && mkdir -p /app/var/exports \
    && chown -R momentum /app/var

COPY app ./app
COPY alembic ./alembic
COPY alembic.ini .
COPY scripts ./scripts

USER momentum
ENV EXPORT_DIR=/app/var/exports
EXPOSE 8004

# The default command is the API. docker-compose.yml overrides it for the
# worker, the migration and the fake push provider.
#
#   sh -c "... && exec uvicorn"   `exec` REPLACES the shell with Uvicorn, so
#                                 Uvicorn is PID 1 and gets Docker's SIGTERM.
#                                 Without it the shell gets the signal, ignores
#                                 it, and Docker kills everything 10 s later.
#   rm -rf + mkdir                Prometheus multiprocess files from a previous
#                                 run must go (app/core/metrics.py); only when
#                                 PROMETHEUS_MULTIPROC_DIR is set (the api service).
#   --workers $API_WORKERS        processes; each has its own connection pool
#   --timeout-graceful-shutdown   on SIGTERM, requests in flight get 10 s
#   --timeout-keep-alive 75       keep idle connections 75 s (Uvicorn's default
#                                 is 5). A client that reuses a connection at
#                                 the moment the server closes it gets NO answer:
#                                 measured 8 of 200 at ~5 s idle with the default,
#                                 0 with 75 (scripts/keepalive_race.py). Must be
#                                 LONGER than any client's or load balancer's
#                                 idle timeout (an AWS ALB: 60 s).
CMD ["sh", "-c", "if [ -n \"$PROMETHEUS_MULTIPROC_DIR\" ]; then rm -rf \"$PROMETHEUS_MULTIPROC_DIR\" && mkdir -p \"$PROMETHEUS_MULTIPROC_DIR\"; fi && exec uvicorn app.main:app --host 0.0.0.0 --port 8004 --workers \"${API_WORKERS:-2}\" --timeout-graceful-shutdown 10 --timeout-keep-alive 75"]
