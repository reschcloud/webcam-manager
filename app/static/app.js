(function () {
  "use strict";

  var THEME_KEY = "webcam-manager.theme";
  var THEMES = ["system", "light", "dark"];
  var memoryTheme = null;
  var lightQuery = window.matchMedia
    ? window.matchMedia("(prefers-color-scheme: light)")
    : null;

  function themePreference() {
    if (memoryTheme !== null) return memoryTheme;
    var value = null;
    try {
      value = window.localStorage.getItem(THEME_KEY);
    } catch (e) {
      /* storage blocked */
    }
    return THEMES.indexOf(value) >= 0 ? value : "system";
  }

  function applyTheme() {
    var pref = themePreference();
    var resolved =
      pref === "system" ? (lightQuery && lightQuery.matches ? "light" : "dark") : pref;
    document.documentElement.dataset.theme = resolved;
    document.documentElement.style.colorScheme = resolved;

    document
      .querySelectorAll("#themeSeg [data-theme-pref]")
      .forEach(function (button) {
        button.setAttribute(
          "aria-pressed",
          String(button.dataset.themePref === pref)
        );
      });
  }

  function setTheme(pref) {
    memoryTheme = THEMES.indexOf(pref) >= 0 ? pref : "system";
    try {
      window.localStorage.setItem(THEME_KEY, memoryTheme);
    } catch (e) {
      /* storage blocked: keep the in-memory preference for this page */
    }
    applyTheme();
  }

  function syncAuthFields() {
    var select = document.getElementById("auth_type");
    if (!select) return;
    var basic = document.getElementById("auth-basic");
    var token = document.getElementById("auth-token");
    var paramWrap = document.getElementById("auth-param-wrap");
    var paramLabel = document.getElementById("auth-param-label");
    var paramInput = document.getElementById("auth_param_name");

    function sync() {
      var value = select.value;
      if (basic) basic.hidden = !(value === "basic" || value === "digest");
      if (token) token.hidden = !(value === "bearer" || value === "header" || value === "query");
      if (paramWrap) paramWrap.hidden = value === "bearer" || value === "none";
      if (paramLabel) {
        paramLabel.textContent = value === "header" ? "Header name" : "Query parameter";
      }
      if (paramInput) {
        paramInput.placeholder = value === "header" ? "X-Api-Key" : "token";
      }
    }
    select.addEventListener("change", sync);
    sync();
  }

  function syncDestinationAuth() {
    var select = document.getElementById("dest_auth_type");
    if (!select) return;
    var password = document.getElementById("dest-password");
    var key = document.getElementById("dest-key");

    function sync() {
      var value = select.value;
      if (password) password.hidden = value !== "password";
      if (key) key.hidden = value !== "key";
    }
    select.addEventListener("change", sync);
    sync();
  }

  function syncDestinationProtocol() {
    var protocol = document.getElementById("dest_protocol");
    if (!protocol) return;
    var ftpsMode = document.getElementById("dest_ftps_mode");
    var auth = document.getElementById("dest_auth_type");
    var port = document.getElementById("dest_port");
    var ftpsWrap = document.getElementById("dest-ftps-mode-wrap");
    var knownDefaults = { 21: true, 22: true, 990: true };

    function defaultPort() {
      if (protocol.value !== "ftps") return 22;
      return ftpsMode && ftpsMode.value === "implicit" ? 990 : 21;
    }

    function sync() {
      if (ftpsWrap) ftpsWrap.hidden = protocol.value !== "ftps";
      if (auth) {
        Array.from(auth.options).forEach(function (option) {
          option.disabled = protocol.value === "ftps" && option.value === "key";
        });
        if (protocol.value === "ftps" && auth.value !== "password") {
          auth.value = "password";
          syncDestinationAuth();
        }
      }
      if (port && !port.dataset.touched) {
        var current = parseInt(port.value, 10);
        if (isNaN(current) || knownDefaults[current]) {
          port.value = String(defaultPort());
        }
      }
    }

    protocol.addEventListener("change", sync);
    if (ftpsMode) ftpsMode.addEventListener("change", sync);
    if (port) {
      port.addEventListener("input", function () {
        port.dataset.touched = "1";
      });
    }
    sync();
  }

  function syncLinkToggles() {
    document.querySelectorAll("[data-link-toggle]").forEach(function (checkbox) {
      var target = document.getElementById(checkbox.dataset.linkToggle);
      if (!target) return;
      function sync() {
        target.hidden = !checkbox.checked;
      }
      checkbox.addEventListener("change", sync);
      sync();
    });
  }

  function confirmForms() {
    document.querySelectorAll("form[data-confirm]").forEach(function (form) {
      form.addEventListener("submit", function (event) {
        if (!window.confirm(form.dataset.confirm)) {
          event.preventDefault();
        }
      });
    });
  }

  function focusAlert() {
    var alert = document.querySelector(".flash.error, .flash.warn");
    if (!alert) return;
    alert.setAttribute("role", "alert");
    if (!alert.hasAttribute("tabindex")) alert.setAttribute("tabindex", "-1");
    alert.focus();
  }

  function initTheme() {
    applyTheme();
    document
      .querySelectorAll("#themeSeg [data-theme-pref]")
      .forEach(function (button) {
        button.addEventListener("click", function () {
          setTheme(button.dataset.themePref);
        });
      });
    if (lightQuery) {
      lightQuery.addEventListener("change", function () {
        if (themePreference() === "system") applyTheme();
      });
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    initTheme();
    syncAuthFields();
    syncDestinationProtocol();
    syncDestinationAuth();
    syncLinkToggles();
    confirmForms();
    focusAlert();
  });
})();
