import {loadPyodide} from "./pyodide.mjs";

const directory = new URL("./", import.meta.url);
const options = {cache: "no-store", credentials: "omit", redirect: "error"};
let handle;
let queue = Promise.resolve();
let downloading = true;

// Count decoded bytes against the sizes of the exact files in this build,
// including the WebAssembly and wheel requests made inside Pyodide.
function measure(sizes) {
  const total = Object.values(sizes).reduce((sum, size) => sum + size, 0);
  let loaded = 0;
  const download = self.fetch.bind(self);
  self.fetch = async (input, init) => {
    const url = new URL(input, directory);
    const name = url.pathname.split("/").pop();
    if (url.href !== directory.href + name || !Object.hasOwn(sizes, name)) {
      throw new Error("Unknown demo file");
    }
    const response = await download(url, {...init, ...options});
    if (!response.ok) throw new Error("Download failed");
    const stream = response.body.pipeThrough(new TransformStream({
      transform(chunk, controller) {
        loaded += chunk.byteLength;
        postMessage({loaded, total});
        controller.enqueue(chunk);
      },
    }));
    return new Response(stream, {headers: response.headers});
  };
}

async function prepare(prefix) {
  const manifest = await fetch(new URL("runtime.json", directory), options);
  if (!manifest.ok) throw new Error("Missing demo files");
  const {packages, wheels, sizes} = await manifest.json();
  measure(sizes);
  postMessage({step: "Starting Python…"});
  const py = await loadPyodide({indexURL: directory.href, packageBaseUrl: directory.href});
  postMessage({step: "Loading Python packages…"});
  await py.loadPackage(packages, {
    messageCallback() {},
    errorCallback() { throw new Error("Package download failed"); },
  });
  for (const wheel of wheels) {
    py.unpackArchive(await (await fetch(wheel)).arrayBuffer(), "wheel");
  }
  postMessage({step: "Loading GI Log…"});
  py.unpackArchive(await (await fetch("app.zip")).arrayBuffer(), "zip", {extractDir: "/app"});
  downloading = false;
  postMessage({step: "Opening the practice cases…"});
  const start = py.runPython(`
import sys
sys.path.insert(0, "/app/src")
from giwrvu.webdemo import start
start
  `);
  const today = new Date();
  const localDate = [today.getFullYear(), today.getMonth() + 1, today.getDate()]
    .map(part => String(part).padStart(2, "0")).join("-");
  handle = start(prefix, localDate);
  start.destroy();
  postMessage({ready: true});
}

async function answer({method, path, headers, body}, port) {
  const [status, fields, result] = await handle(method, path, headers, body);
  if (status >= 500) throw new Error("App failed");
  port.postMessage({status, headers: fields, body: result});
}

self.onmessage = ({data, ports}) => {
  const port = ports[0];
  queue = queue.then(() => port ? answer(data, port) : prepare(data.prefix)).catch(() => {
    port?.postMessage(null);
    postMessage({error: downloading ? "download" : "app"});
  });
};
