# SPDX-License-Identifier: GPL-3.0-or-later
"""CHANGELOG.md, for releases (a copy of Emu Tracker's packaging/changelog.py):

    python3 scripts/changelog.py notes 0.3.0     the notes of 0.3.0 (the GitHub release's text)
    python3 scripts/changelog.py release 0.3.0   "## Unreleased" becomes "## 0.3.0 (today)" (before tagging)

Both stop with an error (exit 1) when there is nothing to use: a release needs notes.
"""
import datetime
import re
import sys
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "CHANGELOG.md"
HEADING = re.compile(r"^## (\S+)", re.M)


def sections(text):
    """{heading's first word ("Unreleased", "1.10.0"...): the text under it}"""
    found = list(HEADING.finditer(text))
    out = {}
    for i, m in enumerate(found):
        end = found[i + 1].start() if i + 1 < len(found) else len(text)
        body = text[m.end():end].split("\n", 1)[1] if "\n" in text[m.end():end] else ""
        out[m.group(1)] = body.strip()
    return out


def notes(text, version):
    body = sections(text).get(version, "")
    # what follows the last version's list is the file's own footer, not notes
    body = re.split(r"\n\n(?=Earlier versions)", body)[0].strip()
    # lines wrapped in the file become one line: GitHub (and the app) keep single line breaks
    # (a line that starts a list item or a heading starts a new line)
    return re.sub(r"(?<=\S)\n[ \t]*(?=\S)(?![-*+][ \t]|#|\d+\.[ \t])", " ", body)


def release(text, version, today=None):
    if version in sections(text):
        raise SystemExit(f"changelog.py: CHANGELOG.md already has a section for {version}")
    if not sections(text).get("Unreleased"):
        raise SystemExit("changelog.py: nothing under \"## Unreleased\" in CHANGELOG.md: "
                         "write what's new in this version first")
    day = today or datetime.date.today().isoformat()
    return re.sub(r"^## Unreleased[^\n]*", f"## {version} ({day})", text, count=1, flags=re.M)


def main(argv):
    if len(argv) != 3 or argv[1] not in ("notes", "release"):
        raise SystemExit(__doc__)
    text = FILE.read_text(encoding="utf-8")
    if argv[1] == "notes":
        found = notes(text, argv[2])
        if not found:
            raise SystemExit(f"changelog.py: no notes for {argv[2]} in CHANGELOG.md")
        print(found)
    else:
        FILE.write_text(release(text, argv[2]), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv)
