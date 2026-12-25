// Node 22, using Chromium's DevTools pipe. Only exercise the disposable demo.
import {spawn} from "node:child_process";
import {once} from "node:events";
import {mkdirSync, mkdtempSync, rmSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {checkTimeouts, shouldIgnoreWorkerError} from "./web_demo_timeouts.mjs";

const [address, output, part = "all"] = process.argv.slice(2);
if (!process.env.CHROME || !address || !output || !["all", "core", "summary", "tour"].includes(part)) {
  console.error("Set CHROME and run node scripts/web_demo_check.mjs <site URL> <screenshot folder> [core|summary|tour]");
  process.exit(1);
}
const site = new URL(address);
const limit = checkTimeouts(process.env.DEMO_CHECK_SECONDS);
const includes = name => part === "all" || part === name;
const confirmedCount = 'Number(find(".summary-stats > div:nth-child(3) strong").textContent.replaceAll(",", ""))';
const install = "https://github.com/aokassamali/gi-wrvu/blob/main/docs/INSTALL.md";
if (!site.pathname.endsWith("/")) site.pathname += "/";
if (site.pathname === "/") site.pathname = "/gi-wrvu/";
mkdirSync(output, {recursive: true});
const profile = mkdtempSync(join(tmpdir(), "gi-log-chrome-"));
const chrome = spawn(process.env.CHROME, [
  "--headless", "--remote-debugging-pipe", "--disable-background-networking",
  "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
  "--no-first-run", "--disable-dev-shm-usage", "--user-data-dir=" + profile,
  "about:blank",
], {stdio: ["ignore", "ignore", "pipe", "pipe", "pipe"]});

const waiting = new Map();
const detachedSessions = new Set();
const closingTabSessions = new Set();
let screenshotQueue = Promise.resolve();
let sequence = 0;
let phase = "starting Chromium";
let buffer = "";
let fail;
const failure = new Promise((_, reject) => { fail = message => reject(new Error(message)); });
const deadline = limit.start(message => {
  const now = performance.now();
  const pending = Array.from(waiting.values(), ({method, started}) =>
    `${method} (${Math.round(now - started)} ms)`);
  fail(`${message}. Pending Chromium calls: ${pending.join(", ") || "none"}`);
});
chrome.on("error", error => fail("Could not start CHROME (" + error.code + ")"));
chrome.on("exit", () => fail("Chromium exited early. Check CHROME and its system libraries."));
chrome.stderr.resume();
chrome.stdio[3].on("error", () => fail("Chromium closed its debugging pipe"));

function send(method, params = {}, sessionId) {
  return new Promise((resolve, reject) => {
    const id = ++sequence;
    waiting.set(id, {resolve, reject, method, started: performance.now()});
    chrome.stdio[3].write(JSON.stringify({id, method, params, sessionId}) + "\0");
  });
}

function monitor(id, worker) {
  // A paused worker may withhold the enable replies until it resumes.
  const commands = ["Network", "Runtime", "Log"].map(domain => send(domain + ".enable", {}, id));
  if (!worker) return Promise.all(commands);
  commands.push(send("Runtime.runIfWaitingForDebugger", {}, id));
  // Handle each reply separately so a vanished worker cannot mask another error.
  return Promise.all(commands.map(command => command.catch(error => {
    if (shouldIgnoreWorkerError(error, {
      detached: detachedSessions.has(id),
      tabClosed: closingTabSessions.has(worker.parentSessionId),
    })) return;
    throw error;
  })));
}

function receive({id, result, error, method, params, sessionId}) {
  if (id) {
    const job = waiting.get(id);
    waiting.delete(id);
    if (error) job.reject(Object.assign(new Error(error.message), {code: error.code}));
    else job.resolve(result);
  } else if (method === "Target.detachedFromTarget") {
    detachedSessions.add(params.sessionId);
  } else if (method === "Target.attachedToTarget" && params.waitingForDebugger) {
    // See downloads and exceptions inside both kinds of worker from the start.
    monitor(params.sessionId, {parentSessionId: sessionId}).catch(error => fail(error.message));
  } else if (method === "Network.requestWillBeSent" || method === "Network.webSocketCreated") {
    const url = new URL(params.request?.url ?? params.url);
    if (url.protocol === "data:" || url.protocol === "blob:") return;
    if (url.origin !== site.origin) fail("Request outside the site to " + url.origin);
  } else if (method === "DOMStorage.domStorageItemAdded" || method === "DOMStorage.domStorageItemUpdated") {
    fail("The demo wrote to browser storage");
  } else if (method === "Runtime.exceptionThrown") {
    fail("Uncaught browser exception at line " + (params.exceptionDetails.lineNumber + 1));
  } else if (method === "Log.entryAdded" && params.entry.level === "error") {
    fail("Browser error from " + params.entry.source + " at line " + (params.entry.lineNumber ?? "?"));
  } else if (method === "Runtime.consoleAPICalled" && params.type === "error") {
    fail("The demo wrote a console error");
  }
}

chrome.stdio[4].setEncoding("utf8").on("data", chunk => {
  buffer += chunk;
  let end;
  while ((end = buffer.indexOf("\0")) !== -1) {
    receive(JSON.parse(buffer.slice(0, end)));
    buffer = buffer.slice(end + 1);
  }
});

function check(value, message) {
  if (!value) throw new Error(message);
}

async function tab(width) {
  const {targetId} = await send("Target.createTarget", {url: "about:blank"});
  const {sessionId} = await send("Target.attachToTarget", {targetId, flatten: true});
  const call = (name, params) => send(name, params, sessionId);
  await monitor(sessionId);
  await call("Target.setAutoAttach", {
    autoAttach: true, waitForDebuggerOnStart: true, flatten: true,
    filter: [{type: "worker"}, {type: "service_worker"}, {exclude: true}],
  });
  await call("Page.enable");
  await call("DOMStorage.enable");
  await call("Emulation.setDeviceMetricsOverride", {
    width, height: 900, deviceScaleFactor: 1, mobile: width === 390,
  });

  async function js(expression) {
    const script = `(() => {
      const frame = document.querySelector("#app"), d = frame?.contentDocument;
      const w = frame?.contentWindow, find = selector => d?.querySelector(selector);
      const all = selector => [...d.querySelectorAll(selector)];
      return (${expression});
    })()`;
    const r = await call("Runtime.evaluate", {expression: script, returnByValue: true});
    if (r.exceptionDetails) throw new Error("Could not use a page control");
    return r.result.value;
  }
  async function until(condition, label, timeout = 4500) {
    const end = Date.now() + limit.wait(timeout);
    while (Date.now() < end) {
      const state = await js(`document.querySelector("#actions:not([hidden])")
        ? document.querySelector("#status").textContent : Boolean(${condition})`).catch(error => {
          if (/context (was destroyed|with specified id)/i.test(error.message)) return false;
          throw error;
        });
      if (state === true) return;
      if (typeof state === "string") throw new Error(state);
      await delay(50);
    }
    throw new Error("Timed out waiting for " + label);
  }
  function shot(name) {
    // Chromium can stall a background capture. Keep activation and capture together.
    screenshotQueue = screenshotQueue.then(async () => {
      await send("Target.activateTarget", {targetId});
      const {data} = await call("Page.captureScreenshot", {format: "png"});
      writeFileSync(join(output, name + "-" + width + ".png"), Buffer.from(data, "base64"));
    });
    return screenshotQueue;
  }
  async function click(selector) {
    const control = `find(${JSON.stringify(selector)})`;
    await until(`${control}?.getClientRects().length && !find(".htmx-settling")`, selector);
    await js(`${control}.click()`);
  }

  let prefix;
  async function load() {
    await until(`frame && !frame.hidden && d?.readyState === "complete" && find("#queue .card")
      && !w.location.pathname.startsWith(${JSON.stringify(prefix ?? "/unused/")} + "/")`,
      "the practice log", 32000);
    prefix = await js('w.location.pathname.replace(/\\/review$/, "")');
    check(prefix.startsWith(site.pathname + "s/"), "Missing tab address");
    check(await js(`document.querySelector("progress").position === 1 &&
      w.getComputedStyle(d.documentElement).getPropertyValue("--ink") &&
      document.querySelector('header a[target="_blank"]')?.href === "${install}" &&
      document.querySelector("header a").textContent === "Get GI Log for Mac" &&
      document.documentElement.scrollWidth <= innerWidth &&
      [...document.querySelectorAll("header > :not(a)")].reduce((n, node) =>
        n + Math.round(node.offsetHeight / parseFloat(getComputedStyle(node).lineHeight)), 0) <= 3`),
      "Check loading progress, app styles, install link and three-line warning");
    check(await js(`find(".tour-offer .primary")?.textContent === "Start tour" &&
      find(".tour-offer [formaction]")?.textContent === "No thanks" &&
      !find(".files-warning")`), "Missing tour offer or unexpected files warning");
    if (includes("core")) await shot("review");
    return prefix;
  }
  async function go(path) {
    phase = width + " px " + path;
    const url = new URL(prefix + path, site).href;
    await js(`(d.previousPage = true, frame.src = ${JSON.stringify(url)})`);
    await until(`!d?.previousPage && w?.location.href === ${JSON.stringify(url)} && d?.readyState === "complete"
      && d.title.startsWith("GI Log ·") && d.body.textContent.includes("Practice values")`, path);
    check(await js(`!find(".give-feedback, #quit, .files-warning, .banner, [href*='/feedback']")
      && [...d.querySelectorAll("[href],[action],[src],[hx-post],[hx-get]")].every(node =>
        ["href","action","src","hx-post","hx-get"].every(key => {
          const url = node.getAttribute(key);
          return !url?.startsWith("/") || url.startsWith(${JSON.stringify(prefix + "/")});
        }))`), "Found a hidden control or a link outside this tab");
  }

  const open = () => call("Page.navigate", {url: site.href});
  function close() {
    closingTabSessions.add(sessionId);
    return send("Target.closeTarget", {targetId});
  }
  return {js, until, click, shot, go, load, open, close, call, targetId, width};
}

async function checkStartup() {
  phase = "starting eight tabs in a fresh profile";
  // Attach to blank tabs first so debugger setup won't change the spacing.
  const tabs = await Promise.all(Array.from({length: 8}, () => tab(1280)));
  await Promise.all(tabs.map(async ({open, until, close}, index) => {
    await delay(index * 15);
    await open();
    await until(`document.querySelector("#status") &&
      document.querySelector("#status").textContent !== "Opening the demo…"`,
      "tab " + (index + 1) + " to start loading", 8000);
    await close();
  }));
  console.log("Eight overlapping launches passed");
}

const pages = [
  "/review?case_id=1&move=edit", "/review/1/delete", "/month", "/month/print",
  "/summary", "/summary/pay", "/summary/hospital", "/summary/weeks", "/summary/detail",
  "/summary/print", "/settings", "/settings?section=contract", "/settings?section=coding",
  "/settings?section=advanced", "/help", "/guide", "/accuracy", "/visits", "/credentials",
  "/credentials/new", "/credentials/education", "/credentials/reimbursements", "/credentials/ledger",
];

async function checkPages({go, js, until}) {
  for (const path of pages) await go(path);
  await go("/month/lines");
  // Exercise the app's root-relative fetches and history.replaceState.
  await js(`(() => {
    const picker = find("#hospital-file"), files = new w.DataTransfer();
    files.items.add(new w.File(["service_date,code,units,wrvu\\n2099-01-05,Z0001,1,1.00"], "sample.csv"));
    picker.files = files.files;
    picker.dispatchEvent(new w.Event("change"));
  })()`);
  await until('find("#hospital-mapping")', "column mapping");
  await js('find("#hospital-mapping button").click()');
  await until(`find("#hospital-results [role=status]") &&
    w.location.pathname === new URL(frame.src).pathname && w.location.search === "?period=2099-01"`,
    "the imported report in this tab");
}

async function checkCase({width, go, js, until, click, shot}, other) {
  await go("/summary");
  const before = await js(confirmedCount);
  await go("/add");
  phase = width + " px adding a case";
  await js(`(() => {
    find("#text").value = "ERCP with stent exchange in the common bile duct and brushings of a stricture";
    find("#text").dispatchEvent(new w.Event("input", {bubbles:true}));
    find("[name=context]").value = "ercp";
    find("#intake button[value=save]").click();
  })()`);
  await until('find("#queue") && w.location.search.includes("case_id=") && d.readyState === "complete"',
    "the new draft");
  const key = await js('new URL(w.location).searchParams.get("case_id")');
  check(/^\d+$/.test(key), "Missing draft number");
  const card = "#case-" + key;
  await js(`find("${card} .compact").open = true`);
  await click(card + ' .ask button[name=count][value="1"]');
  await until(`find("${card} .answer-row") && find("${card} [data-confirm]")`, "the answer");
  await click(card + " [data-confirm]");
  const confirmed = `find("${card}")?.dataset.group === "confirmed"`;
  await until(confirmed, "confirmation");
  await go("/summary");
  check(await js(confirmedCount) === before + 1,
    "Confirmation did not count in Summary");
  await shot("summary");
  await other.go("/review");
  check(await other.js(`!find("${card}")`), "Case leaked to the other tab");
  await go("/review");
  phase = width + " px editing, undoing and deleting";
  await js(`find("${card} .compact").open = true`);
  await click(card + " [data-toggle=edit]");
  await js(`find("${card} .editor textarea").value = "EGD | biopsy"`);
  await click(card + " .editor button[value=save]");
  await until(`find("${card} .summary-text")?.textContent === "EGD | biopsy" && !(${confirmed})`,
    "the saved edit");
  await shot("edit");
  await click("[data-undo]");
  await until(confirmed + ` && find("${card} .summary-text").textContent.startsWith("ERCP")`, "Undo");
  await js(`find("${card} .compact").open = true`);
  await click(card + " form[method=get] button.danger");
  await click(card + " .delete-case button.danger");
  await until(`find("#queue") && !find("${card}") && w.location.search.includes("move=open")`,
    "permanent deletion");
}

const fits = 'd.documentElement.scrollWidth <= w.innerWidth';
const totalCredit = 'Number(find(".summary-stats strong").textContent.replaceAll(",", ""))';

async function checkTypesAndPages({js, click, until}) {
  const snapshot = () => js(`({
    totals: find(".summary-stats").textContent,
    pace: find(".pace").textContent,
    count: Number(find("#cases-title span").textContent.replaceAll(",", "")),
    rows: all("[data-case-row]").map(row => row.cells[2].textContent),
    bars: all(".credit-bars li").map(bar => ({
      amount: Number(bar.querySelector("strong").textContent.replaceAll(",", "")),
      parts: bar.querySelector(".bar-parts").textContent.trim(),
      segments: bar.querySelectorAll("rect").length
    }))
  })`);
  const before = await snapshot();
  await click("#case-types summary");
  async function choose(id, label) {
    await click("#type-" + id);
    await until(`find("#case-types[open] summary")?.textContent.trim() === ${JSON.stringify(label)}
      && !find(".htmx-settling")`, label);
    check(await js(fits), "Case type menu is too wide");
  }
  await choose("colon", "Colonoscopy");
  await choose("egd", "Colonoscopy, EGD");
  const filtered = await snapshot();
  const types = new Set(["Colonoscopy", "EGD"]);
  check(filtered.totals === before.totals && filtered.pace === before.pace,
    "Type filter changed totals or pace");
  check(filtered.count < before.count && filtered.rows.length === 10 &&
    filtered.rows.every(type => types.has(type)) && new Set(filtered.rows).size === 2,
    "Cases did not follow both types");
  check(filtered.bars.length === before.bars.length && before.bars.every(({parts}, i) => {
    const selected = [...parts.matchAll(/(Colonoscopy|EGD) ([\d,.]+) wRVUs/g)];
    const sum = selected.reduce((n, match) => n + Number(match[2].replaceAll(",", "")), 0);
    const bar = filtered.bars[i];
    return bar.amount === sum && bar.segments === selected.length &&
      bar.parts === (selected.map(match => match[0]).join(" · ") || "No credit");
  }), "Filtered chart disagrees with the original breakdown");
  await choose("all", "All case types");
  check(JSON.stringify(await snapshot()) === JSON.stringify(before), "All did not restore Summary");
  await click("#case-types summary");

  const pages = Math.ceil(before.count / 10);
  const page = (number, size) => `d?.readyState === "complete" &&
    find(".case-pages .choices span")?.textContent === "Page ${number} of ${Math.ceil(before.count / size)}" &&
    find("#row-size").value === "${size}" && all("[data-case-row]").length === ${size}`;
  check(await js(page(1, 10)), "Expected ten cases on page one");
  const first = await js('find("[data-case-row]").id');
  await click('.case-pages a[aria-label="Next page"]');
  await until(page(2, 10), "page two");
  check(await js(`${fits} && !find("#${first}")`), "Next page is too wide or repeated the first case");
  await js(`(() => {
    const rows = find("#row-size");
    rows.value = "25";
    rows.dispatchEvent(new w.Event("change", {bubbles: true}));
  })()`);
  await until(page(1, 25), "25 rows on page one");
  check(Math.ceil(before.count / 25) < pages && await js(`${fits} && find("[data-case-row]").id === "${first}"`),
    "Changing Rows did not shorten the page list or restore the first case");
}

async function checkWeeks({js, go, click, until}) {
  const before = await js(totalCredit);
  // Center on the previous month so both Mondays fit, even early in a month.
  const month = await js('find("#case-action [name=month]").value');
  const previous = new Date(month + "-01T00:00:00Z");
  previous.setUTCMonth(previous.getUTCMonth() - 1);
  const calendar = "/summary/weeks?period=contract&calendar=" + previous.toISOString().slice(0, 7);
  await go(calendar);
  const marked = 'new Set(all(".call-row[aria-pressed=true]").map(row => row.form.elements.week_start.value)).size';
  const rate = await js('Number(find("#call-value").value)');
  check(rate === 8 && await js(`${fits} && ${marked} === 2`), "Check the two marked weeks and value");
  const week = await js('find(".call-row[value=add]").id');
  for (const [operation, count] of [["remove", 3], ["add", 2]]) {
    await click("#" + week);
    await until(`find("#${week}")?.value === "${operation}" && !find(".htmx-settling")`, count + " weeks");
    check(await js(`${fits} && ${marked} === ${count}`), "Check the updated calendar");
    await go("/summary?period=contract");
    check(await js(`${fits} && ${totalCredit} === ${before + (count - 2) * rate}`),
      "Summary did not reflect the call week");
    if (count === 3) await go(calendar);
  }
}

async function checkHospital({js, go, click, until}) {
  const bars = await js(`all(".credit-bars .hospital-bar").map(bar => ({
    month: bar.closest("li").querySelector("span").textContent,
    gray: w.getComputedStyle(bar).fill === "rgb(115, 125, 137)" && bar.getBoundingClientRect().width > 0
  }))`);
  await go("/summary/hospital?period=contract");
  const rows = await js(`all(".hospital-row.reported").map(row => ({
    month: row.querySelector("h3").textContent.replace(/^([A-Za-z]{3})[a-z]+/, "$1"),
    values: [...row.querySelectorAll(".hospital-measure strong")].map(el =>
      parseFloat(el.textContent.replaceAll(",", "")))
  }))`);
  check(rows.length === 3 && bars.length === 3 &&
    bars.every((bar, i) => bar.gray && bar.month === rows[2 - i].month),
    "Expected a gray bar for each reported month");
  const gaps = rows.map(({values}) => values[0] - values[1]);
  const sentence = await js('find(".hospital-result").textContent.trim().replace(/\\s+/g, " ")');
  check(gaps[0] === 0 && gaps[1] === 0 && gaps[2] > 0 &&
    sentence === `The hospital has ${gaps[2].toFixed(2)} fewer wRVUs than your log` && await js(fits),
    "Hospital check is too wide or disagrees with the monthly gaps");
  const id = await js('find(".hospital-row:not(.reported) .hospital-editor[open]").closest("article").id');
  await js(`(() => {
    const fields = find("#${id} form").elements;
    fields.case_count.value = "2";
    fields.wrvu.value = "4.50";
  })()`);
  await click("#" + id + " form button");
  await until(`d?.readyState === "complete" && find("#${id}.reported")`, "new hospital report");
  check(await js(`${fits} && all(".hospital-row.reported").length === 4 &&
    find("#${id} [name=case_count]").value === "2" &&
    all("#${id} .hospital-measure strong")[1].textContent === "4.50 wRVUs"`),
    "New hospital figures did not fit or save in their month");
}

async function checkReports(current) {
  const {width, go, js, shot} = current;
  for (const period of ["month", "quarter", "half", "year", "contract"]) {
    await go("/summary?period=" + period);
    check(await js(`${fits} && find(".summary-heading [aria-current=true]") &&
      find(".pace") && find(".summary-stats > div:last-child strong").textContent === "10"`),
      "Summary is too wide or missing practice data");
    // A month can open before its first working day.
    if (period !== "month") check(await js(confirmedCount) > 0, "Missing history");
    const value = await js('find(".summary-stats > div:nth-child(2) strong").textContent');
    await shot("summary-" + period);
    if (period === "quarter") {
      check(await js(`find('.credit-bars[aria-label="Weekly wRVUs"]') && !find(".hospital-bar")`),
        "Quarter should show weekly bars without hospital totals");
    }
    if (period === "contract") {
      await checkTypesAndPages(current);
      await checkWeeks(current);
      await checkHospital(current);
    }
    await go("/summary/pay?period=" + period);
    check(await js(`${fits} && [...d.querySelectorAll(".ledger h2")].some(heading =>
      heading.textContent === "Performance pay" &&
      heading.nextElementSibling.querySelector("strong").textContent === ${JSON.stringify(value)})`),
      "Pay is too wide or disagrees with Summary");
    await shot("pay-" + period);
  }
  console.log(width + " px Summary and Pay passed for all five periods");
}

async function checkTour({go, js, until, click, shot}) {
  await go("/review");
  // During the tour HTMX is off. Wait for the new document even when
  // an answer or edit returns to the same URL and step.
  async function advance(selector, step) {
    phase = "tour step " + step;
    await js("d.previousPage = true");
    await click(selector);
    await until(`!d?.previousPage && d?.readyState === "complete" &&
      find("#tour progress")?.value === ${step}`, phase);
    check(await js(`!find(".files-warning") &&
      !/your own log|leave demo|give feedback/i.test(d.body.innerText)`), "Unexpected tour message");
  }
  const next = '#tour form[action$="/next"] button';
  const save = '.editor button[value=save]';
  await advance(".tour-offer .primary", 1);
  await advance("#intake button[value=save]", 2);
  await advance(next, 3);
  await shot("tour-question");
  await advance('.ask:not([hidden]) button[value=different]', 3);
  await advance('.ask:not([hidden]) button[value=same]', 3);
  await advance(next, 4);
  await click("[data-toggle=edit]");
  await js('find(\'.editor input[name^="units_"]\').value = "2"');
  await advance(save, 4);
  await click("[data-toggle=edit]");
  await advance(".editor button[value=reset]", 4);
  await advance(save, 5);
  await advance("[data-confirm]", 5);
  await advance("[data-undo]", 6);
  await advance("#ready-group button", 7);
  await advance('nav a[href$="/summary"]', 8);
  check(await js(confirmedCount) > 0, "Tour confirmation missing from Summary");
  await advance("nav .help-link", 8);
  check(await js(`find('#tour a[target="_blank"]')?.href === "${install}" &&
    find('#tour form[action$="/end"] button')?.textContent === "Keep exploring"`), "Missing tour finish");
  await shot("tour-help");
  await click('#tour form[action$="/end"] button');
  await until('d?.readyState === "complete" && !find("#tour") && find("#queue")', "return to Review");
  console.log("Eight-step tour passed");
}

async function run() {
  if (includes("core")) await checkStartup();
  phase = "opening the demo";
  const a = await tab(1280);
  if (part === "tour") {
    await a.open();
    await a.load();
    return checkTour(a);
  }
  const b = await tab(390);
  await Promise.all([a.open(), b.open()]);
  const [first, second] = await Promise.all([a.load(), b.load()]);
  check(first !== second, "Two tabs have the same address");
  if (includes("summary")) {
    for (const current of [a, b]) {
      await send("Target.activateTarget", {targetId: current.targetId});
      await checkReports(current);
      // Restore the original row size and reports before the case and tour checks.
      if (includes("core")) {
        await current.call("Page.reload");
        await current.load();
      }
    }
  }
  if (!includes("core")) return;
  for (const [current, other] of [[a, b], [b, a]]) {
    await send("Target.activateTarget", {targetId: current.targetId});
    await checkPages(current);
    await checkCase(current, other);
    console.log(current.width + " px passed");
  }
  phase = "reloading normally and with a hard refresh";
  await Promise.all([a.call("Page.reload"), b.call("Page.reload", {ignoreCache: true})]);
  const [reloaded, refreshed] = await Promise.all([a.load(), b.load()]);
  check(reloaded !== first && refreshed !== second, "Reload reused a tab address");
  for (const current of [a, b]) {
    await current.go("/month/lines");
    check(await current.js('!find("[name=period]")'), "Reload kept the imported report");
  }
  if (includes("tour")) {
    await send("Target.activateTarget", {targetId: a.targetId});
    await checkTour(a);
  }
  phase = "opening an address from a closed tab";
  await b.close();
  await a.call("Page.navigate", {url: new URL(refreshed + "/review", site).href});
  await a.until(`document.title === "GI Log demo closed" && document.body.innerText.includes("Start again")`,
    "the closed-tab message");
  await a.shot("closed");
  console.log("Reload, hard refresh, isolation and closed address passed");
}

try {
  await Promise.race([failure, run()]);
} catch (error) {
  console.error("Failed while " + phase + ". " + error.message);
  process.exitCode = 1;
} finally {
  clearTimeout(deadline);
  try {
    if (chrome.pid && chrome.exitCode === null && chrome.signalCode === null) {
      const exited = once(chrome, "exit");
      chrome.kill("SIGKILL");
      await exited;
    }
    rmSync(profile, {recursive: true, force: true, maxRetries: 3});
  } catch (error) {
    console.warn("Could not clean up the temporary Chromium profile (" + error.code + ").");
  }
}
