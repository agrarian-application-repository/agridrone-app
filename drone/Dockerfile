# syntax=docker/dockerfile:1.7
# AgriDrone Pi 5 image (the drone's companion computer): receiver-Pico bridge + MAVProxy + ArduCopter autopilot, one container.
# The testbed configuration is baked in (.env and secrets.env), so the image runs without any
# environment injection; CI builds it for linux/amd64 and linux/arm64.
# ArduPilot's prebuilt Linux ArduCopter binaries (with a built-in vehicle model) are statically linked; the Pi 5 runs
# the 32-bit ARM build natively. This stage runs on the target platform and keeps the binary for its architecture.
FROM python:3.12-slim AS autopilot
ADD --checksum=sha256:7862662092edc2861fc03da3d6fb2f0136d1670e563ca324eb52c1a324d1e14b \
    https://firmware.ardupilot.org/Copter/stable-4.6.3/SITL_x86_64_linux_gnu/arducopter /dl/amd64
ADD --checksum=sha256:2762ddf24d68f7afd3f73ca7d8b11bc063dc4740cdfe7ff334ef8adf4f1ac6d6 \
    https://firmware.ardupilot.org/Copter/stable-4.6.3/SITL_arm_linux_gnueabihf/arducopter /dl/arm64
RUN install -m 755 "/dl/$(dpkg --print-architecture)" /arducopter

FROM python:3.12-slim
# lets each machine remove its previous AgriDrone image, and only that (README: Images built by CI)
LABEL org.opencontainers.image.source="https://github.com/agrarian-application-repository/agridrone-app"
RUN apt-get update && apt-get install -y --no-install-recommends tini && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --groups dialout --home-dir /app agd \
 && install -d -o agd /app /data
WORKDIR /app
COPY requirements.txt requirements-mavproxy.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
 && pip install --no-cache-dir --no-deps -r requirements-mavproxy.txt
COPY --from=autopilot /arducopter /opt/autopilot/arducopter
ADD --chmod=644 --checksum=sha256:5e01345b45d1c6190b28bece5638bbdd4cf1cce35e05bbbf480ab24d2b51aa0e \
    https://raw.githubusercontent.com/ArduPilot/ardupilot/Copter-4.6.3/Tools/autotest/default_params/copter.parm /opt/autopilot/copter.parm
COPY --chown=agd:agd . .
ENV PYTHONUNBUFFERED=1
USER agd
VOLUME /data
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import urllib.request; from bridge.settings import Settings; urllib.request.urlopen('http://127.0.0.1:%d/health' % Settings().bridge_port, timeout=4)"
ENTRYPOINT ["tini", "--", "python", "-m", "bridge"]
