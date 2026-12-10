<p align="center">
  <img src="src/emutracker_web/static/img/logo.png" width="160" alt="Emu Tracker logo: an emu with binoculars">
</p>

# Emu Tracker web

DISCLAIMER: This tool was created with the assistance of AI. Specifically Claude Code.

Emu Tracker in the browser, for Docker / Podman on a home server or NAS (Unraid, Synology,
TrueNAS, QNAP, any Linux server). It downloads the newest releases of emulators, launchers and
tools from their official release pages as they come out, and keeps an archive of the older
ones, like the [Emu Tracker](https://github.com/decimus476/emutracker) desktop app, which it is
built on. It collects the download files: it doesn't install or update the programs themselves.
No VNC or remote desktop: a normal web page, on your phone too.

![The Emulators tab: each followed emulator with the version on disk, the latest release and its Notes, Files and Download or Update buttons](docs/screenshots/dashboard.png)

- **Follow** the emulators, launchers and tools you want, with the operating systems, Linux
  package types and CPU types you need: stable releases, nightly builds or both.
- **See what's new** at a glance, read the release notes, and download with **Update** /
  **Update all** (the newer versions of what you have) or **Download** / **Download all**
  (every build). Old versions move to an `_archive` folder; keep as many as you like.
- **A daily schedule** checks and updates everything you follow, without cron.
- **Files**: see what's in your collection, save a copy to your computer, or delete files.
- **Your own entries** from GitHub, GitLab, Forgejo / Gitea, SourceForge or direct links.
- **Data hoard** modes keep every build of everything you follow.
- **New version** in the top bar when Emu Tracker web has a new release, with its notes and how
  to update the container (Settings > About > **Release notes** for the version you have; also in
  [CHANGELOG.md](CHANGELOG.md)).

Images are built for x86-64 and ARM64 (Raspberry Pi 4/5, ARM NAS boxes), with 7-Zip included.

## Screenshots

**Follow**: tick what you want and choose the operating systems, Linux formats, CPU types and
how much to keep.

![The Follow page: the emulator list with ticks, status and channel, and the systems, Linux formats, CPU types and collection beside it](docs/screenshots/follow.png)

**Update all** shows what it will download before it starts.

![Update all asking first: four emulators, each from its version on disk to the latest, 7 files, about 180.6 MB](docs/screenshots/update-all.png)

**Files**: an entry's current and older versions, to save a copy or delete.

![The Files window for PCSX2: the current version and two older ones, each file with Download and Delete](docs/screenshots/files.png)

A dark theme, and a layout for phones.

<p>
  <img src="docs/screenshots/dashboard-dark.png" width="640" alt="The Emulators tab in the dark theme">
  <img src="docs/screenshots/phone-dashboard.png" width="200" alt="The Emulators tab on a phone, with the tabs at the bottom">
</p>

## Setting it up

| Folder in the container | What to map there |
|---|---|
| `/data` | your collection: it holds `emulators/`, `launchers/` and `tools/` (made on the first download) |
| `/config` | settings, the GitHub token and the cache (any empty folder) |

| Setting | |
|---|---|
| `EMUTRACKER_WEB_PASSWORD` | **required**: the password to sign in with |
| `EMUTRACKER_WEB_USER` | the user name to sign in with (default `admin`) |
| `EMUTRACKER_GITHUB_TOKEN` | optional: without a token GitHub allows 60 checks an hour, with one 5,000. A fine-grained token with read-only access to public repositories is enough. It can also be added in the page's Settings. |
| `EMUTRACKER_WEB_TRUSTED_PROXIES` | only behind a reverse proxy: see [Reverse proxy](#reverse-proxy) |
| `PUID`, `PGID` | the user and group the files are written as (default 1000:1000; Unraid 99:100) |
| `UMASK` | permissions of new files (default 022; Unraid 000) |
| `TZ` | your time zone, e.g. `Europe/London`, for the daily schedule (Unraid sets it for you) |
| `EMUTRACKER_WEB_PORT` | the port inside the container (default 8476; usually you change the published port instead) |
| `EMUTRACKER_WEB_AUTH` | `off` turns sign-in off. Only if every way to the page goes through something else that asks for a password: anyone who can reach the port itself gets straight in. |

### Unraid

1. Open the Unraid terminal and fetch the template:
   ```sh
   wget -O /boot/config/plugins/dockerMan/templates-user/emutracker-web.xml \
       https://raw.githubusercontent.com/decimus476/unraid-templates/main/templates/emutracker-web.xml
   ```
2. **Docker > Add Container**, choose **emutracker-web** under **Template**.
3. Set **Collection** (e.g. `/mnt/user/emulation`) and a **Password**; optionally a **GitHub
   token**. Apply.
4. Click the container's icon > **WebUI**, or open `http://<server>:8476`, and sign in.

To update: **Docker > Check for Updates**.

### Docker Compose (any host)

Copy [`docker/compose.yaml`](docker/compose.yaml), edit the paths, the password and the IDs,
then:

```sh
docker compose up -d
```

and open `http://<server>:8476`. To update: `docker compose pull && docker compose up -d`.

### Plain `docker run` or Podman

```sh
docker run -d --name emutracker-web -p 8476:8476 \
    -v /path/to/collection:/data -v /path/to/config:/config \
    -e EMUTRACKER_WEB_PASSWORD=choose-a-password -e PUID=1000 -e PGID=1000 -e TZ=Europe/London \
    --restart unless-stopped ghcr.io/decimus476/emutracker-web
```

`podman run` takes the same options.

## The first time

1. **Sign in.** After 5 wrong passwords an address has to wait a minute (then 15 minutes).
2. **Follow** (top bar): tick what you want, choose the operating systems and the rest, and
   save. A collection that already has files is followed as it is until you save.
3. On the **Emulators**, **Launchers** and **Tools** tabs, **Download all** gets what you follow;
   **Update all** later downloads their new releases.
4. **Settings**: add a GitHub token if you follow a lot (GitHub's limit of 60 checks an hour is
   reached quickly), and switch the **daily schedule** on.

## Away from home

Emu Tracker web is made for your home network. **To use it while you're away, use a VPN**:
WireGuard or Tailscale (both available on Unraid) let your phone or laptop reach your home
network as if you were there, and nothing is put on the internet.

## Reverse proxy

A reverse proxy gives the page an HTTPS address such as `https://emutracker.example.com`. That's
useful at home too (a local domain, or one only reachable through your VPN). If the proxy is
reachable from the internet, so is the page.

Behind a proxy:

- Give it **an address of its own**: a subdomain such as `emutracker.example.com`, or a port.
  Running under a path (`https://example.com/emutracker/`) isn't supported.
- The proxy must pass on the address you typed (the `Host` header, or `X-Forwarded-Host`):
  otherwise every change is refused with "This change didn't come from Emu Tracker's own page".
  The proxies below do this as they are set up here.
- **Set `EMUTRACKER_WEB_TRUSTED_PROXIES`** to the proxy's address as the container sees it, or
  the range of the Docker network they share (e.g. `172.18.0.0/16`; `docker network inspect
  <network>` shows its `Subnet`). Several are separated by commas. Without it, every visitor
  seems to come from the proxy, so someone guessing passwords would lock you out too.
- Over HTTPS the sign-in cookie is marked Secure (the proxy says so in `X-Forwarded-Proto`).
- Downloads and the activity log update live (Server-Sent Events); the page tells nginx not to
  hold them back, so nothing needs changing for that.

### SWAG

Save as `/config/nginx/proxy-confs/emutracker-web.subdomain.conf` in SWAG's folder, with both
containers on the same custom Docker network (e.g. `proxynet` on Unraid), add `emutracker` to
SWAG's `SUBDOMAINS`, and restart SWAG:

```nginx
server {
    listen 443 ssl;
    listen [::]:443 ssl;

    server_name emutracker.*;

    include /config/nginx/ssl.conf;

    client_max_body_size 0;

    location / {
        include /config/nginx/proxy.conf;
        include /config/nginx/resolver.conf;
        set $upstream_app emutracker-web;
        set $upstream_port 8476;
        set $upstream_proto http;
        proxy_pass $upstream_proto://$upstream_app:$upstream_port;
    }
}
```

### Nginx Proxy Manager

**Hosts > Proxy Hosts > Add Proxy Host:**

- **Domain Names**: `emutracker.example.com`
- **Scheme** `http`, **Forward Hostname / IP** `emutracker-web` (on the same Docker network) or
  the server's address, **Forward Port** `8476`
- **SSL** tab: request a certificate, tick **Force SSL**.

### Caddy

```caddy
emutracker.example.com {
    reverse_proxy emutracker-web:8476
}
```

### Traefik

Labels on the container (Compose), with your own entry point and certificate resolver names:

```yaml
    labels:
      - traefik.enable=true
      - traefik.http.routers.emutracker.rule=Host(`emutracker.example.com`)
      - traefik.http.routers.emutracker.entrypoints=websecure
      - traefik.http.routers.emutracker.tls.certresolver=letsencrypt
      - traefik.http.services.emutracker.loadbalancer.server.port=8476
```

## With the desktop app or the command line

It works on its own: you don't need the desktop app, and everything (your own emulators,
launchers and tools too) is set up in the browser. It keeps its choices in
`/config/web/webui.json`, apart from the desktop app's and the command line's.

You can use it alongside them on the same collection. They take turns through a lock file, and
while another copy is working the page shows a banner and its downloads wait. Over a network
share (SMB) that lock hasn't been tested yet and may not be seen by both, so if both use the
same storage, use one at a time.

## When something's wrong

The dashboard shows a banner when:

- **the collection folder is missing or can't be written to**: check the `/data` path and the
  folder's owner (`PUID` / `PGID`);
- **the collection is inside the container**: nothing is mapped to `/data`, so downloads would be
  lost when the container is updated;
- **another copy of Emu Tracker is working on the collection**: downloads wait and start when
  it has finished;
- **GitHub's hourly limit is reached**: checks carry on when the hour is over; a token raises
  the limit.

The container's log (Unraid: the container's icon > **Logs**) and the page's **Activity log**
show what happened.

## License

GPL-3.0-or-later. Russo One font: SIL Open Font License (`src/emutracker_web/static/fonts/OFL.txt`).
htmx: Zero-Clause BSD. markdown-it-py (release notes): MIT.
