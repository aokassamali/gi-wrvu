// Node 22, using Chromium's DevTools pipe. Only exercise the disposable demo.
import {spawn} from "node:child_process";
import {once} from "node:events";
import {mkdirSync, mkdtempSync, rmSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";

const [address, output] = process.argv.slice(2);
if (!process.env.CHROME || !address || !output) {
  console.error("Set CHROME and run node scripts/web_demo_check.mjs <site URL> <screenshot folder>");
  process.exit(1);
}
const site = new URL(address);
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
let sequence = 0;
let phase = "starting Chromium";
let buffer = "";
let fail;
const failure = new Promise((_, reject) => { fail = message => reject(new Error(message)); });
const deadline = setTimeout(() => fail("Exceeded the 57 second limit"), 57000);
chrome.on("error", error => fail("Could not start CHROME (" + error.code + ")"));
chrome.on("exit", () => fail("Chromium exited early. Check CHROME and its system libraries."));
chrome.stderr.resume();
chrome.stdio[3].on("error", () => fail("Chromium closed its debugging pipe"));

function send(method, params = {}, sessionId) {
  return new Promise((resolve, reject) => {
    const id = ++sequence;
    waiting.set(id, {resolve, reject});
    chrome.stdio[3].write(JSON.stringify({id, method, params, sessionId}) + "\0");
  });
}

function monitor(id, paused = false) {
  // A paused worker may withhold the enable replies until it resumes.
  const commands = ["Network", "Runtime", "Log"].map(domain => send(domain + ".enable", {}, id));
  if (paused) commands.push(send("Runtime.runIfWaitingForDebugger", {}, id));
  return Promise.all(commands);
}

function receive({id, result, error, method, params}) {
  if (id) {
    const job = waiting.get(id);
    waiting.delete(id);
    if (error) job.reject(new Error(error.message));
    else job.resolve(result);
  } else if (method === "Target.attachedToTarget" && params.waitingForDebugger) {
    // See downloads and exceptions inside both kinds of worker from the start.
    monitor(params.sessionId, true).catch(error => fail(error.message));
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
      return (${expression});
    })()`;
    const r = await call("Runtime.evaluate", {expression: script, returnByValue: true});
    if (r.exceptionDetails) throw new Error("Could not use a page control");
    return r.result.value;
  }
  async function until(condition, label, timeout = 4500) {
    const end = Date.now() + timeout;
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
  async function shot(name) {
    const {data} = await call("Page.captureScreenshot", {format: "png"});
    writeFileSync(join(output, name + "-" + width + ".png"), Buffer.from(data, "base64"));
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
      [...document.querySelectorAll("header > *")].reduce((n, node) =>
        n + Math.round(node.offsetHeight / parseFloat(getComputedStyle(node).lineHeight)), 0) <= 3`),
      "Incomplete progress, missing app styles or banner over three lines");
    await shot("review");
    return prefix;
  }
  async function go(path) {
    phase = width + " px " + path;
    const url = new URL(prefix + path, site).href;
    await js(`(d.previousPage = true, frame.src = ${JSON.stringify(url)})`);
    await until(`!d?.previousPage && w?.location.href === ${JSON.stringify(url)} && d?.readyState === "complete"
      && d.title.startsWith("GI Log ·") && d.body.textContent.includes("Practice values")`, path);
    check(await js(`!find(".give-feedback, #quit, .tour-offer, .banner, [href*='/feedback']")
      && [...d.querySelectorAll("[href],[action],[src],[hx-post],[hx-get]")].every(node =>
        ["href","action","src","hx-post","hx-get"].every(key => {
          const url = node.getAttribute(key);
          return !url?.startsWith("/") || url.startsWith(${JSON.stringify(prefix + "/")});
        }))`), "Found a hidden control or a link outside this tab");
  }

  const open = () => call("Page.navigate", {url: site.href});
  return {js, until, shot, go, load, open, call, targetId, width};
}

async function checkStartup() {
  phase = "starting eight tabs in a fresh profile";
  // Attach to blank tabs first so debugger setup won't change the spacing.
  const tabs = await Promise.all(Array.from({length: 8}, () => tab(1280)));
  await Promise.all(tabs.map(async ({open, until, targetId}, index) => {
    await delay(index * 15);
    await open();
    await until(`document.querySelector("#status") &&
      document.querySelector("#status").textContent !== "Opening the demo…"`,
      "tab " + (index + 1) + " to start loading", 8000);
    await send("Target.closeTarget", {targetId});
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

async function checkCase({width, go, js, until, shot}, other) {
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
  const click = async selector => {
    await until(`find('${selector}')?.getClientRects().length && !find(".htmx-settling")`, selector);
    await js(`find('${selector}').click()`);
  };
  await js(`find("${card} .compact").open = true`);
  await click(card + ' .ask button[name=count][value="1"]');
  await until(`find("${card} .answer-row") && find("${card} [data-confirm]")`, "the answer");
  await click(card + " [data-confirm]");
  const confirmed = `find("${card}")?.dataset.group === "confirmed"`;
  await until(confirmed, "confirmation");
  await go("/summary");
  check(await js('find(".summary-stats > div:nth-child(3) strong").textContent === "1"'),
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

async function run() {
  await checkStartup();
  phase = "opening two demos";
  const a = await tab(1280);
  const b = await tab(390);
  await Promise.all([a.open(), b.open()]);
  const [first, second] = await Promise.all([a.load(), b.load()]);
  check(first !== second, "Two tabs have the same address");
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
  phase = "opening an address from a closed tab";
  await send("Target.closeTarget", {targetId: b.targetId});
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
