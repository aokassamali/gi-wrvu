"use strict";

// A code can include several other phrases. For a question use only its
// original offsets, including both subjects of a comparison.
function sourceFor(target) {
  if (!(target instanceof Element)) return null;
  return target.closest("form.choice")?.querySelector(".question") ||
    target.closest("[data-lines]");
}

let highlighted;
function highlight(source) {
  if (highlighted === source) return;
  const previous = highlighted?.closest(".card");
  previous?.querySelectorAll(".hl").forEach(node => node.classList.remove("hl"));
  highlighted = source;
  if (!source) return;
  const card = source.closest(".card");
  if (!card) return;
  const ids = source.dataset.lines.split(" ").filter(Boolean);
  if (source.closest(".ask")) return;
  const words = source.matches(".question, .pair, .decision-title") ? source.dataset.words.split(" ").filter(Boolean) : null;
  if (words?.includes("case")) card.querySelector(".words").classList.add("hl");
  for (const node of card.querySelectorAll(".sp, .line")) {
    const matchWords = words && node.matches(".sp");
    const keys = matchWords ? node.dataset.words : node.dataset.lines;
    const wanted = matchWords ? words : ids;
    if (keys?.split(" ").some(key => wanted.includes(key))) node.classList.add("hl");
  }
}

// Leave the current question highlighted when a pointer moves off a code.
function lightQuestion(card) {
  const prompt = card.querySelector(".ask:not([hidden])");
  if (!prompt) return;
  const words = new Set();
  for (const target of prompt.querySelectorAll("[data-words], [data-gap]")) {
    (target.dataset.gap || target.dataset.words).split(" ").forEach(w => words.add(w));
  }
  for (const node of card.querySelectorAll(".words .sp[data-words]")) {
    if (node.dataset.words.split(" ").some(w => words.has(w))) node.classList.add("question-lit");
  }
}

document.addEventListener("click", event => {
  if (event.target.closest(".line")) highlight(sourceFor(event.target));
});

