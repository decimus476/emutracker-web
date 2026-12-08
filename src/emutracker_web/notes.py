# SPDX-License-Identifier: GPL-3.0-or-later
"""Release notes as safe HTML for the Notes window.

Notes are written by the projects (Markdown on GitHub, Forgejo and GitLab), so nothing in
them is trusted: raw HTML is turned into Markdown first (links stay, images and other tags
go) and Markdown's own HTML is switched off, so no tag from the notes reaches the page;
links work only for http(s) and mailto, and open in a new tab; pictures (badges...) are
shown as their text, as in the desktop app.

`_html_to_markdown` and `notes_markdown` are copied from Emu Tracker's desktop app
(src/emutracker/app/notes.py): keep them in step with the originals.
"""

from __future__ import annotations

import re

from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from markupsafe import Markup

CHANGELOG_HEADING = re.compile(r"what'?s\s+(changed|new)|change\s*log|^changes$|release\s+notes", re.I)
SAFE_LINK = re.compile(r"^(https?:|mailto:)", re.I)


# -- copied from Emu Tracker's desktop app (app/notes.py) --
def _html_to_markdown(line):
    """HTML inside Markdown notes (badges, <a>, <br>...) as plain Markdown: Qt's Markdown reader
    drops most of a document that contains raw HTML (gopher64's notes start with an itch.io
    badge). Links stay links, images go, other tags are removed."""
    line = re.sub(r"<img\b[^>]*>", "", line, flags=re.I)
    line = re.sub(r"<br\s*/?>", "  \n", line, flags=re.I)

    def link(m):
        text = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        return f"[{text}]({m.group(1)})" if text else ""
    line = re.sub(r"""<a\b[^>]*?href=["']([^"']+)["'][^>]*>(.*?)</a>""", link, line, flags=re.I | re.S)
    return re.sub(r"</?[a-zA-Z][^>]*>", "", line)


def notes_markdown(text):
    """Release notes ready for Qt's Markdown view. GitHub-style: a single line break is shown
    as one (standard Markdown would join the lines into a paragraph), and HTML is turned into
    Markdown. Code blocks are left alone."""
    out, fenced = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            out.append(line)
            continue
        if not fenced:
            line = _html_to_markdown(line)
        out.append(line if fenced or not line.strip() else line.rstrip() + "  ")
    return "\n".join(out)
# -- end of the copy --


def _markdown():
    md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
    md.enable(["table", "strikethrough"])
    md.validateLink = lambda url: bool(SAFE_LINK.match(url.strip()))

    def link_open(self, tokens, idx, options, env):
        tokens[idx].attrSet("target", "_blank")
        tokens[idx].attrSet("rel", "noopener noreferrer nofollow")
        return self.renderToken(tokens, idx, options, env)

    def image(self, tokens, idx, options, env):
        # pictures aren't loaded (the page only shows its own): their text instead
        return escapeHtml(self.renderInlineAsText(tokens[idx].children or [], options, env))

    md.add_render_rule("link_open", link_open)
    md.add_render_rule("image", image)
    return md


_MD = _markdown()


def render(text: str) -> Markup:
    """A release's notes as HTML that is safe to put in the page."""
    return Markup(_MD.render(notes_markdown(text or "")))
