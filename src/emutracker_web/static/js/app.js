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

  // htmx put the notes (or a question) into the dialog: name it after its heading, open it
  document.addEventListener("htmx:afterSwap", function (e) {
    var target = e.detail && e.detail.target;
    if (target && target.id === "modal") {
      var heading = target.querySelector("h2");
      if (heading) {
        heading.id = "modal-title";
        target.setAttribute("aria-labelledby", "modal-title");
      }
      if (!target.open) target.showModal();
      setUpNotes(target);
      warnUnsaved(target);
    }
  });

  // Adding or removing your own entry reloads the Follow page: say so if it has unsaved changes
  function warnUnsaved(dialog) {
    var form = document.querySelector("[data-follow-form][data-dirty]");
    var place = dialog.querySelector(".own-body, .ask-title");
    if (!form || !place || dialog.querySelector(".own-unsaved")) return;
    var p = document.createElement("p");
    p.className = "notice own-unsaved";
    p.textContent = "This page has unsaved changes: they're lost when it reloads after this. " +
      "Cancel and save them first to keep them.";
    if (place.classList.contains("ask-title")) place.after(p);
    else place.prepend(p);
  }

  // the Add window was checked again: it replaced itself, so the warning goes back in
  document.addEventListener("htmx:afterSettle", function (e) {
    var modal = document.getElementById("modal");
    if (modal && modal.open && modal.contains(e.detail.elt)) warnUnsaved(modal);
  });

  // A click outside the Notes window or a question (on the dimmed page) closes it. Not the
  // Add your own window: a stray click there would lose what was typed.
  document.addEventListener("click", function (e) {
    var dialog = e.target;
    if (!dialog || dialog.id !== "modal" || !dialog.open || dialog.querySelector(".own")) return;
    var box = dialog.getBoundingClientRect();
    var outside = e.clientX < box.left || e.clientX > box.right || e.clientY < box.top || e.clientY > box.bottom;
    if (outside) dialog.close();
  });

  // Close and Cancel in a window are links (for pages without scripts): here they close it
  document.addEventListener("click", function (e) {
    var link = e.target.closest("[data-close-dialog]");
    var dialog = link && link.closest("dialog");
    if (!dialog) return;
    e.preventDefault();
    dialog.close();
  });

  // a question's answer was sent: close the window
  document.addEventListener("htmx:afterRequest", function (e) {
    var form = e.detail && e.detail.elt && e.detail.elt.closest && e.detail.elt.closest("[data-close-modal]");
    var modal = document.getElementById("modal");
    if (form && modal && modal.open) modal.close();
  });

  // ---- The Downloads column: its two tabs, and live updates from the server ----
  document.addEventListener("click", function (e) {
    var tab = e.target.closest("[data-side-tab]");
    if (!tab) return;
    var side = tab.closest(".side");
    side.querySelectorAll("[data-side-tab]").forEach(function (t) {
      var on = t === tab;
      t.setAttribute("aria-selected", on ? "true" : "false");
      document.getElementById(t.getAttribute("aria-controls")).hidden = !on;
    });
    if (tab.getAttribute("data-side-tab") === "activity") scrollLogDown();
  });

  function scrollLogDown() {
    var log = document.getElementById("activity");
    if (log) log.scrollTop = log.scrollHeight;
  }

  function fill(id, html) {
    var el = document.getElementById(id);
    if (!el) return;
    var atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
    el.innerHTML = html;
    if (window.htmx) window.htmx.process(el);
    if (id === "activity" && atBottom) scrollLogDown();
  }

  // Server-Sent Events: the server sends the Downloads list and the activity log again when
  // they change. The browser reconnects by itself when the connection ends.
  document.addEventListener("DOMContentLoaded", function () {
    if (!document.querySelector("[data-live]") || !window.EventSource) return;
    var source = new EventSource("/events");
    source.addEventListener("jobs", function (e) {
      var data = JSON.parse(e.data);
      fill("jobs", data.html);
      var count = document.getElementById("jobs-count");
      if (count) count.textContent = data.active ? " (" + data.active + ")" : "";
    });
    source.addEventListener("activity", function (e) {
      fill("activity", JSON.parse(e.data).html);
    });
  });

  // the notes as a page of their own (without htmx)
  document.addEventListener("DOMContentLoaded", function () {
    var page = document.querySelector(".notes-page");
    if (page) setUpNotes(page);
  });

  // ---- The save bar (Follow, Settings): shown only while there's something to save ----
  // It stays when the page has errors, or (Follow) has never been saved (data-keep); after
  // a save it says "Saved." for a moment. Without scripts it's always there.
  var SAVED_FOR = 4000;
  function savebar(form) {
    var bar = document.querySelector("[data-savebar]");
    if (!bar) return { changed: function () {}, reset: function () {} };
    var keep = bar.hasAttribute("data-keep"), timer = null;
    function show(on) {
      clearTimeout(timer);
      bar.hidden = !(on || keep);
    }
    if (bar.hasAttribute("data-just-saved")) {
      show(true);
      timer = setTimeout(function () { bar.hidden = !keep; }, SAVED_FOR);
    } else {
      show(false);
    }
    return { changed: function () { show(true); }, reset: function () { show(false); } };
  }

  // ---- The Follow page ----
  // The Emulators / Launchers / Tools tables are all in the one form: the tabs only show one,
  // so ticks on another tab are kept until Save (without scripts, the tabs are links).
  function setUpFollow(form) {
    var note = form.querySelector("[data-save-note]");
    var first = note.textContent;
    var bar = savebar(form);

    function showKind(kind) {
      form.querySelectorAll("[data-follow-tab]").forEach(function (t) {
        if (t.getAttribute("data-follow-tab") === kind) t.setAttribute("aria-current", "true");
        else t.removeAttribute("aria-current");
      });
      form.querySelectorAll("[data-follow-panel], [data-follow-count], [data-follow-add]").forEach(function (p) {
        p.hidden = (p.getAttribute("data-follow-panel") || p.getAttribute("data-follow-count") ||
                    p.getAttribute("data-follow-add")) !== kind;
      });
      form.querySelector("[data-follow-kind]").value = kind;
      history.replaceState(null, "", "/follow?kind=" + encodeURIComponent(kind));
    }

    function count() {
      form.querySelectorAll("[data-follow-panel]").forEach(function (p) {
        var kind = p.getAttribute("data-follow-panel");
        var n = p.querySelectorAll('input[name="follow"]:checked').length;
        var out = form.querySelector('[data-follow-count="' + kind + '"] [data-n]');
        if (out) out.textContent = n;
        var all = p.querySelector("[data-follow-all]");
        if (all) {
          var total = p.querySelectorAll('input[name="follow"]').length;
          all.checked = total > 0 && n === total;
          all.indeterminate = n > 0 && n < total;
        }
      });
    }

    // the tick box in each table's header: follow all of that tab, or none
    // While release checks run (just after saving), the Status column updates itself
    function showStatus(cell, st) {
      cell.textContent = "";
      var span = document.createElement("span");
      if (st[1]) {
        span.className = "tag tag-" + st[0];
        span.textContent = st[1];
        if (st[2]) span.title = st[2];
      } else {
        span.className = "muted small";
        span.textContent = "–";
        span.title = "Checked once you follow it";
      }
      cell.appendChild(span);
    }
    function pollStatus() {
      fetch("/follow/status", { credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (!data) return;
          Object.keys(data.rows).forEach(function (id) {
            var row = document.getElementById(id);
            var cell = row && row.querySelector("[data-status]");
            if (cell) showStatus(cell, data.rows[id]);
          });
          if (data.busy) setTimeout(pollStatus, 3000);
        })
        .catch(function () { setTimeout(pollStatus, 10000); });
    }
    if (form.hasAttribute("data-checking")) setTimeout(pollStatus, 2000);

    form.querySelectorAll("[data-follow-all]").forEach(function (all) {
      all.hidden = false;
      all.addEventListener("change", function () {
        var panel = all.closest("[data-follow-panel]");
        panel.querySelectorAll('input[name="follow"]').forEach(function (box) { box.checked = all.checked; });
      });
    });
    count();

    // on phones each row is a card: tapping it (not its menu, links or "+N more") ticks it
    var phone = window.matchMedia("(max-width: 700px)");
    form.addEventListener("click", function (e) {
      if (!phone.matches) return;
      var row = e.target.closest("tr.follow-row");
      if (!row || e.target.closest("input, select, a, button, label, details")) return;
      var box = row.querySelector('input[name="follow"]');
      if (!box) return;
      box.checked = !box.checked;
      box.dispatchEvent(new Event("change", { bubbles: true }));
    });

    form.addEventListener("click", function (e) {
      var tab = e.target.closest("[data-follow-tab]");
      if (!tab) return;
      e.preventDefault();
      showKind(tab.getAttribute("data-follow-tab"));
    });
    form.addEventListener("change", function () {
      count();
      note.textContent = "You have unsaved changes.";
      form.setAttribute("data-dirty", "");
      bar.changed();
    });
    form.addEventListener("reset", function () {
      setTimeout(function () {
        count(); note.textContent = first; form.removeAttribute("data-dirty"); bar.reset();
      }, 0);
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    var form = document.querySelector("[data-follow-form]");
    if (form) setUpFollow(form);
  });

  // ---- Problem banners: × hides one for this browser session, until the problem changes
  // (each banner's key changes with it). The board's refreshes redraw them, so hide again.
  var HIDDEN = "et_hidden_banners";
  function hiddenBanners() {
    try { return JSON.parse(sessionStorage.getItem(HIDDEN) || "[]"); } catch (e) { return []; }
  }
  function tidyBanners() {
    var hidden = hiddenBanners();
    document.querySelectorAll("[data-banner]").forEach(function (b) {
      b.hidden = hidden.indexOf(b.getAttribute("data-banner")) !== -1;
      var close = b.querySelector("[data-banner-close]");
      if (close) close.hidden = false;
    });
  }
  document.addEventListener("click", function (e) {
    var close = e.target.closest("[data-banner-close]");
    if (!close) return;
    var banner = close.closest("[data-banner]");
    var hidden = hiddenBanners();
    hidden.push(banner.getAttribute("data-banner"));
    try { sessionStorage.setItem(HIDDEN, JSON.stringify(hidden.slice(-20))); } catch (err) { /* private mode */ }
    banner.hidden = true;
  });
  document.addEventListener("DOMContentLoaded", tidyBanners);
  document.addEventListener("htmx:afterSettle", tidyBanners);
  document.addEventListener("htmx:oobAfterSwap", tidyBanners);

  // ---- Settings ----
  // Its fields are spread over the cards (form="settings-form"), so changes are noticed on
  // the page, not on the form element.
  document.addEventListener("DOMContentLoaded", function () {
    var form = document.querySelector("[data-settings-form]");
    var note = document.querySelector("[data-save-note]");
    if (!form || !note) return;
    var first = note.textContent;
    var bar = savebar(form);
    document.addEventListener("change", function (e) {
      if (e.target.form !== form) return;
      note.textContent = "You have unsaved changes.";
      bar.changed();
    });
    form.addEventListener("reset", function () {
      setTimeout(function () { note.textContent = first; bar.reset(); }, 0);
    });
  });
})();