for (const name of ["mouseover", "focusin"]) {
  document.addEventListener(name, event => highlight(sourceFor(event.target)));
}
for (const name of ["mouseout", "focusout"]) {
  document.addEventListener(name, event => {
    if (sourceFor(event.target) === highlighted) highlight(sourceFor(event.relatedTarget));
  });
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
document.addEventListener("htmx:afterSwap", event => {
  if (!event.target.closest("#summary")) event.target.querySelector(".warning, [role=alert]")?.focus();
  event.target.querySelector("#lookup-results")?.focus();
});

function firstEditControl(card) {
  return card.querySelector(".editor [name=service_date]");
}

function showPanel(card, name, toggle = false, focus = true) {
  const later = name === "later" && card.querySelector(".park");
  if (name === "later") {
    if (!later) return;
    name = "more";
  }
  const button = card.querySelector('[data-toggle="' + name + '"]');
  if (!button) return;
  card.querySelector(".compact").open = true;
  const opening = !toggle || button.getAttribute("aria-expanded") !== "true";
  const editing = opening && name === "edit";
  for (const control of card.querySelectorAll("[data-toggle]")) {
    const panel = document.getElementById(control.getAttribute("aria-controls"));
    panel.hidden = control !== button || !opening;
    control.setAttribute("aria-expanded", String(!panel.hidden));
  }
  if (!opening || !focus) return;
  if (editing) {
    firstEditControl(card)?.focus({preventScroll: true});
    card.scrollIntoView({block: "start"});
  } else {
    if (later) later.open = true;
    const target = later ? later.querySelector("input[name=reason]") : card.querySelector(".case-more summary");
    target.focus({preventScroll: true});
    const visible = later ? target : card.querySelector(".more-list");
    visible.scrollIntoView({block: "nearest"});
  }
}

function openCase(card) {
  card.querySelector(".compact").open = true;
}

function feedbackForOpenCase() {
  const link = document.querySelector(".review-page .give-feedback");
  if (!link) return;
  const reference = document.querySelector("#queue .compact[open]")?.closest(".card").dataset.reference;
  link.href = "/feedback?page=Review" + (reference ? "&case=" + encodeURIComponent(reference) : "");
}

// Expanding a different case or a folded question does not reload Review.
// The server knows which questions it rendered. No text from the card is read.
document.addEventListener("toggle", event => {
  const panel = event.target;
  if (panel.matches(".compact")) feedbackForOpenCase();
  if (!panel.open || !panel.matches(".compact, .look")) return;
  const card = panel.closest("[data-shown]");
  if (!card) return;
  const body = new URLSearchParams({question: panel.dataset.question || ""});
  fetch(card.dataset.shown, {method: "POST", body}).catch(() => {});
}, true);

function answerControls(card) {
  return [...card.querySelectorAll(".ask:not([hidden]) button:enabled")].filter(b => b.getClientRects().length);
}

document.addEventListener("keydown", event => {
  if (event.ctrlKey || event.metaKey || event.altKey || event.repeat ||
      event.target.closest("input, textarea, select, [contenteditable], dialog")) return;
  const queue = document.getElementById("queue");
  if (!queue || queue.querySelector("form.htmx-request")) return;
  const key = event.key.toLowerCase();
  const card = event.target.closest(".card") || queue.querySelector(".compact[open]")?.closest(".card");
  if (card?.querySelector(".compact[open] .editor:not([hidden]), .compact[open] .delete-case")) return;
  if (key === "z") {
    queue.querySelector("[data-undo]")?.click();
    return;
  }
  if (key === "j" || key === "k") {
    const cards = [...queue.querySelectorAll(".card")].filter(c => c.getClientRects().length);
    if (!cards.length) return;
    event.preventDefault();
    const next = card ? cards.indexOf(card) + (key === "j" ? 1 : -1)
                      : (key === "j" ? 0 : cards.length - 1);
    const target = cards[Math.max(0, Math.min(cards.length - 1, next))];
    openCase(target);
    target.focus({preventScroll: true});
    target.scrollIntoView({block: "start"});
  } else if (card && /^[1-9]$/.test(key)) {
    answerControls(card)[Number(key)-1]?.click();
  } else if (card && (key === "e" || key === "l")) {
    event.preventDefault();
    showPanel(card, key === "e" ? "edit" : "later");
  } else if (card && key === "enter" && card.getClientRects().length &&
             !event.target.closest("button, a, summary")) {
    event.preventDefault();
    if (!card.querySelector(".compact").open) openCase(card);
    else card.querySelector("[data-confirm]:enabled, [data-close-case]")?.click();
  }
});

const picker = document.getElementById("catalog-search");
// Share the picker vocabulary, including aliases, across every in-place editor.
document.addEventListener("input", event => {
  const field = event.target;
  if (!field.matches("[data-procedure]")) return;
  const search = field.value.trim().toLowerCase();
  const results = field.form.querySelector(".results");
  results.replaceChildren();
  if (!search) return;
  if (/^[a-z0-9]{5}$/.test(search) && /[0-9]/.test(search)) return;
  const local = option => option.dataset.types.split(" ").some(t => t === field.dataset.context || t === "any");
  const matches = [...picker.querySelectorAll("#catalog-groups [data-action]")]
    .filter(option => option.textContent.toLowerCase().includes(search))
    .sort((a,b) => Number(local(b)) - Number(local(a)));
  for (const option of matches) {
    const choice = document.createElement("button");
    choice.formNoValidate = true;
    choice.name = "action";
    choice.value = option.dataset.action;
    choice.textContent = option.firstChild.textContent.trim();
    results.append(choice);
  }
  if (/^[a-z]{5}$/.test(search)) {
    const code = document.createElement("button");
    code.formNoValidate = true;
    code.name = "code";
    code.textContent = "Add as code";
    results.append(code);
  } else if (!matches.length) results.textContent = "No match. Try another name.";
});
document.addEventListener("keydown", event => {
  if (event.key === "Enter" && event.target.matches("[data-procedure]")) {
    event.preventDefault();
    const form = event.target.form;
    (form.querySelector(".results button") || form.querySelector("[value=add]")).click();
  }
});
let opener;
function filterCatalog() {
  const search = picker.querySelector("[type=search]").value.toLowerCase().trim();
  const all = picker.querySelector("[type=checkbox]").checked;
  const context = opener.dataset.context;
  let count = 0;
  const groups = picker.querySelector("#catalog-groups");
  const current = [...groups.children].find(section => section.dataset.group === context);
  if (current) groups.prepend(current);
  const shown = new Map();
  for (const option of groups.querySelectorAll("[data-action]")) {
    const types = option.dataset.types.split(" ");
    const available = all || !context || types.includes(context) || types.includes("any");
    option.hidden = !available || !option.textContent.toLowerCase().includes(search);
    if (!option.hidden) {
      shown.set(option.dataset.action, option);
      count++;
    }
  }
  for (const section of groups.children) {
    section.hidden = !section.querySelector("button:not([hidden])");
  }
  const suggestions = picker.querySelector("#suggestions");
  const entries = suggestions.querySelector("div");
  const names = all ? opener.dataset.all : opener.dataset.suggestions;
  entries.replaceChildren();
  for (const name of (names || "").split(" ")) {
    if (shown.has(name)) entries.append(shown.get(name).cloneNode(true));
  }
  suggestions.hidden = entries.childElementCount === 0;
  picker.querySelector("#all-heading").hidden = !count;
  picker.querySelector("[role=status]").textContent = count ? count + " results" : "No results. Try another phrase or include all types.";
  picker.querySelector(".matches").scrollTop = 0;
}
picker?.addEventListener("input", filterCatalog);
document.addEventListener("click", event => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.matches("[data-close-case]")) {
    const disclosure = button.closest(".compact");
    disclosure.open = false;
    disclosure.querySelector(".case-title").focus();
  } else if (button.dataset.toggle) {
    showPanel(button.closest(".card"), button.dataset.toggle, true);
  } else if (button.matches("[data-edit]")) {
    showPanel(button.closest(".card"), "edit");
  } else if (button.matches("[data-picker]")) {
    opener = button;
    picker.querySelector("[type=search]").value = "";
    picker.querySelector("[type=checkbox]").checked = !opener.dataset.context;
    filterCatalog();
    picker.showModal();
    picker.querySelector("[type=search]").focus();
  } else if (button.matches("[data-close]")) {
    picker.close();
  } else if (button.matches("[data-action]")) {
    opener.form.elements.namedItem("action").value = button.dataset.action;
    picker.close();
    opener.form.requestSubmit();
  }
});

