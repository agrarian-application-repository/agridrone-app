# AgriDrone middleware image: data relay + one MAVProxy per drone, one container.
# The testbed configuration is baked in (.env and secrets.env), so the image runs without any
# environment injection; CI builds it for linux/amd64 and linux/arm64.
FROM python:3.12-slim
# lets each machine remove its previous AgriDrone image, and only that (README: Images built by CI)
LABEL org.opencontainers.image.source="https://github.com/agrarian-application-repository/agridrone-app"
RUN apt-get update && apt-get install -y --no-install-recommends tini && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --home-dir /app agd \
 && install -d -o agd /app /data
WORKDIR /app
COPY requirements.txt requirements-mavproxy.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
 && pip install --no-cache-dir --no-deps -r requirements-mavproxy.txt
COPY --chown=agd:agd . .
ENV PYTHONUNBUFFERED=1
USER agd
VOLUME /data
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import urllib.request; from relay.settings import Settings; urllib.request.urlopen('http://127.0.0.1:%d/health' % Settings().relay_port, timeout=4)"
ENTRYPOINT ["tini", "--", "python", "-m", "relay"]
