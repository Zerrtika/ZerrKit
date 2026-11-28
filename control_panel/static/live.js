/* One poll per tick serves the backend check and every live widget on the page.
 * Pages/plugins register handlers with zbcLive.on(name, fn) where name is a key
 * in the /api/live response. Extra query values (e.g. the app-log line count)
 * go in zbcLive.params and are sent with every request. */
(function () {
  "use strict";

  var handlers = Object.create(null);
  var sections = [];
  var pageSections = [];
  var timer = null;
  var failures = 0;
  var checking = false;
  var badge, dialog, detail, attempts, retry;
  var MAX_RETRIES = 5;
  var INTERVAL_MS = 5000;
  var OFFLINE_MS = 10000;

  var api = {
    params: {},
    on: function (name, fn) {
      if (!handlers[name]) handlers[name] = [];
      handlers[name].push(fn);
    },
    refresh: function () {
      clearTimeout(timer);
      failures = 0;
      check();
    }
  };
  window.zbcLive = api;

  function liveUrl() {
    var query = new URLSearchParams();
    query.set("sections", sections.join(","));
    Object.keys(api.params).forEach(function (key) {
      var value = api.params[key];
      if (value !== null && value !== undefined) query.set(key, String(value));
    });
    return "/api/live?" + query.toString();
  }

  function schedule(delay) {
    clearTimeout(timer);
    timer = setTimeout(check, delay);
  }

  function dispatch(data) {
    Object.keys(handlers).forEach(function (name) {
      if (data[name] === undefined) return;
      handlers[name].forEach(function (fn) {
        try {
          fn(data[name]);
        } catch (error) {
          console.error("zbcLive handler '" + name + "' failed:", error);
        }
      });
    });
    if (pageSections.length) {
      var updated = document.getElementById("updated");
      if (updated && data.time) updated.textContent = data.time;
    }
  }

  async function check() {
    if (checking) return;
    checking = true;
    var data = null;
    var reason = "";
    try {
      var response = await fetch(liveUrl(), { cache: "no-store" });
      if (!response.ok) throw new Error("HTTP " + response.status);
      data = await response.json();
      if (!data.ok) throw new Error("unhealthy response");
    } catch (error) {
      reason = error && error.message ? error.message : "network error";
    }
    checking = false;

    if (data) {
      failures = 0;
      badge.className = "badge badge-soft badge-success";
      badge.textContent = "Backend online";
      if (dialog.open) dialog.close();
      dispatch(data);
      schedule(INTERVAL_MS);
      return;
    }

    failures += 1;
    badge.className = "badge badge-soft badge-error";
    badge.textContent = "Backend offline";
    detail.textContent = "Last error: " + reason;
    attempts.textContent = failures <= MAX_RETRIES
      ? "Automatic retry " + failures + " of " + MAX_RETRIES + " in 10 seconds."
      : "Automatic retries stopped. Use the button below to try again.";
    if (!dialog.open) dialog.showModal();
    if (failures < MAX_RETRIES) schedule(OFFLINE_MS);
  }

  document.addEventListener("DOMContentLoaded", function () {
    badge = document.getElementById("backend-badge");
    dialog = document.getElementById("backend-dialog");
    detail = document.getElementById("backend-detail");
    attempts = document.getElementById("backend-attempts");
    retry = document.getElementById("backend-retry");
    sections = (document.body.dataset.liveSections || "").split(",").filter(Boolean);
    pageSections = sections.filter(function (name) { return name !== "usage"; });
    var navAlerts = document.getElementById("nav-alerts");
    if (navAlerts) {
      api.on("nav_alerts", function (alerts) {
        if (!Array.isArray(alerts)) return;
        var frag = document.createDocumentFragment();
        alerts.forEach(function (item) {
          var span = document.createElement("span");
          span.className = "badge badge-soft badge-" + String(item.kind || "warning");
          span.textContent = String(item.label || "");
          if (item.title) span.title = String(item.title);
          frag.appendChild(span);
        });
        navAlerts.replaceChildren(frag);
      });
    }
    retry.addEventListener("click", api.refresh);
    dialog.addEventListener("cancel", function (event) { event.preventDefault(); });
    check();
  });
})();
