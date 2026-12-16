"use strict";

// A phrase can support several lines, including both sides of an inclusion.
function highlight(event, on) {
  const source = event.target.closest("[data-lines]");
  if (!source || source.contains(event.relatedTarget)) return;
  const keys = source.dataset.lines.split(" ");
  for (const other of source.closest(".card").querySelectorAll("[data-lines]")) {
    if (other.dataset.lines.split(" ").some(key => keys.includes(key))) {
      other.classList.toggle("hl", on);
    }
  }
}
for (const name of ["mouseover", "focusin"]) {
  document.addEventListener(name, event => highlight(event, true));
}
for (const name of ["mouseout", "focusout"]) {
  document.addEventListener(name, event => highlight(event, false));
}

// Keep ordinary comma-separated case text intact. For tabular exports use the
// text column when available, excluding identifier columns before form entry.
function csvText(text) {
  const rows = [];
  let row = [], field = "", quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (c === '"') {
      if (quoted && text[i+1] === '"') { field += '"'; i++; }
      else quoted = !quoted;
    } else if (!quoted && (c === ',' || c === '\n')) {
      row.push(field);
      field = "";
      if (c === '\n') { rows.push(row); row = []; }
    } else field += c;
  }
  if (quoted) throw new Error();
  if (field || row.length) rows.push([...row, field]);
  if (!rows.length) return "";
  const headers = rows[0].map(s => s.toLowerCase().replace(/[^a-z0-9]/g, ""));
  const notes = headers.findIndex(h => ["text", "casetext", "rawtext", "notes"].includes(h));
  const keep = headers.map((h, i) => {
    const idColumn = /(?:^|[^a-z])id(?:$|[^a-z])/i.test(rows[0][i]);
    return !idColumn && !/(name|patient|mrn|birth|dob|account|acct|medicalrecord|recordno|recordnumber|identifier|(?:case|member|visit|encounter|record|claim)id$|ssn)/.test(h);
  });
  if (notes === -1 && keep.every(Boolean)) return text;
  return rows.slice(1).map(fields => {
    if (fields.length !== headers.length) throw new Error();
    return fields.filter((_, i) => keep[i] && (notes === -1 || notes === i))
      .join(", ").replace(/\n/g, " ");
  }).join("\n");
}

async function readFile(file) {
  if (!file) return;
  const status = document.getElementById("file-status");
  const area = document.getElementById("text");
  if (!/\.(txt|csv)$/i.test(file.name)) {
    status.textContent = "Choose a .txt or .csv file.";
    return;
  }
  try {
    const text = (await file.text()).replace(/\r\n?/g, "\n");
    const cases = /\.csv$/i.test(file.name) ? csvText(text) : text;
    if (!cases.trim()) throw new Error();
    area.value = area.value ? area.value.trimEnd() + "\n" + cases : cases;
    area.dispatchEvent(new Event("input", {bubbles: true}));
    status.textContent = "File added. Check the text before saving.";
    area.focus();
  } catch {
    status.textContent = "Could not read the cases. Check the file or paste the text.";
  }
}

document.addEventListener("change", event => {
  if (event.target.id === "file") {
    readFile(event.target.files[0]);
    event.target.value = "";
  }
});
document.addEventListener("input", event => {
  if (event.target.id === "text") document.querySelector(".warning")?.remove();
});
document.addEventListener("dragover", event => {
  const drop = document.getElementById("drop");
  if (drop) {
    event.preventDefault();
    drop.classList.toggle("active", drop.contains(event.target));
  }
});
document.addEventListener("dragleave", event => {
  event.target.closest("#drop")?.classList.remove("active");
});
document.addEventListener("drop", event => {
  const drop = document.getElementById("drop");
  if (!drop) return;
  event.preventDefault();
  drop.classList.remove("active");
  if (drop.contains(event.target)) readFile(event.dataTransfer.files[0]);
});
document.addEventListener("htmx:afterSwap", () => {
  document.querySelector(".warning, [role=alert]")?.focus();
});
