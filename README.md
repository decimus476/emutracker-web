# Emu Tracker web

**In development – not ready to use yet.** The first version (0.1.0) is being built; see
[docs/roadmap.md](docs/roadmap.md) for the plan.

Emu Tracker in the browser, for Docker / Podman on a home server or NAS (Unraid first). It
downloads emulators, launchers and tools from their official release pages, keeps them up to
date and archives old versions – like the [Emu Tracker](https://github.com/decimus476/emutracker)
desktop app, which it is built on. No VNC or remote desktop: a normal web page, on your phone too.

## A first look (once it's released)

```yaml
services:
  emutracker-web:
    image: ghcr.io/decimus476/emutracker-web:latest
    ports:
      - "8476:8476"
    environment:
      EMUTRACKER_WEB_PASSWORD: "choose-a-password"   # required
      # EMUTRACKER_WEB_USER: admin
      # EMUTRACKER_WEB_TRUSTED_PROXIES: 172.18.0.5   # behind a reverse proxy: its address (see below)
      # EMUTRACKER_GITHUB_TOKEN: ghp_...   # optional: GitHub allows 5,000 checks an hour instead of 60
      PUID: "1000"        # files are written as this user and group (Unraid: 99 / 100)
      PGID: "1000"
      TZ: Europe/London   # for the daily schedule
    volumes:
      - /path/to/collection:/data
      - /path/to/appdata/emutracker:/config
    restart: unless-stopped
```

Then open `http://<server>:8476` and sign in.

- It's meant for your home network. To reach it from outside, use your own VPN, or a reverse
  proxy with HTTPS (SWAG, Nginx Proxy Manager, Caddy) at its own address.
- **Behind a reverse proxy, set `EMUTRACKER_WEB_TRUSTED_PROXIES`** to the proxy's address (or a
  range such as `172.18.0.0/16`). After 5 wrong passwords an address has to wait; without this
  setting every visitor seems to come from the proxy, so someone guessing passwords would lock
  you out too.
- It works on its own: you don't need the desktop app. Everything, including your own emulators,
  launchers and tools, is set up in the browser.
- You can use it alongside the desktop app. If both use the same collection folder (for example a
  network share), use one at a time: the lock that stops them writing at once hasn't been tested
  over network shares yet and may not work there.

## Licence

GPL-3.0-or-later. Russo One font: SIL Open Font License (`src/emutracker_web/static/fonts/OFL.txt`).
htmx: Zero-Clause BSD. markdown-it-py (release notes): MIT.
