// SPDX-FileCopyrightText: 2026 Michael Resch
// SPDX-License-Identifier: EUPL-1.2

(function () {
  "use strict";

  // Texts in the page language: base.html puts them into #i18n-data (see app/i18n.py).
  var I18N = (function () {
    var node = document.getElementById("i18n-data");
    try {
      return node ? JSON.parse(node.textContent) : {};
    } catch (e) {
      return {};
    }
  })();
  function t(message, params) {
    var text = Object.prototype.hasOwnProperty.call(I18N, message) ? I18N[message] : message;
    if (params) {
      Object.keys(params).forEach(function (key) {
        text = text.split("{" + key + "}").join(String(params[key]));
      });
    }
    return text;
  }

  var THEME_KEY = "webcam-manager.theme";
  var THEMES = ["auto", "light", "dark"];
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
    return THEMES.indexOf(value) >= 0 ? value : "auto"; // also the old value "system"
  }

  function applyTheme() {
    var pref = themePreference();
    var resolved =
      pref === "auto" ? (lightQuery && lightQuery.matches ? "light" : "dark") : pref;
    document.documentElement.dataset.theme = resolved;
    document.documentElement.style.colorScheme = resolved;
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", resolved === "light" ? "#eceef1" : "#111214");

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
    memoryTheme = THEMES.indexOf(pref) >= 0 ? pref : "auto";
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
        if (themePreference() === "auto") applyTheme();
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
        paramLabel.textContent = value === "header" ? t("Header name") : t("Query parameter");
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

    var form = document.getElementById("destination_form");
    var uploadMode = document.getElementById("dest_upload_mode");
    var minutes = form ? form.querySelector("input[name=upload_interval_minutes]") : null;
    if (uploadMode) {
      uploadMode.addEventListener("change", function (event) {
        if (event.isTrusted) uploadMode.dataset.touched = "1";
      });
    }

    function isMessage() {
      return protocol.value === "email" || protocol.value === "telegram";
    }

    function sync() {
      if (ftpsWrap) ftpsWrap.hidden = protocol.value !== "ftps";
      // A new email or Telegram destination sends one time each hour, if the user does not
      // change it. Thus, a camera with a capture each minute does not fill the inbox.
      if (form && form.dataset.new && isMessage() && uploadMode && !uploadMode.dataset.touched) {
        uploadMode.value = "interval";
        if (minutes) minutes.value = "60";
        uploadMode.dispatchEvent(new Event("change"));
      }
      document.querySelectorAll("[data-only-protocol]").forEach(function (block) {
        var wanted = block.dataset.onlyProtocol.split(" ");
        block.hidden = wanted.indexOf(protocol.value) === -1;
      });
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

  function normalizedPath(value) {
    var path = String(value || "").trim();
    if (!path) return "/";
    if (path.charAt(0) === "?") return "/" + path;
    if (path.charAt(0) !== "/") return "/" + path;
    return path;
  }

  function formBaseScheme() {
    var select = document.getElementById("camera_base_scheme");
    return select && select.value === "https" ? "https" : "http";
  }

  function formBaseHost() {
    var input = document.getElementById("camera_base_host");
    return input ? input.value.trim() : "";
  }

  function variantUrlFromForm(slot) {
    var host = formBaseHost();
    if (!host) return "";
    var path = document.getElementById("variant_" + slot + "_path");
    return formBaseScheme() + "://" + host + normalizedPath(path && path.value);
  }

  function updateVariantSummary(slot) {
    var summary = document.getElementById("variant_" + slot + "_summary");
    if (!summary) return;
    var url = variantUrlFromForm(slot);
    summary.innerHTML = "";
    if (!url) {
      summary.textContent = t("Enter IP / domain above.");
      return;
    }
    var code = document.createElement("code");
    code.textContent = url;
    summary.appendChild(code);
  }

  function updateCameraBaseSummary() {
    for (var slot = 1; slot <= 3; slot += 1) updateVariantSummary(slot);
    // The certificate option is only for HTTPS cameras.
    var verify = document.getElementById("verify_tls_row");
    if (verify) verify.hidden = formBaseScheme() !== "https";
  }

  function initCameraAddress() {
    var scheme = document.getElementById("camera_base_scheme");
    var host = document.getElementById("camera_base_host");
    if (!scheme || !host) return;
    scheme.addEventListener("change", updateCameraBaseSummary);
    host.addEventListener("input", updateCameraBaseSummary);
    for (var slot = 1; slot <= 3; slot += 1) {
      var path = document.getElementById("variant_" + slot + "_path");
      if (path) {
        path.addEventListener("input", (function (index) {
          return function () {
            updateVariantSummary(index);
          };
        })(slot));
      }
    }
    updateCameraBaseSummary();
  }

  function initVariantPreview(button) {
    var form = button.closest("form");
    var match = /^variant_(\d+)_test$/.exec(button.id);
    var slot = match ? parseInt(match[1], 10) : 0;
    var status = document.getElementById(button.dataset.status);
    var result = document.getElementById(button.dataset.result);
    if (!form || !slot || !status || !result) return;
    var image = document.getElementById(result.id.replace(/_result$/, "_image"));
    var meta = document.getElementById(result.id.replace(/_result$/, "_meta"));
    var objectUrl = null;
    var controller = null;

    function clearResult() {
      if (image) image.removeAttribute("src");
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
      var url = variantUrlFromForm(slot);
      if (!url) {
        status.dataset.state = "error";
        status.textContent = t("Enter the camera address and a path for this set first.");
        return;
      }
      status.textContent = t("Fetching snapshot…");
      button.disabled = true;
      result.setAttribute("aria-busy", "true");

      var data = new FormData(form);
      data.delete("fallback_image");
      data.set("url", url);
      var timeoutInput = form.querySelector('[name="timeout_seconds"]');
      var timeout = Math.min(
        30,
        Math.max(1, parseInt(timeoutInput && timeoutInput.value, 10) || 20)
      );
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
          if (response.redirected || response.status === 401) {
            throw new Error(t("Your session has expired. Reload the page and sign in again."));
          }
          if (!response.ok) {
            if (response.status === 403) {
              throw new Error(t("The page is out of date. Reload it and try again."));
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
          var type = response.headers.get("Content-Type") || "";
          if (type.indexOf("image/") !== 0) {
            throw new Error(t("The server did not return an image. Reload the page and try again."));
          }
          return response.blob().then(function (blob) {
            objectUrl = URL.createObjectURL(blob);
            if (image) image.src = objectUrl;
            result.hidden = false;
            status.dataset.state = "ok";
            var ms = response.headers.get("X-WCM-Duration-Ms");
            var httpStatus = response.headers.get("X-WCM-Status");
            var bytes = parseInt(response.headers.get("X-WCM-Bytes") || "0", 10);
            status.textContent =
              t("Test successful") +
              (httpStatus ? " · HTTP " + httpStatus : "") +
              (ms ? " · " + ms + " ms" : "");
            if (meta) {
              meta.textContent =
                url +
                (bytes ? " · " + (bytes / 1024).toFixed(1) + " KB" : "");
            }
          });
        })
        .catch(function (error) {
          status.dataset.state = "error";
          status.textContent =
            error && error.name === "AbortError"
              ? t("Test timed out.")
              : (error && error.message) || t("Snapshot test failed.");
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

  function initVariantEnabled(slot) {
    var checkbox = document.getElementById("variant_" + slot + "_enabled");
    if (!checkbox) return;
    var fields = ["name", "interval_minutes"];
    function sync() {
      fields.forEach(function (field) {
        var input = document.querySelector(
          '[name="variant_' + slot + "_" + field + '"]'
        );
        if (input) input.required = checkbox.checked;
      });
    }
    checkbox.addEventListener("change", sync);
    sync();
  }

  function initVariantSchedule(slot) {
    var interval = document.getElementById("variant_" + slot + "_interval_minutes");
    if (!interval) return;
    var jitter = document.querySelector('[name="variant_' + slot + '_random_offset_seconds"]');
    var summary = document.getElementById("variant_" + slot + "_schedule_summary");
    var windowToggle = document.getElementById("variant_" + slot + "_active_window");
    var windowFields = document.getElementById("variant_" + slot + "_active_fields");
    var from = document.querySelector('[name="variant_' + slot + '_active_from"]');
    var until = document.querySelector('[name="variant_' + slot + '_active_until"]');
    var nameInput = document.querySelector('[name="variant_' + slot + '_name"]');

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
      var label = nameInput && nameInput.value.trim() ? nameInput.value.trim() : t("Set {n}", { n: slot });
      var text = t("{name} captures every {interval}", {
        name: label,
        interval: formatMinutes(interval.value),
      });
      var jitterValue = jitter ? parseInt(jitter.value, 10) || 0 : 0;
      if (jitterValue) text += t(", random spread 0–{seconds} s", { seconds: jitterValue });
      if (windowToggle && windowToggle.checked && from && until && from.value && until.value) {
        text += t(", only between {from} and {until}", { from: from.value, until: until.value });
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

    document
      .querySelectorAll('[data-variant-interval="' + slot + '"]')
      .forEach(function (button) {
        button.addEventListener("click", function () {
          interval.value = button.dataset.intervalMinutes;
          interval.dispatchEvent(new Event("input", { bubbles: true }));
          renderSummary();
        });
      });
    interval.addEventListener("input", renderSummary);
    if (jitter) jitter.addEventListener("input", renderSummary);
    if (from) from.addEventListener("input", renderSummary);
    if (until) until.addEventListener("input", renderSummary);
    if (nameInput) nameInput.addEventListener("input", renderSummary);
    if (windowToggle) windowToggle.addEventListener("change", syncWindow);
    syncWindow();
  }

  function initVariantPresets(slot) {
    var vendor = document.getElementById("variant_" + slot + "_vendor");
    var path = document.getElementById("variant_" + slot + "_path");
    var resolution = document.getElementById("variant_" + slot + "_resolution");
    var compression = document.getElementById("variant_" + slot + "_compression");
    var resolutionWrap = document.getElementById("variant_" + slot + "_resolution_wrap");
    var compressionWrap = document.getElementById("variant_" + slot + "_compression_wrap");
    var note = document.getElementById("variant_" + slot + "_preset_note");
    var conflict = document.getElementById("variant_" + slot + "_preset_conflict");
    if (
      !vendor ||
      !path ||
      !resolution ||
      !compression ||
      !resolutionWrap ||
      !compressionWrap ||
      !note ||
      !conflict
    )
      return;

    var notes = {
      axis:
        t("Axis VAPIX: resolution and compression are per request. Higher compression means smaller/lower quality."),
      hikvision:
        t("Hikvision ISAPI: optional resolution, which many devices ignore. JPEG quality is configured on the device."),
      reolink:
        t("Reolink Snap: channel is 0-based. Resolution and quality follow the main stream."),
      dahua:
        t("Dahua snapshot follows the configured snapshot format; no per-request size or quality."),
      amcrest:
        t("Amcrest uses the Dahua CGI family: snapshot size/quality are device settings."),
      uniview:
        t("Uniview LAPI: stream 0 = main, 1 = sub. Size/quality are device settings."),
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
    }

    function updateNote() {
      note.textContent = selected
        ? notes[selected]
        : t("Choose a brand to fill this set's path and parameters.");
    }

    function compressionValue() {
      var value = parseInt(compression.value, 10);
      var clamped = isNaN(value) ? 25 : Math.max(0, Math.min(100, value));
      if (compression.value !== String(clamped)) {
        compression.value = String(clamped);
      }
      return String(clamped);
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

    function applyPath(nextPath, name) {
      path.value = nextPath;
      path.dispatchEvent(new Event("input", { bubbles: true }));
      selected = name;
      lastGenerated = normalizedPath(nextPath);
      vendor.value = name;
      conflict.hidden = true;
      pending = null;
      setOptions(name);
      updateNote();
      updateVariantSummary(slot);
    }

    function requestApply(name) {
      var nextPath = buildPath(name);
      var current = normalizedPath(path.value);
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
      var pathValue = normalizedPath(path.value);
      var detected = detectVendor(pathValue);
      if (!detected) return;
      selected = detected;
      vendor.value = detected;
      lastGenerated = pathValue;
      setOptions(detected);
      updateNote();
      try {
        var params = new URL(pathValue, "http://camera.invalid").searchParams;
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
      } catch (e) {
        /* path is not parseable yet */
      }
    }

    function refreshFromOptions() {
      if (!selected) return;
      if (normalizedPath(path.value) !== lastGenerated) {
        note.textContent =
          t("Preset customized — changing resolution or compression no longer updates the path.");
        return;
      }
      applyPath(buildPath(selected), selected);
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

    document
      .querySelectorAll('[data-variant="' + slot + '"][data-preset-action]')
      .forEach(function (button) {
        button.addEventListener("click", function () {
          if (button.dataset.presetAction === "keep") {
            if (!pending) return;
            vendor.value = pending.previous || "";
            selected = pending.previous || "";
            pending = null;
            conflict.hidden = true;
            setOptions(selected);
            updateNote();
            return;
          }
          if (!pending) return;
          var next = pending;
          pending = null;
          applyPath(next.path, next.name);
        });
      });
    setOptions("");
    updateNote();
    hydrateFromUrl();
  }

  function initRemotePreviews() {
    var form = document.getElementById("camera_form");
    if (!form) return;
    var endpoint = form.dataset.linkPreviewUrl;
    if (!endpoint) return;
    var containers = Array.from(document.querySelectorAll("dl[data-preview-kind]"));
    if (!containers.length) return;
    var timer = null;
    var controller = null;

    function render(data) {
      if (data && data.error) {
        containers.forEach(function (container) {
          container.innerHTML = "";
          var message = document.createElement("span");
          message.className = "error-text";
          message.textContent = t("Preview unavailable: {error}", { error: data.error });
          container.appendChild(message);
        });
        return;
      }
      var destinations = (data && data.destinations) || {};
      containers.forEach(function (container) {
        var kind = container.dataset.previewKind;
        var rows = destinations[container.dataset.destination] || [];
        container.innerHTML = "";
        rows.forEach(function (row) {
          if (rows.length > 1) {
            var term = document.createElement("dt");
            term.textContent = row.variant;
            container.appendChild(term);
          }
          var detail = document.createElement("dd");
          if (row.error) {
            var error = document.createElement("span");
            error.className = "error-text";
            error.textContent = row.error;
            detail.appendChild(error);
          } else {
            var code = document.createElement("code");
            code.textContent = row[kind] || "";
            detail.appendChild(code);
          }
          container.appendChild(detail);
        });
      });
    }

    function refresh() {
      if (controller) controller.abort();
      controller = new AbortController();
      var data = new FormData(form);
      data.delete("fallback_image");
      containers.forEach(function (container) {
        container.setAttribute("aria-busy", "true");
      });
      fetch(endpoint, {
        method: "POST",
        body: data,
        credentials: "same-origin",
        headers: { "X-Requested-With": "fetch" },
        signal: controller.signal,
      })
        .then(function (response) {
          if (response.redirected || response.status === 401) {
            throw new Error(t("Your session has expired. Reload the page and sign in again."));
          }
          return response.json().then(function (payload) {
            if (!response.ok) {
              throw new Error(payload.error || "HTTP " + response.status);
            }
            return payload;
          });
        })
        .then(render)
        .catch(function (error) {
          if (error && error.name === "AbortError") return;
          containers.forEach(function (container) {
            container.innerHTML = "";
            var message = document.createElement("span");
            message.className = "error-text";
            message.textContent =
              t("Preview unavailable: {error}", {
                error: error.message || t("could not render remote paths"),
              });
            container.appendChild(message);
          });
        })
        .finally(function () {
          containers.forEach(function (container) {
            container.removeAttribute("aria-busy");
          });
          controller = null;
        });
    }

    function schedule() {
      window.clearTimeout(timer);
      timer = window.setTimeout(refresh, 300);
    }

    form.addEventListener("input", schedule);
    form.addEventListener("change", schedule);
  }

  function initDirtyForm() {
    var form = document.getElementById("camera_form");
    if (!form) return;
    var state = document.getElementById("dirty_state");
    var dirty = false;
    // After a failed save, the form contains data that is not saved.
    if (form.dataset.dirty === "1") {
      dirty = true;
      if (state) state.textContent = t("Unsaved changes");
    }

    function markDirty() {
      if (dirty) return;
      dirty = true;
      if (state) state.textContent = t("Unsaved changes");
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
          event.stopImmediatePropagation();
          return;
        }
        // Tell the server that the user confirmed. Without JavaScript, the server shows its own
        // confirmation page.
        var confirmed = form.querySelector('input[name="confirmed"]');
        if (confirmed) confirmed.value = "1";
      });
    });
  }

  function syncUploadMode() {
    var mode = document.getElementById("dest_upload_mode");
    var wrap = document.getElementById("dest-interval-wrap");
    var schedule = document.getElementById("dest-schedule-wrap");
    var image = document.getElementById("dest-message-image-wrap");
    if (!mode || !wrap) return;
    function sync() {
      wrap.hidden = mode.value !== "interval";
      if (schedule) schedule.hidden = mode.value !== "schedule";
      if (image) image.hidden = mode.value === "immediate";
    }
    mode.addEventListener("change", sync);
    sync();
  }

  // Dashboard: load the content again each N seconds while the tab is visible. Images with the
  // same URL stay. Thus, nothing flickers and the browser does not download the same previews
  // again.
  // Lightbox on the dashboard: a larger view of the newest image of each camera, with the
  // camera name and buttons, arrow keys or a swipe to go to the previous or next camera.
  // The buttons are found again at each step because the auto refresh replaces them.
  function initLightbox() {
    var dialog = document.getElementById("lightbox");
    if (!dialog || typeof dialog.showModal !== "function") return;
    var img = dialog.querySelector(".lightbox-img");
    var title = dialog.querySelector(".lightbox-title");
    var meta = dialog.querySelector(".lightbox-meta");
    var count = dialog.querySelector(".lightbox-count");
    var navButtons = dialog.querySelectorAll("[data-lightbox-step]");
    var currentId = null;
    var opener = null;

    function items() {
      return Array.prototype.slice.call(document.querySelectorAll("[data-lightbox-src]"));
    }

    function show(button) {
      var list = items();
      var index = list.indexOf(button);
      currentId = button.dataset.cameraId;
      if (img.getAttribute("src") !== button.dataset.lightboxSrc) {
        img.setAttribute("src", button.dataset.lightboxSrc);
      }
      img.alt = button.dataset.lightboxTitle;
      title.textContent = button.dataset.lightboxTitle;
      meta.textContent = button.dataset.lightboxMeta || "";
      count.textContent = list.length > 1 ? index + 1 + " / " + list.length : "";
      navButtons.forEach(function (nav) {
        nav.hidden = list.length < 2;
      });
    }

    function current() {
      return items().filter(function (button) {
        return button.dataset.cameraId === currentId;
      })[0];
    }

    function step(delta) {
      var list = items();
      if (!list.length) return;
      var index = list.indexOf(current());
      if (index < 0) index = 0;
      show(list[(index + delta + list.length) % list.length]);
    }

    document.addEventListener("click", function (event) {
      var button = event.target.closest && event.target.closest("[data-lightbox-src]");
      if (!button) return;
      event.preventDefault();
      opener = button;
      show(button);
      dialog.showModal();
    });

    dialog.addEventListener("click", function (event) {
      var nav = event.target.closest("[data-lightbox-step]");
      if (nav) {
        step(parseInt(nav.dataset.lightboxStep, 10));
      } else if (event.target.closest("[data-lightbox-close]") || event.target === dialog) {
        dialog.close();
      }
    });

    dialog.addEventListener("keydown", function (event) {
      if (event.key === "ArrowLeft") {
        event.preventDefault();
        step(-1);
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        step(1);
      }
    });

    var touchX = null;
    var touchY = null;
    dialog.addEventListener(
      "touchstart",
      function (event) {
        if (event.touches.length !== 1) return;
        touchX = event.touches[0].clientX;
        touchY = event.touches[0].clientY;
      },
      { passive: true }
    );
    dialog.addEventListener("touchend", function (event) {
      if (touchX === null) return;
      var dx = event.changedTouches[0].clientX - touchX;
      var dy = event.changedTouches[0].clientY - touchY;
      touchX = null;
      if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy)) step(dx < 0 ? 1 : -1);
    });

    dialog.addEventListener("close", function () {
      // Return the focus to the camera, also if the refresh replaced its button.
      var target = current() || opener;
      currentId = null;
      if (target && document.contains(target)) target.focus();
    });

    // The auto refresh brings newer images: show the newest one of the open camera.
    document.addEventListener("wcm:refreshed", function () {
      if (!dialog.open) return;
      var button = current();
      if (button) show(button);
    });
  }

  function initAutoRefresh() {
    var root = document.querySelector("[data-auto-refresh]");
    if (!root || !window.fetch || !window.DOMParser) return;
    var seconds = Math.max(10, parseInt(root.dataset.autoRefresh, 10) || 30);
    var timer = null;
    var busy = false;
    var stopped = false;
    var failures = 0;
    var note = document.createElement("p");
    note.className = "flash warn";
    note.setAttribute("role", "status");
    note.hidden = true;
    root.parentNode.insertBefore(note, root);

    function schedule() {
      if (timer) window.clearTimeout(timer);
      // After errors, wait longer each time, up to 10 minutes.
      var wait = Math.min(seconds * Math.pow(2, Math.min(failures, 6)), 600);
      timer = stopped || document.hidden ? null : window.setTimeout(refresh, wait * 1000);
    }

    function failed() {
      failures += 1;
      // One lost request is normal, for example after the computer wakes up.
      if (failures < 2) return;
      note.textContent = t("This page is not current: the server does not answer. The page tries again.");
      note.hidden = false;
    }

    // The refresh replaces all elements: find the one that had the focus in the new content.
    function focusKey(element) {
      if (element.id) return "#" + element.id;
      var link = element.dataset.cameraId || (element.getAttribute("href") || "").split("?")[0];
      return [element.tagName, element.className, link].join("|");
    }

    function replaceContent(nodes) {
      var active = document.activeElement;
      var key = active && active !== root && root.contains(active) ? focusKey(active) : null;
      root.replaceChildren.apply(root, nodes);
      if (key === null) return;
      var target = Array.from(root.querySelectorAll("a[href], button, summary, [tabindex]")).find(
        function (element) {
          return focusKey(element) === key;
        }
      );
      if (target) target.focus({ preventScroll: true });
    }

    function refresh() {
      if (busy || stopped || document.hidden) return;
      busy = true;
      fetch(window.location.href, { credentials: "same-origin", cache: "no-store" })
        .then(function (response) {
          if (response.redirected) {
            // The page needs a sign-in now. More requests do not help.
            stopped = true;
            note.textContent = t("Your session has expired. Reload the page and sign in again.");
            note.hidden = false;
            return null;
          }
          if (!response.ok) {
            // For example, a restart or an update of the server: keep the page, try again.
            failed();
            return null;
          }
          return response.text();
        })
        .then(function (html) {
          if (!html) return;
          var fresh = new DOMParser()
            .parseFromString(html, "text/html")
            .querySelector("[data-auto-refresh]");
          if (!fresh) return;
          var images = {};
          root.querySelectorAll("img[src]").forEach(function (img) {
            images[img.getAttribute("src")] = img;
          });
          fresh.querySelectorAll("img[src]").forEach(function (img) {
            var existing = images[img.getAttribute("src")];
            if (existing) {
              delete images[img.getAttribute("src")];
              img.replaceWith(existing);
            }
          });
          replaceContent(Array.from(fresh.childNodes));
          failures = 0;
          note.hidden = true;
          document.dispatchEvent(new CustomEvent("wcm:refreshed"));
        })
        .catch(function () {
          failed();
        })
        .then(function () {
          busy = false;
          schedule();
        });
    }

    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        if (timer) window.clearTimeout(timer);
        timer = null;
      } else {
        refresh();
      }
    });
    schedule();
  }

  // Show a selected image immediately, before the form is saved.
  function initFilePreviews() {
    document.querySelectorAll("input[type=file][data-file-preview]").forEach(function (input) {
      var image = document.getElementById(input.dataset.filePreview);
      if (!image) return;
      var original = image.src;
      var objectUrl = null;
      input.addEventListener("change", function () {
        if (objectUrl) URL.revokeObjectURL(objectUrl);
        objectUrl = null;
        var file = input.files && input.files[0];
        if (file && /^image\//.test(file.type)) {
          objectUrl = URL.createObjectURL(file);
          image.src = objectUrl;
          image.dataset.unsaved = "1";
        } else {
          image.src = original;
          delete image.dataset.unsaved;
        }
      });
    });
  }

  // Disable the button while a slow server action (save, test, capture) runs. Ignore more
  // submits of the same form.
  function busyButtons() {
    document.querySelectorAll("form").forEach(function (form) {
      form.addEventListener("submit", function (event) {
        if (event.defaultPrevented) return;
        if (form.dataset.submitting === "1") {
          event.preventDefault();
          return;
        }
        form.dataset.submitting = "1";
        var button = event.submitter;
        if (!button || !button.dataset || !button.dataset.busyLabel) return;
        window.setTimeout(function () {
          button.dataset.label = button.textContent;
          button.textContent = button.dataset.busyLabel;
          button.disabled = true;
          button.setAttribute("aria-busy", "true");
        }, 0);
      });
    });
    // Restore the state when the page comes back from the back/forward cache.
    window.addEventListener("pageshow", function () {
      document.querySelectorAll("form[data-submitting]").forEach(function (form) {
        delete form.dataset.submitting;
      });
      document.querySelectorAll("button[aria-busy]").forEach(function (button) {
        button.disabled = false;
        button.removeAttribute("aria-busy");
        if (button.dataset.label) button.textContent = button.dataset.label;
      });
    });
  }

  // Sections are closed by default. Open the sections around a field that the
  // browser rejects, so that the browser can show its message there.
  function openInvalidSections() {
    document.addEventListener(
      "invalid",
      function (event) {
        var parent = event.target.parentElement;
        while (parent) {
          if (parent.tagName === "DETAILS") parent.open = true;
          parent = parent.parentElement;
        }
      },
      true
    );
  }

  // On narrow screens the navigation scrolls; keep the current page visible.
  function revealActiveNav() {
    var active = document.querySelector(".topbar nav a.active");
    if (active && active.parentElement.scrollWidth > active.parentElement.clientWidth) {
      active.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  }

  // Mark the field of a validation error from the server.
  function markErrorField() {
    var form = document.querySelector("form[data-error-field]");
    if (!form) return false;
    var field = form.querySelector('[name="' + form.dataset.errorField + '"]');
    if (!field) return false;
    var parent = field.parentElement;
    while (parent && parent !== form) {
      if (parent.tagName === "DETAILS") parent.open = true;
      if (parent.hidden) parent.hidden = false;
      parent = parent.parentElement;
    }
    var alert = document.querySelector(".flash.error");
    field.setAttribute("aria-invalid", "true");
    if (alert) {
      if (!alert.id) alert.id = "form_error";
      field.setAttribute("aria-describedby", alert.id);
    }
    field.focus();
    field.scrollIntoView({ block: "center" });
    return true;
  }

  function formatInterval(value) {
    var minutes = parseFloat(value);
    if (isNaN(minutes)) return "";
    var seconds = Math.round(minutes * 60);
    if (seconds < 60) return seconds + " s";
    if (seconds % 86400 === 0) {
      return seconds === 86400 ? t("1 day") : t("{n} days", { n: seconds / 86400 });
    }
    if (seconds % 3600 === 0) return seconds / 3600 + " h";
    var rest = seconds % 60;
    return Math.floor(seconds / 60) + " min" + (rest ? " " + rest + " s" : "");
  }

  function liveVariantBadges() {
    for (var slot = 1; slot <= 3; slot += 1) {
      (function (slot) {
        var card = document.getElementById("variant_" + slot + "_card");
        if (!card) return;
        var enabled = document.getElementById("variant_" + slot + "_enabled");
        var name = card.querySelector('[name="variant_' + slot + '_name"]');
        var interval = document.getElementById("variant_" + slot + "_interval_minutes");
        var badge = card.querySelector("summary .badge");
        var title = card.querySelector("summary .variant-title");
        var every = card.querySelector("summary .muted");
        function sync() {
          if (badge && enabled) badge.hidden = enabled.checked;
          if (title && name) title.textContent = name.value.trim() || t("Set {n}", { n: slot });
          if (every && interval) {
            var text = formatInterval(interval.value);
            every.textContent = text ? t("every {interval}", { interval: text }) : "";
          }
          card.querySelectorAll("[data-variant-interval]").forEach(function (chip) {
            chip.setAttribute(
              "aria-pressed",
              String(parseFloat(interval.value) === parseFloat(chip.dataset.intervalMinutes))
            );
          });
        }
        [enabled, name, interval].forEach(function (input) {
          if (input) {
            input.addEventListener("input", sync);
            input.addEventListener("change", sync);
          }
        });
        sync();
      })(slot);
    }
  }

  // Empty parameter-set slots stay hidden until the user clicks "Add Parameter Set".
  function initAddVariant() {
    var button = document.getElementById("add_variant");
    if (!button) return;
    var empty = Array.from(document.querySelectorAll(".variant-card[data-empty-slot]"));
    empty.forEach(function (card) {
      card.hidden = true;
    });
    var duplicates = Array.from(document.querySelectorAll("[data-duplicate-variant]"));
    function sync() {
      var free = empty.some(function (card) {
        return card.hidden;
      });
      button.hidden = !free;
      duplicates.forEach(function (item) {
        var source = document.getElementById("variant_" + item.dataset.duplicateVariant + "_card");
        item.hidden = !free || !source || source.hidden;
      });
    }
    function reveal(card) {
      card.hidden = false;
      card.open = true;
      var checkbox = card.querySelector('input[type="checkbox"][id$="_enabled"]');
      if (checkbox && !checkbox.checked) {
        checkbox.checked = true;
        checkbox.dispatchEvent(new Event("change", { bubbles: true }));
      }
    }
    function nextFree() {
      return empty.find(function (item) {
        return item.hidden;
      });
    }
    button.addEventListener("click", function () {
      var card = nextFree();
      if (!card) return;
      reveal(card);
      var name = card.querySelector('input[name$="_name"]');
      if (name) name.focus();
      sync();
    });
    // Copy each named field of a set into the next empty slot (not saved).
    duplicates.forEach(function (item) {
      item.addEventListener("click", function () {
        var from = item.dataset.duplicateVariant;
        var card = nextFree();
        if (!card) return;
        var to = /^variant_(\d+)_card$/.exec(card.id)[1];
        var sourcePrefix = "variant_" + from + "_";
        var source = document.getElementById(sourcePrefix + "card");
        source.querySelectorAll("input[name], select[name], textarea[name]").forEach(function (input) {
          var field = input.name.slice(sourcePrefix.length);
          if (input.name.indexOf(sourcePrefix) !== 0 || field === "id") return;
          var target = card.querySelector('[name="variant_' + to + "_" + field + '"]');
          if (!target) return;
          if (input.type === "checkbox") target.checked = input.checked;
          else target.value = input.value;
          if (field === "name") target.value = t("{name} copy", { name: input.value.trim() || t("Set {n}", { n: from }) });
          target.dispatchEvent(new Event("input", { bubbles: true }));
          target.dispatchEvent(new Event("change", { bubbles: true }));
        });
        var sourceAdvanced = document.getElementById(sourcePrefix + "advanced");
        var targetAdvanced = document.getElementById("variant_" + to + "_advanced");
        if (sourceAdvanced && targetAdvanced) targetAdvanced.open = sourceAdvanced.open;
        reveal(card);
        var name = card.querySelector('input[name$="_name"]');
        if (name) {
          name.focus();
          name.select();
        }
        sync();
      });
    });
    sync();
  }

  // Only one row menu can be open. Escape or a click outside closes it.
  function initRowMenus() {
    var menus = Array.from(document.querySelectorAll("details.row-menu"));
    if (!menus.length) return;
    menus.forEach(function (menu) {
      menu.addEventListener("toggle", function () {
        if (!menu.open) return;
        menus.forEach(function (other) {
          if (other !== menu) other.open = false;
        });
      });
    });
    document.addEventListener("click", function (event) {
      menus.forEach(function (menu) {
        if (menu.open && !menu.contains(event.target)) menu.open = false;
      });
    });
    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") return;
      menus.forEach(function (menu) {
        if (!menu.open) return;
        menu.open = false;
        var summary = menu.querySelector("summary");
        if (summary) summary.focus();
      });
    });
  }

  // A checkbox that shows its settings and fills in a default name.
  function initToggleFields() {
    document.querySelectorAll("input[data-toggle-field]").forEach(function (checkbox) {
      var target = document.getElementById(checkbox.dataset.toggleField);
      if (!target) return;
      var input = target.querySelector("input");
      function sync() {
        target.hidden = !checkbox.checked;
        if (checkbox.checked && input && !input.value.trim() && checkbox.dataset.default) {
          input.value = checkbox.dataset.default;
          input.dispatchEvent(new Event("input", { bubbles: true }));
        }
      }
      checkbox.addEventListener("change", sync);
      target.hidden = !checkbox.checked;
    });
  }

  // Passkeys (ADR 0046): the button on the sign-in page and the form in Settings.
  function initPasskeys() {
    // The server sends and expects all binary values as base64url. The conversion is done
    // here because older Safari versions lack PublicKeyCredential.parse…FromJSON().
    var passkeyLogin = document.getElementById("passkey_login");
    var passkeyForm = document.getElementById("passkey_form");
    var passkeyMessage = document.getElementById("passkey_message");

    if (!passkeyLogin && !passkeyForm) return;

    var toBytes = function (value) {
      var raw = window.atob(value.replace(/-/g, "+").replace(/_/g, "/"));
      var bytes = new Uint8Array(raw.length);
      for (var i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
      return bytes;
    };
    var toBase64url = function (buffer) {
      var raw = "";
      new Uint8Array(buffer).forEach(function (byte) {
        raw += String.fromCharCode(byte);
      });
      return window.btoa(raw).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    };
    // Why passkeys do not work on this page, or "".
    var passkeyProblem = function () {
      var host = window.location.hostname;
      if (/^[\d.]+$/.test(host) || host.indexOf(":") !== -1) {
        return t("Passkeys work only with a domain name, not with an IP address.");
      }
      if (!window.isSecureContext) {
        return t("Passkeys work only over HTTPS with a valid certificate.");
      }
      if (!window.PublicKeyCredential) return t("This browser does not support passkeys.");
      return "";
    };
    var showPasskeyMessage = function (text) {
      passkeyMessage.textContent = text;
      passkeyMessage.hidden = !text;
    };
    // Browsers report "cancelled", "timed out" and "no passkey" with the same error on purpose.
    var passkeyErrorText = function (error) {
      if (error && error.fromServer) return error.message;
      var name = error && error.name;
      if (name === "InvalidStateError") {
        return t("This device already has a passkey for Webcam Manager.");
      }
      if (name === "NotAllowedError" || name === "AbortError") {
        return t("Canceled, or there is no matching passkey.");
      }
      // Browsers refuse passkeys on a page whose certificate they do not trust.
      if (name === "SecurityError") {
        return t("Passkeys work only over HTTPS with a valid certificate.");
      }
      return t("The passkey could not be used. Try again.");
    };
    var passkeyPost = function (form, path, payload) {
      payload._csrf = form.querySelector('input[name="_csrf"]').value;
      return fetch(path, {
        method: "POST",
        body: JSON.stringify(payload),
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" },
      }).then(function (response) {
        return response.json().then(function (data) {
          if (response.ok) return data;
          var error = new Error(data.error || t("The passkey could not be used. Try again."));
          error.fromServer = true;
          throw error;
        });
      });
    };
    var passkeyEnvelope = function (credential, response) {
      response.clientDataJSON = toBase64url(credential.response.clientDataJSON);
      return {
        id: credential.id,
        rawId: toBase64url(credential.rawId),
        type: credential.type,
        clientExtensionResults: credential.getClientExtensionResults(),
        response: response,
      };
    };
    var runPasskey = function (button, action) {
      showPasskeyMessage("");
      button.disabled = true;
      action()
        .catch(function (error) {
          showPasskeyMessage(passkeyErrorText(error));
        })
        .finally(function () {
          button.disabled = false;
        });
    };

    if (passkeyLogin && !passkeyProblem()) {
      var loginUrl = passkeyLogin.getAttribute("data-url");
      // Show the button only if a passkey exists for this address; the password always works.
      fetch(loginUrl + "?host=" + encodeURIComponent(window.location.hostname), {
        credentials: "same-origin",
      })
        .then(function (response) {
          return response.json();
        })
        .then(function (data) {
          passkeyLogin.hidden = !data.available;
        })
        .catch(function () {
          /* no button */
        });
      passkeyLogin.addEventListener("click", function () {
        var form = passkeyLogin.closest("form");
        runPasskey(passkeyLogin, function () {
          return passkeyPost(form, loginUrl + "/options", {})
            .then(function (options) {
              options.challenge = toBytes(options.challenge);
              options.allowCredentials = [];
              return navigator.credentials.get({ publicKey: options });
            })
            .then(function (credential) {
              var answer = credential.response;
              return passkeyPost(form, loginUrl, {
                next: form.querySelector('input[name="next"]').value,
                remember: form.querySelector('input[name="remember"]').checked,
                credential: passkeyEnvelope(credential, {
                  authenticatorData: toBase64url(answer.authenticatorData),
                  signature: toBase64url(answer.signature),
                  userHandle: answer.userHandle ? toBase64url(answer.userHandle) : null,
                }),
              });
            })
            .then(function (data) {
              window.location.assign(data.next);
            });
        });
      });
    }

    if (passkeyForm) {
      var problem = passkeyProblem();
      passkeyForm.hidden = Boolean(problem);
      showPasskeyMessage(problem);
      passkeyMessage.className = problem ? "field-help" : "error-text";
      passkeyForm.addEventListener("submit", function (event) {
        event.preventDefault();
        var url = passkeyForm.getAttribute("data-url");
        var password = document.getElementById("passkey_password");
        runPasskey(passkeyForm.querySelector('button[type="submit"]'), function () {
          return passkeyPost(passkeyForm, url + "/options", { password: password.value })
            .then(function (options) {
              options.challenge = toBytes(options.challenge);
              options.user.id = toBytes(options.user.id);
              options.excludeCredentials = (options.excludeCredentials || []).map(function (item) {
                item.id = toBytes(item.id);
                return item;
              });
              return navigator.credentials.create({ publicKey: options });
            })
            .then(function (credential) {
              return passkeyPost(passkeyForm, url, {
                name: document.getElementById("passkey_name").value,
                credential: passkeyEnvelope(credential, {
                  attestationObject: toBase64url(credential.response.attestationObject),
                }),
              });
            })
            .then(function () {
              // The page shows the new passkey and the message of the server.
              window.location.reload();
            });
        });
      });
    }
  }

  function initAutoSubmit() {
    document.querySelectorAll("form[data-autosubmit] select").forEach(function (select) {
      select.addEventListener("change", function () {
        select.form.requestSubmit();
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
    initCameraAddress();
    for (var slot = 1; slot <= 3; slot += 1) {
      initVariantEnabled(slot);
      initVariantSchedule(slot);
      initVariantPresets(slot);
      var button = document.getElementById("variant_" + slot + "_test");
      if (button) initVariantPreview(button);
    }
    initRemotePreviews();
    initDirtyForm();
    syncDestinationProtocol();
    syncDestinationAuth();
    syncLinkToggles();
    syncUploadMode();
    initFilePreviews();
    initAutoRefresh();
    initLightbox();
    liveVariantBadges();
    initAddVariant();
    initRowMenus();
    openInvalidSections();
    revealActiveNav();
    initAutoSubmit();
    initPasskeys();
    initToggleFields();
    confirmForms();
    busyButtons();
    if (!markErrorField()) focusAlert();
  });
})();
