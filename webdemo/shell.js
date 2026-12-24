const frame = document.querySelector("#app");
const loading = document.querySelector("#loading");
const status = document.querySelector("#status");
const progress = document.querySelector("#download");
const retry = document.querySelector("#retry");
const unsupported = "This browser can't run the demo. Try a regular window with service workers and WebAssembly enabled.";
const interrupted = "The download stopped. Check your connection and try again.";
const crashed = "GI Log stopped working. Try again to open a fresh practice log.";
let worker;
let timer;
let downloading = true;

function problem(message) {
  clearTimeout(timer);
  worker?.terminate();
  worker = null;
  frame.hidden = true;
  loading.hidden = false;
  status.textContent = message;
  progress.hidden = true;
  retry.hidden = message === unsupported;
  document.querySelector("#actions").hidden = false;
}

function watch() {
  clearTimeout(timer);
  timer = downloading
    ? setTimeout(() => problem(interrupted), 30000)
    : setTimeout(() => problem(crashed), 120000);
}

async function session() {
  const sw = navigator.serviceWorker;
  await sw.register("./sw.js", {updateViaCache: "none"});
  // A hard refresh can leave the outer page uncontrolled. Only the frame
  // needs interception, and its first navigation is inside the worker's scope.
  const {active} = await sw.ready;

  // The browser assigns each document its own random client ID. The service
  // worker can find this page again by ID without keeping a session registry.
  const channel = new MessageChannel();
  const address = new Promise(resolve => {
    channel.port1.onmessage = event => resolve(event.data);
  });
  active.postMessage("open", [channel.port2]);
  return address;
}

async function openDemo() {
  if (!navigator.serviceWorker || typeof WebAssembly !== "object") {
    problem(unsupported);
    return;
  }
  watch();
  const prefix = await session();
  if (progress.hidden) return;
  worker = new Worker(new URL("worker.js", import.meta.url), {type: "module"});
  worker.onerror = event => {
    event.preventDefault();
    problem(downloading ? interrupted : crashed);
  };
  worker.onmessage = ({data}) => {
    if (data.error) {
      problem(downloading && data.error === "download" ? interrupted : crashed);
      return;
    }
    if (data.step) status.textContent = data.step;
    if (downloading && data.total && data.loaded > progress.value) {
      progress.max = data.total;
      progress.value = data.loaded;
      downloading = data.loaded < data.total;
      watch();
    }
    if (data.ready) {
      frame.addEventListener("load", () => {
        if (!worker) return;
        if (!frame.contentDocument?.querySelector("#queue")) return problem(crashed);
        clearTimeout(timer);
        loading.hidden = true;
        frame.hidden = false;
      }, {once: true});
      frame.src = prefix + "/review";
    }
  };
  navigator.serviceWorker.addEventListener("message", event => {
    if (event.data.prefix !== prefix || !worker) return;
    worker.postMessage(event.data, event.ports);
  });
  worker.postMessage({prefix});
}

retry.addEventListener("click", () => location.reload());
window.addEventListener("pagehide", () => worker?.terminate());
window.addEventListener("pageshow", event => {
  if (event.persisted) location.reload();
});
openDemo().catch(error => {
  const unavailable = ["SecurityError", "NotSupportedError", "NotAllowedError", "InvalidStateError"];
  problem(unavailable.includes(error.name) ? unsupported : interrupted);
});