let announcedUndo;
function announceUndo(container) {
  const undo = container.querySelector(".undo");
  const token = undo?.elements.undo.value;
  if (token !== announcedUndo) {
    announcedUndo = token;
    document.getElementById("undo-status").textContent =
      undo ? undo.querySelector("span").textContent + " Undo." : "";
  }
}

// Keep the type picker open across a chart refresh, unless it was dismissed
// while the response was coming back.
const typeFocus = new WeakMap();
document.addEventListener("htmx:beforeSwap", event => {
  const {requestConfig, xhr} = event.detail;
  const form = requestConfig.elt;
  if (form.matches("#case-types[open] form")) {
    typeFocus.set(xhr, {id: document.activeElement.id, scroll: form.scrollTop});
  }
});
document.addEventListener("htmx:afterSwap", event => {
  const saved = typeFocus.get(event.detail.xhr);
  if (!saved || event.target.id !== "summary") return;
  const menu = event.target.querySelector("#case-types");
  menu.open = true;
  menu.querySelector("form").scrollTop = saved.scroll;
  const field = document.getElementById(saved.id);
  if (menu.contains(field)) field.focus({preventScroll: true});
});

function changeTypes(event) {
  const form = event.currentTarget;
  const all = form.elements.all_types;
  const boxes = [...form.querySelectorAll("[name=types]")];
  const count = boxes.filter(box => box.checked).length;
  all.checked = event.target === all || !count || count === boxes.length;
  if (all.checked) boxes.forEach(box => box.checked = false);
  form.requestSubmit();
}

