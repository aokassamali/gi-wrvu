"use strict";

(() => {
  const page = document.currentScript.dataset.page;
  const scripts = ["errors.js", "tracker.js", "hospital.js", "htmx-2.0.8.min.js"];

  // Keep URLs, request bodies and exception text out of the report.
  function report(script, line) {
    if (!scripts.includes(script) || !Number.isInteger(line) || line < 1 || line > 9999) return;
    fetch("/desktop/browser-error", {
      method: "POST",
      // Keep the localhost Origin check intact without a page path or query.
      mode: "same-origin",
      referrerPolicy: "origin",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({page, script, line})
    }).then(response => response.ok ? response.text() : "").then(key => {
      if (!/^[a-f0-9]{32}$/.test(key)) return;
      const link = document.querySelector('a[href^="/feedback?page="]');
      if (link) link.href = "/feedback?page=" + encodeURIComponent(page) + "&incident=" + key;
    }).catch(() => {});
  }

  window.addEventListener("error", event => {
    const script = scripts.find(name => event.filename === location.origin + "/static/" + name);
    if (script) report(script, event.lineno);
  });
  for (const name of ["htmx:responseError", "htmx:sendError", "htmx:timeout"]) {
    document.addEventListener(name, event => {
      // The shipped HTMX library is one line. A server crash also has a
      // feedback form. Show it without replacing unsaved work underneath.
      report("htmx-2.0.8.min.js", 1);
      const xhr = event.detail.xhr;
      if (xhr?.getResponseHeader("X-GI-Crash") !== "1" || document.querySelector("#crash")) return;
      const crash = new DOMParser().parseFromString(xhr.responseText, "text/html").querySelector("#crash");
      if (!crash) return;
      const dialog = document.createElement("dialog");
      crash.querySelector("[data-back]").addEventListener("click", click => {
        click.preventDefault();
        dialog.close();
      });
      dialog.addEventListener("close", () => dialog.remove());
      dialog.append(crash);
      document.body.append(dialog);
      dialog.showModal();
    });
  }
  document.addEventListener("gi:importFailed", () => report("hospital.js", 11));
})();
