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
      if (token)
        token.hidden = !(value === "bearer" || value === "header" || value === "query");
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

  function parseHttpUrl(value) {
    var raw = String(value || "").trim();
    if (!raw) return null;
    if (!/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(raw)) raw = "http://" + raw;
    try {
      var parsed = new URL(raw);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
      return parsed;
    } catch (e) {
      return null;
    }
  }

  function hostWithPort(parsed) {
    return parsed.hostname + (parsed.port ? ":" + parsed.port : "");
  }

  function pathWithQuery(parsed) {
    return parsed.pathname + parsed.search;
  }

  function initCameraUrlEditor() {
    var input = document.getElementById("camera_url");
    if (!input) return;
    var summary = document.getElementById("camera_url_summary");
    var scheme = document.getElementById("camera_url_scheme");
    var host = document.getElementById("camera_url_host");
    var path = document.getElementById("camera_url_path");

    function renderSummary() {
      if (!summary) return;
      var parsed = parseHttpUrl(input.value);
      summary.innerHTML = "";
      if (!parsed) {
        summary.textContent = input.value.trim()
          ? "Enter a valid http(s) URL."
          : "Enter the full still-image URL from the camera documentation.";
        return;
      }
      summary.appendChild(document.createTextNode("Requests: "));
      var code = document.createElement("code");
      code.textContent = parsed.toString();
      summary.appendChild(code);
    }

    function renderParts() {
      var parsed = parseHttpUrl(input.value);
      if (!parsed) return;
      if (scheme) scheme.value = parsed.protocol === "https:" ? "https" : "http";
      if (host) host.value = hostWithPort(parsed);
      if (path) path.value = pathWithQuery(parsed);
    }

    function updateFromParts() {
      var schemeValue = scheme && scheme.value === "https" ? "https" : "http";
      var hostValue = host ? host.value.trim() : "";
      if (!hostValue) return;
      var pathValue = path ? path.value.trim() : "/";
      if (!pathValue) pathValue = "/";
      if (pathValue.charAt(0) === "?") pathValue = "/" + pathValue;
      if (pathValue.charAt(0) !== "/") pathValue = "/" + pathValue;
      input.value = schemeValue + "://" + hostValue + pathValue;
      renderSummary();
    }

    if (scheme) scheme.addEventListener("change", updateFromParts);
    if (host) host.addEventListener("input", updateFromParts);
    if (path) path.addEventListener("input", updateFromParts);
    input.addEventListener("input", function () {
      renderSummary();
      renderParts();
    });
    input.addEventListener("blur", function () {
      var raw = input.value.trim();
      if (raw && !/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(raw)) {
        input.value = "http://" + raw;
      }
      renderSummary();
      renderParts();
    });
    renderSummary();
    renderParts();
  }

  function initCameraPreview() {
    var button = document.getElementById("camera_test_preview");
    if (!button) return;
    var form = button.closest("form");
    var input = document.getElementById("camera_url");
    var status = document.getElementById("camera_test_status");
    var result = document.getElementById("camera_test_result");
    var image = document.getElementById("camera_test_image");
    var meta = document.getElementById("camera_test_meta");
    if (!form || !status || !result || !image) return;

    var objectUrl = null;
    var controller = null;

    function clearResult() {
      image.removeAttribute("src");
      result.hidden = true;
      if (meta) meta.textContent = "";
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
        objectUrl = null;
      }
    }

    button.addEventListener("click", function () {
      clearResult();
      delete status.dataset.state;
      status.textContent = "Fetching snapshot…";
      button.disabled = true;
      result.setAttribute("aria-busy", "true");

      var data = new FormData(form);
      data.delete("fallback_image");
      var timeoutInput = form.querySelector('[name="timeout_seconds"]');
      var timeout = Math.min(30, Math.max(1, parseInt(timeoutInput && timeoutInput.value, 10) || 20));
      controller = new AbortController();
      var timer = window.setTimeout(function () {
        if (controller) controller.abort();
      }, timeout * 1000 + 5000);

      fetch(button.dataset.previewUrl, {
        method: "POST",
        body: data,
        credentials: "same-origin",
        headers: { "X-Requested-With": "fetch" },
        signal: controller.signal,
      })
        .then(function (response) {
          if (!response.ok) {
            if (response.status === 403) {
              throw new Error("Session expired — reload the page and sign in again.");
            }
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
            status.dataset.state = "ok";
            var ms = response.headers.get("X-WCM-Duration-Ms");
            var httpStatus = response.headers.get("X-WCM-Status");
            var bytes = parseInt(response.headers.get("X-WCM-Bytes") || "0", 10);
            status.textContent =
              "Test successful" +
              (httpStatus ? " · HTTP " + httpStatus : "") +
              (ms ? " · " + ms + " ms" : "");
            if (meta) {
              meta.textContent =
                (input ? input.value : "Snapshot") +
                (bytes ? " · " + (bytes / 1024).toFixed(1) + " KB" : "");
            }
          });
        })
        .catch(function (error) {
          status.dataset.state = "error";
          status.textContent =
            error && error.name === "AbortError"
              ? "Test timed out."
              : (error && error.message) || "Snapshot test failed.";
        })
        .finally(function () {
          window.clearTimeout(timer);
          controller = null;
          button.disabled = false;
          result.removeAttribute("aria-busy");
        });
    });

    window.addEventListener("pagehide", clearResult);
  }

  function initCameraPresets() {
    var vendor = document.getElementById("camera_vendor");
    var input = document.getElementById("camera_url");
    var resolution = document.getElementById("preset_resolution");
    var compression = document.getElementById("preset_compression");
    var resolutionWrap = document.getElementById("preset_resolution_wrap");
    var compressionWrap = document.getElementById("preset_compression_wrap");
    var note = document.getElementById("preset_note");
    var authHint = document.getElementById("preset_auth_hint");
    var authText = document.getElementById("preset_auth_text");
    var authApply = document.getElementById("preset_auth_apply");
    var auth = document.getElementById("auth_type");
    var conflict = document.getElementById("preset_conflict");
    var keep = document.getElementById("preset_keep");
    var replace = document.getElementById("preset_replace");
    if (
      !vendor ||
      !input ||
      !resolution ||
      !compression ||
      !resolutionWrap ||
      !compressionWrap ||
      !note ||
      !conflict ||
      !keep ||
      !replace
    )
      return;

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
        "Axis VAPIX: resolution and compression are per request. Higher compression means smaller/lower quality.",
      hikvision:
        "Hikvision ISAPI: optional resolution, which many devices ignore. JPEG quality is configured on the device.",
      reolink:
        "Reolink Snap: channel is 0-based. Resolution and quality follow the main stream.",
      dahua:
        "Dahua snapshot follows the configured snapshot format; no per-request size or quality.",
      amcrest:
        "Amcrest uses the Dahua CGI family: snapshot size/quality are device settings.",
      uniview:
        "Uniview LAPI: stream 0 = main, 1 = sub. Size/quality are device settings.",
    };
    var authHints = {
      axis: ["digest", "Axis usually uses Digest authentication."],
      hikvision: ["digest", "Hikvision usually uses Digest authentication."],
      reolink: ["basic", "Reolink usually uses Basic authentication."],
      dahua: ["digest", "Dahua usually uses Digest authentication."],
      amcrest: ["digest", "Amcrest usually uses Digest authentication."],
      uniview: ["digest", "Uniview usually uses Digest authentication."],
    };

    var selected = "";
    var lastGenerated = null;
    var pending = null;

    function capabilities(name) {
      if (name === "axis") return { resolution: true, compression: true };
      if (name === "hikvision") return { resolution: true, compression: false };
      return { resolution: false, compression: false };
    }

    function setOptions(name) {
      var caps = capabilities(name);
      resolutionWrap.hidden = !caps.resolution;
      compressionWrap.hidden = !caps.compression;
      if (authHint && authText && authApply) {
        if (name && authHints[name]) {
          authHint.hidden = false;
          authText.textContent = authHints[name][1];
          authApply.dataset.auth = authHints[name][0];
        } else {
          authHint.hidden = true;
        }
      }
    }

    function updateNote() {
      note.textContent = selected
        ? notes[selected]
        : "Choose a brand after entering a camera address.";
    }

    function buildPath(name) {
      var res = resolution.value;
      if (name === "axis") {
        var query = [];
        if (res !== "default") query.push("resolution=" + encodeURIComponent(res));
        query.push("compression=" + compressionValue());
        return "/axis-cgi/jpg/image.cgi?" + query.join("&");
      }
      if (name === "hikvision") {
        var hikQuery = [];
        if (res !== "default") {
          var size = res.split("x");
          hikQuery.push("videoResolutionWidth=" + size[0]);
          hikQuery.push("videoResolutionHeight=" + size[1]);
        }
        return (
          "/ISAPI/Streaming/channels/101/picture" +
          (hikQuery.length ? "?" + hikQuery.join("&") : "")
        );
      }
      if (name === "reolink") {
        return (
          "/cgi-bin/api.cgi?cmd=Snap&channel=0&rs=" +
          Math.random().toString(36).slice(2, 10)
        );
      }
      if (name === "dahua" || name === "amcrest") {
        return "/cgi-bin/snapshot.cgi?channel=1";
      }
      if (name === "uniview") {
        return "/LAPI/V1.0/Channels/1/Media/Video/Streams/0/Snapshot";
      }
      return "";
    }

    function compressionValue() {
      var value = parseInt(compression.value, 10);
      var clamped = isNaN(value) ? 25 : Math.max(0, Math.min(100, value));
      if (compression.value !== String(clamped)) {
        compression.value = String(clamped);
      }
      return String(clamped);
    }

    function applyPath(nextPath, name) {
      var parsed = parseHttpUrl(input.value);
      if (!parsed) return false;
      var queryAt = nextPath.indexOf("?");
      parsed.pathname = queryAt >= 0 ? nextPath.slice(0, queryAt) : nextPath;
      parsed.search = queryAt >= 0 ? nextPath.slice(queryAt) : "";
      input.value = parsed.toString();
      input.dispatchEvent(new Event("input", { bubbles: true }));
      selected = name;
      lastGenerated = pathWithQuery(parsed);
      vendor.value = name;
      conflict.hidden = true;
      pending = null;
      setOptions(name);
      updateNote();
      return true;
    }

    function requestApply(name) {
      var parsed = parseHttpUrl(input.value);
      if (!parsed || !parsed.hostname) {
        vendor.value = selected;
        setOptions(selected);
        updateNote();
        note.textContent = "Enter the camera address first, then choose a brand.";
        input.focus();
        return;
      }
      var nextPath = buildPath(name);
      var current = pathWithQuery(parsed);
      if (current && current !== "/" && current !== lastGenerated) {
        pending = { name: name, path: nextPath, previous: selected };
        conflict.hidden = false;
        return;
      }
      applyPath(nextPath, name);
    }

    function detectVendor(pathValue) {
      if (pathValue.indexOf("/axis-cgi/jpg/image.cgi") === 0) return "axis";
      if (pathValue.indexOf("/ISAPI/Streaming/channels/") === 0) return "hikvision";
      if (pathValue.indexOf("/cgi-bin/api.cgi") === 0) return "reolink";
      if (pathValue.indexOf("/cgi-bin/snapshot.cgi") === 0) return "dahua";
      if (pathValue.indexOf("/LAPI/") === 0) return "uniview";
      return "";
    }

    function hydrateFromUrl() {
      var parsed = parseHttpUrl(input.value);
      if (!parsed) return;
      var pathValue = pathWithQuery(parsed);
      var detected = detectVendor(pathValue);
      if (!detected) return;
      selected = detected;
      vendor.value = detected;
      lastGenerated = pathValue;
      setOptions(detected);
      updateNote();
      var params = parsed.searchParams;
      if (detected === "axis") {
        var axisRes = params.get("resolution");
        if (
          axisRes &&
          Array.from(resolution.options).some(function (option) {
            return option.value === axisRes;
          })
        ) {
          resolution.value = axisRes;
        }
        var axisCompression = params.get("compression");
        if (axisCompression !== null) compression.value = axisCompression;
      }
      if (detected === "hikvision") {
        var width = params.get("videoResolutionWidth");
        var height = params.get("videoResolutionHeight");
        if (width && height) {
          var candidate = width + "x" + height;
          if (
            Array.from(resolution.options).some(function (option) {
              return option.value === candidate;
            })
          ) {
            resolution.value = candidate;
          }
        }
      }
    }

    function refreshFromOptions() {
      if (!selected) return;
      var parsed = parseHttpUrl(input.value);
      if (!parsed) return;
      if (pathWithQuery(parsed) !== lastGenerated) {
        note.textContent =
          "Preset customized — changing resolution or compression no longer updates the URL.";
        return;
      }
      var nextPath = buildPath(selected);
      applyPath(nextPath, selected);
    }

    vendor.addEventListener("change", function () {
      var name = vendor.value;
      if (!name) {
        selected = "";
        lastGenerated = null;
        setOptions("");
        updateNote();
        return;
      }
      requestApply(name);
    });
    resolution.addEventListener("change", refreshFromOptions);
    compression.addEventListener("input", refreshFromOptions);
    keep.addEventListener("click", function () {
      if (!pending) return;
      vendor.value = pending.previous || "";
      selected = pending.previous || "";
      pending = null;
      conflict.hidden = true;
      setOptions(selected);
      updateNote();
    });
    replace.addEventListener("click", function () {
      if (!pending) return;
      var next = pending;
      pending = null;
      applyPath(next.path, next.name);
    });
    if (authApply && auth) {
      authApply.addEventListener("click", function () {
        auth.value = authApply.dataset.auth || "digest";
        auth.dispatchEvent(new Event("change"));
      });
    }
    setOptions("");
    updateNote();
    hydrateFromUrl();
  }

  function initScheduleEditor() {
    var interval = document.getElementById("interval_minutes");
    if (!interval) return;
    var offset = document.querySelector('[name="offset_seconds"]');
    var jitter = document.querySelector('[name="random_offset_seconds"]');
    var summary = document.getElementById("schedule_summary");
    var windowToggle = document.getElementById("active_window");
    var windowFields = document.getElementById("active_window_fields");
    var from = document.querySelector('[name="active_from"]');
    var until = document.querySelector('[name="active_until"]');

    function formatMinutes(value) {
      var minutes = parseFloat(value);
      if (isNaN(minutes)) return "—";
      var seconds = Math.round(minutes * 60);
      if (seconds < 60) return seconds + " s";
      var wholeMinutes = Math.floor(seconds / 60);
      var rest = seconds % 60;
      if (!rest) return wholeMinutes + " min";
      return wholeMinutes + " min " + rest + " s";
    }

    function renderSummary() {
      if (!summary) return;
      var text = "Captures every " + formatMinutes(interval.value);
      var offsetValue = offset ? parseInt(offset.value, 10) || 0 : 0;
      var jitterValue = jitter ? parseInt(jitter.value, 10) || 0 : 0;
      if (offsetValue) text += ", offset " + offsetValue + " s";
      if (jitterValue) text += ", random spread 0–" + jitterValue + " s";
      if (windowToggle && windowToggle.checked && from && until && from.value && until.value) {
        text += ", only between " + from.value + " and " + until.value;
      }
      summary.textContent = text + ".";
    }

    function syncWindow() {
      if (!windowFields || !windowToggle) return;
      windowFields.hidden = !windowToggle.checked;
      if (!windowToggle.checked) {
        if (from) from.value = "";
        if (until) until.value = "";
      }
      renderSummary();
    }

    document.querySelectorAll("[data-interval-minutes]").forEach(function (button) {
      button.addEventListener("click", function () {
        interval.value = button.dataset.intervalMinutes;
        interval.dispatchEvent(new Event("input", { bubbles: true }));
        renderSummary();
      });
    });
    interval.addEventListener("input", renderSummary);
    if (offset) offset.addEventListener("input", renderSummary);
    if (jitter) jitter.addEventListener("input", renderSummary);
    if (from) from.addEventListener("input", renderSummary);
    if (until) until.addEventListener("input", renderSummary);
    if (windowToggle) windowToggle.addEventListener("change", syncWindow);
    syncWindow();
  }

  function initDirtyForm() {
    var form = document.getElementById("camera_form");
    if (!form) return;
    var state = document.getElementById("dirty_state");
    var dirty = false;

    function markDirty() {
      if (dirty) return;
      dirty = true;
      if (state) state.textContent = "Unsaved changes";
    }

    form.addEventListener("input", markDirty);
    form.addEventListener("change", markDirty);
    form.addEventListener("submit", function () {
      dirty = false;
      if (state) state.textContent = "";
    });
    window.addEventListener("beforeunload", function (event) {
      if (!dirty) return;
      event.preventDefault();
      event.returnValue = "";
    });
  }

  function syncLinkToggles() {
    document.querySelectorAll("[data-link-toggle]").forEach(function (checkbox) {
      var target = document.getElementById(checkbox.dataset.linkToggle);
      if (!target) return;
      checkbox.setAttribute("aria-controls", checkbox.dataset.linkToggle);
      function sync() {
        target.hidden = !checkbox.checked;
        checkbox.setAttribute("aria-expanded", String(checkbox.checked));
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
    var alert = document.querySelector(".flash.error");
    if (!alert) return;
    alert.setAttribute("role", "alert");
    if (!alert.hasAttribute("tabindex")) alert.setAttribute("tabindex", "-1");
    alert.focus();
  }

  document.addEventListener("DOMContentLoaded", function () {
    initTheme();
    syncAuthFields();
    initCameraUrlEditor();
    initCameraPreview();
    initCameraPresets();
    initScheduleEditor();
    initDirtyForm();
    syncDestinationProtocol();
    syncDestinationAuth();
    syncLinkToggles();
    confirmForms();
    focusAlert();
  });
})();