// The Summary editor has its own swap target. It never goes through Review's
// selection of the next case, native details group or reading poll.
function activateSummary(panel) {
  announceUndo(panel);
  const tools = panel.querySelector(".case-tools");
  if (!tools) return;
  const types = panel.querySelector("#case-types form");
  const rows = panel.querySelector(".case-pages form");
  types.querySelector("button").hidden = rows.querySelector("button").hidden = true;
  types.addEventListener("change", changeTypes);
  rows.addEventListener("change", () => rows.requestSubmit());
  const header = Math.ceil(tools.getBoundingClientRect().height);
  panel.style.setProperty("--tools-height", header + "px");
  if (!panel.dataset.move) return;
  const row = document.getElementById("row-" + panel.dataset.focus);
  const card = panel.querySelector(".open-editor .card");
  const target = panel.querySelector("[role=alert], .warning") ||
    card?.querySelector(".delete-case button[form]") ||
    (card && firstEditControl(card)) || row?.querySelector("button") ||
    panel.querySelector("#cases-title");
  target.focus({preventScroll: true});
  // Re-measure on every swap. The Undo text and the number of lines in
  // the sticky toolbar can change even when the row stays in the same place.
  if (row) row.scrollIntoView({block: "start"});
  else tools.scrollIntoView({block: "start"});
  const box = target.getBoundingClientRect();
  if (!tools.contains(target) && (box.top < header || box.bottom > innerHeight)) {
    target.scrollIntoView({block: "nearest"});
  }
}

// A new Undo message or date selector can wrap before the observer runs.
function measureReviewTop(header) {
  header.closest("#queue")?.style.setProperty("--review-top", Math.ceil(header.getBoundingClientRect().height) + "px");
}

const reviewTop = new ResizeObserver(entries => {
  for (const {target} of entries) measureReviewTop(target);
});

function activateQueue() {
  const queue = document.getElementById("queue");
  if (!queue) return;
  feedbackForOpenCase();
  reviewTop.disconnect();
  const header = queue.querySelector(".review-top");
  measureReviewTop(header);
  reviewTop.observe(header);
  // The live region stays outside the swapped queue.
  announceUndo(queue);
  queue.querySelectorAll(".card").forEach(lightQuestion);
  const move = queue.dataset.move;
  // A tour opens its example card in the markup. Keep the instructions in view.
  if (move === "closed" || ((!move || move === "open") && document.getElementById("tour"))) return;
  const card = document.getElementById(queue.dataset.focus);
  if (!card) {
    if (move === "next") queue.querySelector(".all-done a")?.focus();
    else if (location.hash.startsWith("#case-")) {
      const linked = document.getElementById(location.hash.slice(1));
      if (linked?.matches(".card")) {
        openCase(linked);
        linked.scrollIntoView({block:"start"});
      }
    }
    return;
  }
  // During an outerHTML swap the old disclosure can close its replacement
  // because both belong to the same native details group.
  openCase(card);
  let target = queue.querySelector("[role=alert]");
  if (move === "delete") {
    target = card.querySelector(".delete-case button[form]");
  } else if (/^(edit|modifier)(-|$)/.test(move)) {
    showPanel(card, "edit", false, false);
    const line = card.querySelector("[data-edit-focus]");
    target = card.querySelector(".editor .warning") || target ||
      line?.querySelector(".modifiers[open] > summary") || line?.querySelector("input[name^=units_]") ||
      line?.querySelector("input:not([type=hidden]), button:enabled") ||
      (move === "edit" ? firstEditControl(card) : card.querySelector("[data-procedure]"));
  } else if (move === "note" || move === "complexity") {
    target = card.querySelector(".case-more details[open] > summary");
  } else if (!target) {
    target = [...card.querySelectorAll(".ask:not([hidden]) :is(input,button):enabled")]
      .find(node => node.getClientRects().length) || card.querySelector("[data-confirm]:enabled");
  }
  (target || card).focus({preventScroll: true});
  card.scrollIntoView({block: "start"});
}
activateQueue();
if (document.getElementById("summary")) activateSummary(document.getElementById("summary"));
document.addEventListener("htmx:afterSettle", event => {
  if (event.target.id === "summary") activateSummary(event.target);
  if (event.target.id === "queue") activateQueue();
  const form = event.target.closest(".note");
  if (form?.querySelector("[role=status]")) {
    const display = form.closest(".card").querySelector(".private-note");
    const note = form.elements.note.value;
    display.hidden = !note;
    display.querySelector("span").textContent = note;
  }
});

