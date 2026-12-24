"use strict";

// Keep the file in the file picker. Only its header is needed to build the form.
const chooser = document.getElementById("hospital-file");
const mapping = document.getElementById("hospital-map");
const results = document.getElementById("hospital-results");
const warning = document.getElementById("hospital-error");

async function sendCSV(url, body, headers = {}) {
  warning.hidden = true;
  const response = await fetch(url, { method: "POST", headers, body });
  if (!response.ok) {
    document.dispatchEvent(new Event("gi:importFailed"));
    warning.textContent = response.status === 400 ? await response.text() : "Could not read the report.";
    warning.hidden = false;
    return null;
  }
  return response.text();
}

function showDropped() {
  const kept = new Set(new FormData(mapping.querySelector("form")).values());
  for (const item of mapping.querySelectorAll("[data-column]")) {
    item.hidden = kept.has(item.dataset.column);
  }
  document.getElementById("none-dropped").hidden = !!mapping.querySelector("[data-column]:not([hidden])");
}

function showError() {
  document.dispatchEvent(new Event("gi:importFailed"));
  warning.textContent = "Could not read the CSV. Check the file and the local server.";
  warning.hidden = false;
}

chooser.addEventListener("change", async () => {
  mapping.replaceChildren();
  warning.hidden = true;
  const file = chooser.files[0];
  if (!file) return;
  try {
    const text = await file.text();
    const header = text.split(/\r?\n|\r/, 1)[0];
    const form = await sendCSV("/month/lines/columns", header);
    if (form && file === chooser.files[0]) {
      mapping.innerHTML = form;
      showDropped();
    }
  } catch {
    showError();
  }
});

mapping.addEventListener("change", showDropped);
mapping.addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.target;
  const fields = Object.fromEntries(new FormData(form));
  chooser.disabled = form.querySelector("button").disabled = true;
  try {
    const html = await sendCSV("/month/lines", chooser.files[0], {
      "X-Column-Map": encodeURIComponent(JSON.stringify(fields)),
      "Content-Type": "text/csv",
    });
    if (html) {
      mapping.replaceChildren();
      chooser.value = "";
      results.innerHTML = html;
      results.focus();
      const period = results.querySelector("[name=period]").value;
      history.replaceState(null, "", "/month/lines?period=" + encodeURIComponent(period));
    }
  } catch {
    showError();
  } finally {
    chooser.disabled = form.querySelector("button").disabled = false;
  }
});
