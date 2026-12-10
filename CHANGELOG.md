# Changelog

What's new in each version of Emu Tracker web. Each release on GitHub carries its section, and
the web UI shows them (the **New version** link in the top bar, Settings > About >
**Release notes**).

New changes go under "Unreleased"; before tagging a release,
`python3 scripts/changelog.py release X.Y.Z` turns that heading into the version and date.

## 0.3.0 (2026-12-10)

- Built on Emu Tracker 1.11.0.
- The web UI tells you when a new version is out: **New version** in the top bar, after its
  daily check (and a line in the Activity log). It opens the Release notes page: what's new
  since your version and how to update the container (Unraid, Docker Compose, docker run).
- Settings > About > **Release notes**: what's new in the version you have.
- Release notes for each version, in this file and on each GitHub release.

## 0.2.0 (2026-12-10)

- Built on Emu Tracker 1.10.0: the emulators, launchers and tools added to its list.
- Follow page: Arch Linux packages as a Linux format of their own. A saved choice of every
  format gets the new one; a choice that left formats out stays as it was.

## 0.1.1 (2026-12-09)

- Built on Emu Tracker 1.9.1.
- Trim and downloads take turns, and files can't be deleted during a trim.
- `*` is refused as a trusted proxy address (it let anyone get past the sign-in lock-out).
- The online emulator list is fetched every day, with the schedule on or off.
- A new password or user name signs out every device.
- The "another copy is working" banner also spots other programs holding the collection.

## 0.1.0 (2026-12-09)

- The first release: Emu Tracker in the browser, for Docker and Podman (Unraid, Synology,
  TrueNAS...).