// Only the finished card changes. An action that replaces the queue also
// invalidates any response or deferred card belonging to the previous queue.
function finishReading(queue, card) {
  if (!queue.isConnected) return;
  const old = queue.querySelector("#" + card.id);
  const open = old?.querySelector(".compact[open]");
  const selection = window.getSelection();
  const selected = old && !selection.isCollapsed && selection.containsNode(old, true);
  if (!open && selected) {
    document.addEventListener("selectionchange", () => finishReading(queue, card), {once: true});
    return;
  }
  if (old) {
    old.querySelector(".case-title .level").replaceWith(card.querySelector(".case-title .level"));
    if (old.querySelector(".delete-case")) return;
  }
  if (open) {
    const notice = open.querySelector(".reading-finished");
    open.addEventListener("toggle", function closed() {
      if (open.open) return;
      open.removeEventListener("toggle", closed);
      if (!queue.isConnected) return;
      // Show result replaces the notice. Closing without clicking it also applies the result.
      if (notice.isConnected) updateReading(old, card);
      moveReading(queue, old, card.dataset.group);
    });
    const panel = open.querySelector('[data-toggle][aria-expanded="true"], .look[open], .ask details[open]');
    const field = open.querySelector(":is(input, textarea, select, [contenteditable]):focus");
    if (selected || panel || field) {
      open.querySelector("[data-loading]").hidden = true;
      notice.hidden = false;
      notice.querySelector("button").addEventListener("click", () => updateReading(old, card), {once: true});
      return;
    }
  } else {
    moveReading(queue, old || card, card.dataset.group);
  }
  updateReading(old, card);
}

function updateReading(old, card) {
  const focused = old?.querySelector("button:focus");
  for (const field of card.querySelectorAll("[hx-preserve]")) {
    const saved = old?.querySelector("#" + field.id);
    if (saved) field.replaceWith(saved);
  }
  lightQuestion(card);
  // Keep the native disclosure and its summary, including keyboard focus.
  if (old) {
    old.className = card.className;
    // The note may have been saved after the result arrived.
    card.querySelector(".private-note").replaceWith(old.querySelector(".private-note"));
    for (const part of [".case-body", ".case-actions", ".case-more"]) {
      old.querySelector(part).replaceWith(card.querySelector(part));
    }
    const editor = old.querySelector(".editor");
    if (editor.hidden) {
      editor.replaceWith(card.querySelector(".editor"));
    } else {
      // Show result leaves unsaved fields available on Edit. The original
      // revision still protects against a conflicting change in another tab.
      editor.hidden = true;
    }
    card = old;
  }
  htmx.process(card);
  if (focused) {
    const same = [...card.querySelectorAll("button")].find(button =>
      button.isEqualNode(focused) && button.form?.action === focused.form?.action);
    same?.focus({preventScroll: true});
  }
}

function moveReading(queue, card, destination) {
  card.dataset.group = destination;
  const group = queue.querySelector('[data-review-group="' + destination + '"]');
  if (group && group !== card.parentElement) {
    const next = [...group.querySelectorAll(".card")].find(c => +c.id.slice(5) > +card.id.slice(5));
    if (card.isConnected && group.moveBefore) group.moveBefore(card, next || null);
    else group.insertBefore(card, next || null);
  }
}

function applyReadings(queue, updates) {
  const title = updates.querySelector("h1[data-reading]");
  if (!title) return;
  const heading = queue.querySelector("h1");
  if (heading.textContent !== title.textContent) heading.textContent = title.textContent;
  const pending = updates.querySelector("#pending");
  const badge = document.getElementById("pending");
  if (badge.textContent !== pending.textContent) badge.replaceWith(pending);
  const ready = updates.querySelector("#ready-group");
  const previous = queue.querySelector("#ready-group");
  if (!ready) {
    previous?.remove();
  } else if (!previous || !!ready.querySelector("button") !== !!previous.querySelector("button")) {
    previous?.remove();
    queue.querySelector('[data-review-group="clear"]').prepend(ready);
    htmx.process(ready);
  } else if (ready.textContent !== previous.textContent) {
    previous.querySelector("h2").textContent = ready.querySelector("h2").textContent;
    const button = previous.querySelector("button");
    if (button) {
      button.textContent = ready.querySelector("button").textContent;
      button.form.elements.expected.value = ready.querySelector("[name=expected]").value;
    }
  }
  const hint = updates.querySelector("#tour-ready");
  const current = document.getElementById("tour-ready");
  if (hint && current && hint.textContent !== current.textContent) current.replaceWith(hint);
  for (const card of updates.querySelectorAll(".card")) finishReading(queue, card);
  queue.dataset.reading = title.dataset.reading;
}

