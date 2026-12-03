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

  function initCameraPreview() {
    var button = document.getElementById("camera_test_preview");
    if (!button) return;
    var form = button.closest("form");
    var status = document.getElementById("camera_test_status");
    var result = document.getElementById("camera_test_result");
    var image = document.getElementById("camera_test_image");
    if (!form || !status || !result || !image) return;

    var objectUrl = null;

    button.addEventListener("click", function () {
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
        objectUrl = null;
      }
      image.removeAttribute("src");
      result.hidden = true;
      button.disabled = true;
      delete status.dataset.state;
      status.textContent = "Fetching snapshot…";

      var data = new FormData(form);
      data.delete("fallback_image");

      fetch(button.dataset.previewUrl, {
        method: "POST",
        body: data,
        credentials: "same-origin",
        headers: { "X-Requested-With": "fetch" },
      })
        .then(function (response) {
          if (!response.ok) {
            return response
              .json()
              .catch(function () {
                return { error: "HTTP " + response.status };
              })
              .then(function (payload) {
                throw new Error(payload.error || "HTTP " + response.status);
              });
          }
          return response.blob().then(function (blob) {
            objectUrl = URL.createObjectURL(blob);
            image.src = objectUrl;
            result.hidden = false;
            var ms = response.headers.get("X-WCM-Duration-Ms");
            var httpStatus = response.headers.get("X-WCM-Status");
            status.dataset.state = "ok";
            status.textContent =
              "OK" +
              (httpStatus ? " · HTTP " + httpStatus : "") +
              (ms ? " · " + ms + " ms" : "");
          });
        })
        .catch(function (error) {
          status.dataset.state = "error";
          status.textContent = error.message || "Snapshot test failed.";
        })
        .finally(function () {
          button.disabled = false;
        });
    });
  }

  function initCameraPresets() {
    var scheme = document.getElementById("camera_url_scheme");
    var host = document.getElementById("camera_url_host");
    var path = document.getElementById("camera_url_path");
    var preview = document.getElementById("camera_url_preview");
    var auth = document.getElementById("auth_type");
    var resolution = document.getElementById("preset_resolution");
    var compression = document.getElementById("preset_compression");
    var note = document.getElementById("preset_note");
    var buttons = document.querySelectorAll("[data-camera-preset]");
    if (
      !scheme ||
      !host ||
      !path ||
      !preview ||
      !auth ||
      !resolution ||
      !compression ||
      !buttons.length
    )
      return;

    var selected = null;
    var lastGenerated = null;
    var labels = {
      axis: "Axis",
      hikvision: "Hikvision",
      reolink: "Reolink",
      dahua: "Dahua",
      amcrest: "Amcrest",
      uniview: "Uniview",
    };
    var notes = {
      axis:
        "Axis VAPIX: resolution and compression are per request. Higher compression means smaller/lower quality. Digest over HTTP; Basic over HTTPS.",
      hikvision:
        "Hikvision ISAPI: optional width/height, which many devices ignore. JPEG quality is configured on the device. Digest auth.",
      reolink:
        "Reolink Snap: channel is 0-based. Resolution and quality follow the main stream; they are not URL parameters. Basic auth works on most firmware.",
      dahua:
        "Dahua snapshot follows the configured snapshot/main format; no per-request size or quality. Digest auth.",
      amcrest:
        "Amcrest uses the Dahua CGI family: snapshot size/quality are device settings. Digest auth.",
      uniview:
        "Uniview LAPI: stream 0 = main, 1 = sub. Size/quality are device settings. Digest auth.",
    };

    function target() {
      return {
        scheme: scheme.value === "https" ? "https" : "http",
        host: host.value.trim() || "CAMERA-IP",
      };
    }

    function normalizedPath() {
      var value = path.value.trim();
      if (!value) return "/";
      if (value.charAt(0) === "?") return "/" + value;
      if (value.charAt(0) !== "/") return "/" + value;
      return value;
    }

    function updatePreview() {
      if (!host.value.trim()) {
        preview.value = "";
        return;
      }
      var base = target();
      preview.value = base.scheme + "://" + base.host + normalizedPath();
    }

    function compressionValue() {
      var value = parseInt(compression.value, 10);
      var clamped = isNaN(value) ? 25 : Math.max(0, Math.min(100, value));
      if (compression.value !== String(clamped)) {
        compression.value = String(clamped);
      }
      return String(clamped);
    }

    function buildPath(preset) {
      var res = resolution.value;
      if (preset === "axis") {
        var query = [];
        if (res !== "default") query.push("resolution=" + encodeURIComponent(res));
        query.push("compression=" + compressionValue());
        return "/axis-cgi/jpg/image.cgi?" + query.join("&");
      }
      if (preset === "hikvision") {
        var query = [];
        if (res !== "default") {
          var size = res.split("x");
          query.push("videoResolutionWidth=" + size[0]);
          query.push("videoResolutionHeight=" + size[1]);
        }
        return (
          "/ISAPI/Streaming/channels/101/picture" +
          (query.length ? "?" + query.join("&") : "")
        );
      }
      if (preset === "reolink") {
        return (
          "/cgi-bin/api.cgi?cmd=Snap&channel=0&rs=" +
          Math.random().toString(36).slice(2, 10)
        );
      }
      if (preset === "dahua" || preset === "amcrest") {
        return "/cgi-bin/snapshot.cgi?channel=1";
      }
      if (preset === "uniview") {
        return "/LAPI/V1.0/Channels/1/Media/Video/Streams/0/Snapshot";
      }
      return "";
    }

    function updateControls() {
      if (note) note.textContent = selected ? notes[selected] : notes.axis;
      resolution.disabled =
        selected !== null && selected !== "axis" && selected !== "hikvision";
      compression.disabled = selected !== null && selected !== "axis";
    }

    function apply(preset, button) {
      var next = buildPath(preset);
      var current = path.value.trim();
      if (
        current &&
        current !== "/" &&
        current !== lastGenerated &&
        !window.confirm(
          "Replace the current camera path and parameters with the " +
            labels[preset] +
            " example?"
        )
      ) {
        return;
      }
      selected = preset;
      lastGenerated = next;
      if (!host.value.trim()) host.value = "CAMERA-IP";
      path.value = next;
      updatePreview();
      auth.value = button.dataset.auth || "digest";
      auth.dispatchEvent(new Event("change"));
      updateControls();
      if (host.value === "CAMERA-IP") {
        host.focus();
        host.setSelectionRange(0, host.value.length);
      } else {
        path.focus();
      }
    }

    function refreshGenerated() {
      updateControls();
      if (selected && path.value === lastGenerated) {
        lastGenerated = buildPath(selected);
        path.value = lastGenerated;
      }
      updatePreview();
    }

    buttons.forEach(function (button) {
      button.addEventListener("click", function () {
        apply(button.dataset.cameraPreset, button);
      });
    });
    resolution.addEventListener("change", refreshGenerated);
    compression.addEventListener("input", refreshGenerated);
    scheme.addEventListener("change", updatePreview);
    host.addEventListener("input", updatePreview);
    path.addEventListener("input", updatePreview);
    updateControls();
    updatePreview();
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
    initCameraPreview();
    initCameraPresets();
    syncDestinationProtocol();
    syncDestinationAuth();
    syncLinkToggles();
    confirmForms();
    focusAlert();
  });
})();
