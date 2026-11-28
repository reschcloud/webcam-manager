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
  var resolved =
    pref === "light" || pref === "dark" ? pref : light ? "light" : "dark";
  document.documentElement.dataset.theme = resolved;
  document.documentElement.style.colorScheme = resolved;
})();