if (document.getElementById("queue")) {
  let polling = false;
  setInterval(async () => {
    const queue = document.getElementById("queue");
    if (polling || !queue?.dataset.reading || document.hidden || queue.querySelector(".htmx-request")) return;
    polling = true;
    try {
      const response = await fetch(queue.dataset.reading);
      if (response.status !== 200) return;
      const fragment = document.createElement("template");
      fragment.innerHTML = await response.text();
      if (queue.isConnected && !queue.querySelector(".htmx-request")) applyReadings(queue, fragment.content);
    } catch {
      // Retry on the next tick if the local server was unavailable.
    } finally {
      polling = false;
    }
  }, 1000);
}

document.addEventListener("selectionchange", () => {
  const selection = window.getSelection();
  if (!selection.rangeCount || selection.isCollapsed) return;
  const words = selection.anchorNode.parentElement?.closest(".words");
  const card = words?.closest(".card");
  if (!card || !words.contains(selection.focusNode)) return;
  for (const input of card.querySelectorAll("input[name^=phrase_]")) {
    input.value = selection.toString().trim();
  }
});

document.querySelector("[data-print]")?.addEventListener("click", () => window.print());

document.addEventListener("click", async event => {
  const button = event.target.closest("[data-copy-codes]");
  if (!button) return;
  const status = button.nextElementSibling;
  try {
    await navigator.clipboard.writeText(button.dataset.copyCodes);
    status.textContent = "Copied";
  } catch {
    // A browser may disallow clipboard access. Offer exactly the same plain text.
    const box = document.createElement("textarea");
    box.readOnly = true;
    box.setAttribute("aria-label","Codes to copy");
    box.value = button.dataset.copyCodes;
    status.replaceChildren("Select and copy", box);
    box.select();
  }
});
document.addEventListener("input", event => {
  if (event.target.closest("#intake") && !event.target.matches("[name=accepted]")) {
    document.getElementById("lookup-results")?.remove();
  }
});

// Keep a previous visit quote from being submitted while its replacement loads.
document.addEventListener("input", event => {
  if (!event.target.matches("#visit-entry [hx-post]")) return;
  const save = document.querySelector("#visit-result button[value=save]");
  if (save) save.disabled = true;
});

// Only the browser sees the fragment of a bookmark into the old Settings page.
function revealSetting() {
  const page = document.querySelector(".settings-page");
  const target = document.getElementById(location.hash.slice(1) || page?.dataset.focus || "");
  if (!target) return;
  const row = target.closest(".settings-row");
  if (row && row !== target) {
    location.replace(row.href + location.hash);
    return;
  }
  if (!row && !page?.contains(target) && !target.matches(".welcome #reader-local")) return;
  for (let d = target.closest("details"); d; d = d.parentElement.closest("details")) {
    d.open = true;
  }
  const control = target.matches("details") ? target.querySelector("summary") : target;
  const alert = page?.querySelector(":scope > [role=alert]");
  if (alert) {
    if (control.matches("summary")) control.after(alert);
    else control.before(alert);
  }
  if (control.tabIndex < 0) control.tabIndex = -1;
  (alert || control).focus({preventScroll: true});
  (alert || control).scrollIntoView({block: "start"});
}
window.addEventListener("hashchange", revealSetting);
revealSetting();

// Restore the same position in a list after Ask me again or a feedback refresh.
// A poll must not move focus from another part of the page.
const settingsFocus = new WeakMap();
document.addEventListener("htmx:beforeSwap", event => {
  const {target, requestConfig, xhr} = event.detail;
  if (!target.matches("#advanced, #feedback-history")) return;
  const control = target.id === "advanced"
    ? requestConfig.elt.querySelector("button") : document.activeElement;
  if (!control || !target.contains(control)) return;
  const list = control.closest(".answers") || target;
  const index = [...list.querySelectorAll("button, a")].indexOf(control);
  settingsFocus.set(xhr, {id: list.id, index});
});
document.addEventListener("htmx:afterSettle", event => {
  const saved = settingsFocus.get(event.detail.xhr);
  if (!saved) return;
  const list = document.getElementById(saved.id);
  const actions = list.querySelectorAll("button, a");
  const control = actions[saved.index] || actions[actions.length - 1] || list;
  control.focus({preventScroll: true});
  control.scrollIntoView({block: "nearest"});
});

