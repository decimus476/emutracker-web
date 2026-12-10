# emutracker-web: Emu Tracker in the browser, for servers and NAS boxes (Unraid, Synology,
# TrueNAS, any Docker or Podman host).
#
#   podman build -f docker/Dockerfile -t emutracker-web .
#
# Built on Emu Tracker's own image (its backend, the emulator list, 7-Zip), pinned to a release;
# Dependabot proposes newer ones.
# Folders:  /data    the collection (emulators/, launchers/, tools/)
#           /config  settings, the GitHub token file and the cache; the web UI's own files in web/
FROM ghcr.io/decimus476/emutracker:1.10.0

COPY requirements.txt /web/requirements.txt
RUN pip install --no-cache-dir --root-user-action=ignore -r /web/requirements.txt

COPY src/ /web/src/
# Not Emu Tracker's /app: Python looks in the current folder first, and /app/emutracker.py
# (its launch file) would hide the emutracker package in /app/src.
WORKDIR /web
COPY docker/entrypoint.sh /usr/local/bin/web-entrypoint.sh
RUN chmod 755 /usr/local/bin/web-entrypoint.sh

ENV PYTHONPATH=/app/src:/web/src \
    EMUTRACKER_WEB_PORT=8476 EMUTRACKER_WEB_USER=admin \
    EMUTRACKER_DATA=/data EMUTRACKER_CONFIG=/config
EXPOSE 8476

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python3 -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('EMUTRACKER_WEB_PORT', '8476') + '/healthz', timeout=4)"

LABEL org.opencontainers.image.title="Emu Tracker web" \
      org.opencontainers.image.description="Emu Tracker in the browser: downloads emulators, launchers and tools from their official release pages and keeps an archive of them" \
      org.opencontainers.image.source="https://github.com/decimus476/emutracker-web" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"

ENTRYPOINT ["/usr/local/bin/web-entrypoint.sh"]
