# AgriDrone web app image (edge server). The testbed configuration is baked in (.env and
# secrets.env), so the image runs without any environment injection; CI builds it for linux/amd64 and linux/arm64.

# Stage 1: the front end (frontend/build.sh, no Node.js): the browser libraries pinned in frontend/vendor.lock, and
# app/static/css/app.css from the templates and page scripts (Tailwind CSS standalone CLI + daisyUI), all checksum-verified.
FROM python:3.12-slim AS frontend
WORKDIR /src
COPY frontend/ frontend/
COPY app/templates/ app/templates/
COPY app/static/js/ app/static/js/
RUN sh frontend/build.sh

FROM python:3.12-slim
# lets each machine remove its previous AgriDrone image, and only that (README: Images built by CI)
LABEL org.opencontainers.image.source="https://github.com/agrarian-application-repository/agridrone-app"
RUN apt-get update && apt-get install -y --no-install-recommends tini && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --home-dir /app agd \
 && install -d -o agd /app
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=agd:agd . .
COPY --from=frontend /src/app/static/css/app.css app/static/css/app.css
COPY --from=frontend /src/app/static/vendor/ app/static/vendor/
# FLASK_SKIP_DOTENV: the settings are read by app/settings.py, not copied into the environment by the flask command
ENV PYTHONUNBUFFERED=1 FLASK_SKIP_DOTENV=1
USER agd
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD python -c "import urllib.request; from app.settings import Settings; urllib.request.urlopen('http://127.0.0.1:%d/health' % Settings().web_port, timeout=4)"
# migrate the schema, provision the account/UAVs/sensors, then gunicorn (one worker: the DroneKit links live in it)
ENTRYPOINT ["tini", "--", "./entrypoint.sh"]