document.addEventListener("click", event => {
  for (const menu of document.querySelectorAll("nav .more[open], #case-types[open]")) {
    if (!menu.contains(event.target)) menu.open = false;
  }
});
document.addEventListener("keydown", event => {
  if (event.key !== "Escape") return;
  const menu = document.querySelector("nav .more[open], #case-types[open]");
  if (menu) {
    menu.open = false;
    menu.querySelector("summary").focus();
  }
});

// Compare the current fields at quit time. A successful in-place save replaces
// the field, while a lookup or validation warning can return an unsaved draft.
function hasUnsavedText() {
  for (const field of document.querySelectorAll("textarea, input")) {
    if (field.disabled || field.readOnly || field.closest("dialog") ||
        ["hidden", "checkbox", "radio", "file", "submit"].includes(field.type)) continue;
    if (field.value !== field.defaultValue ||
        (field.value && (field.matches("#text, #message") || field.form?.querySelector(".warning")))) return true;
  }
  return false;
}

document.getElementById("quit")?.addEventListener("click", () => {
  const dialog = document.getElementById("quit-dialog");
  const warning = document.getElementById("quit-warning");
  warning.hidden = !hasUnsavedText();
  if (warning.hidden) dialog.removeAttribute("aria-describedby");
  else dialog.setAttribute("aria-describedby", warning.id);
  dialog.showModal();
});

// Run once on a new document, never on a poll or an HTMX swap. The open
// attribute keeps the startup choices available even with scripting off.
const updateDialog = document.querySelector("#update-offer, #update-finished");
if (updateDialog) {
  updateDialog.removeAttribute("open");
  if (updateDialog.hasAttribute("data-required")) {
    updateDialog.addEventListener("cancel", event => event.preventDefault());
  }
  updateDialog.showModal();
}

// Keep both buttons in place, including keyboard focus, while Medicare is busy.
const updateWait = document.getElementById("update-wait");
if (updateWait) {
  const main = updateWait.closest("main");
  const update = updateWait.querySelector("[formaction]");
  const controller = new AbortController();
  let timer = setTimeout(retryUpdate, 2000);

  function stopRetry() {
    clearTimeout(timer);
    controller.abort();
  }
  updateWait.addEventListener("submit", stopRetry);
  window.addEventListener("pagehide", stopRetry);

  async function retryUpdate() {
    if (updateWait.matches(":active")) {
      timer = setTimeout(retryUpdate, 2000);
      return;
    }
    try {
      const response = await fetch(update.formAction, {method: "POST", signal: controller.signal});
      const text = await response.text();
      if (controller.signal.aborted) return;
      if (response.status === 409) {
        main.textContent = text;
        return;
      }
      const page = new DOMParser().parseFromString(text, "text/html");
      if (page.getElementById("update-wait")) {
        timer = setTimeout(retryUpdate, 2000);
      } else if (page.querySelector("main")) {
        document.title = page.title;
        main.replaceWith(page.querySelector("main"));
      }
    } catch {
      // Leave the form usable if the request was canceled or failed.
    }
  }
}

function activateWeekday() {
  const field = document.getElementById("first-weekday");
  if (!field) return;
  document.getElementById("save-weekday").hidden = true;
  field.addEventListener("change", () => field.form.requestSubmit());
}
activateWeekday();

// The same dates can appear in two month cards. Return to the one used.
document.addEventListener("htmx:afterSettle", event => {
  if (!event.target.matches("#call-weeks, #month-report")) return;
  activateWeekday();
  const form = event.detail.requestConfig.elt;
  const overlap = document.getElementById("week-overlap");
  const control = overlap || document.getElementById(form.querySelector("select, button")?.id);
  control?.focus({preventScroll: true});
  control?.scrollIntoView({block: "nearest"});
});
