// SPDX-License-Identifier: GPL-3.0-or-later
// Emu Tracker web: the page's own behaviour (no inline scripts: the Content-Security-Policy
// allows only files served from here).
(function () {
  "use strict";

  var root = document.documentElement;

  function isDark() {
    if (root.classList.contains("theme-dark")) return true;
    if (root.classList.contains("theme-light")) return false;
    return window.matchMedia("(prefers-color-scheme: dark)").matches;
  }

  // The moon / sun button: switch to the other look and remember it for a year (a cookie, so
  // the server draws the next page in it straight away, without a flash of the other colours).
  function toggleTheme() {
    var next = isDark() ? "light" : "dark";
    root.classList.remove("theme-light", "theme-dark", "theme-auto");
    root.classList.add("theme-" + next);
    var secure = location.protocol === "https:" ? "; Secure" : "";
    document.cookie = "et_theme=" + next + "; Path=/; Max-Age=31536000; SameSite=Lax" + secure;
  }

  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-theme-toggle]");
    if (btn) toggleTheme();
    var tab = e.target.closest("[data-notes-tab]");
    if (tab) showNotesTab(tab.closest(".notes"), tab.getAttribute("data-notes-tab"));
  });

  // ---- The Notes window ----
  // A heading like "What's Changed" or "Changelog": the window opens there when a project
  // puts other text (download instructions...) first. As in the desktop app.
  var CHANGELOG = /what'?s\s+(changed|new)|change\s*log|^changes$|release\s+notes/i;

  function scrollToChangelog(section) {
    var body = section.closest(".notes-body");
    var heads = section.querySelectorAll(".markdown h1, .markdown h2, .markdown h3, .markdown h4");
    for (var i = 0; i < heads.length; i++) {
      if (CHANGELOG.test(heads[i].textContent.trim())) {
        if (i > 0 && body) body.scrollTop = heads[i].offsetTop - body.offsetTop - 8;
        return;
      }
    }
    if (body) body.scrollTop = 0;
  }

  // Stable / Nightly tabs when you follow both: one section shown at a time
  function showNotesTab(notes, which) {
    if (!notes) return;
    notes.querySelectorAll("[data-notes-tab]").forEach(function (t) {
      t.setAttribute("aria-selected", t.getAttribute("data-notes-tab") === which ? "true" : "false");
    });
    notes.querySelectorAll("[data-notes-panel]").forEach(function (p) {
      p.hidden = p.getAttribute("data-notes-panel") !== which;
      if (!p.hidden) scrollToChangelog(p);
    });
  }

  function setUpNotes(root) {
    var notes = root.querySelector(".notes");
    if (!notes) return;
    if (notes.querySelector("[data-notes-tab]")) showNotesTab(notes, "0");
    else notes.querySelectorAll("[data-notes-panel]").forEach(scrollToChangelog);
  }

  // htmx put the notes into the dialog: open it
  document.addEventListener("htmx:afterSwap", function (e) {
    var target = e.detail && e.detail.target;
    if (target && target.id === "modal") {
      if (!target.open) target.showModal();
      setUpNotes(target);
    }
  });

  // the notes as a page of their own (without htmx)
  document.addEventListener("DOMContentLoaded", function () {
    var page = document.querySelector(".notes-page");
    if (page) setUpNotes(page);
  });
})();
