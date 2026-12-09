// SPDX-FileCopyrightText: 2026 Michael Resch
// SPDX-License-Identifier: EUPL-1.2

/*
 * Theme before the first paint: saved choice, otherwise the system setting.
 * Loaded synchronously in <head> and kept separate so the CSP can stay strict.
 */
(function () {
  "use strict";

  var STORE_KEY = "webcam-manager.theme";
  var pref = null;
  try {
    pref = window.localStorage.getItem(STORE_KEY);
  } catch (e) {
    /* storage blocked */
  }
  var light = window.matchMedia
    ? window.matchMedia("(prefers-color-scheme: light)").matches
    : false;
  // auto | light | dark; "system" is the name used up to 0.6 and means auto.
  var resolved =
    pref === "light" || pref === "dark" ? pref : light ? "light" : "dark";
  document.documentElement.dataset.theme = resolved;
  document.documentElement.style.colorScheme = resolved;
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", resolved === "light" ? "#eceef1" : "#111214");
})();
