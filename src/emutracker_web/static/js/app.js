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
  });
})();
