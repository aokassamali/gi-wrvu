// A routing service only. The Python worker and all data belong to the outer page.
const root = new URL("s/", self.registration.scope).pathname;
const assets = new URL("__ASSETS__/", self.registration.scope).pathname;
const expired = "__EXPIRED__";

self.addEventListener("install", event => event.waitUntil(self.skipWaiting()));
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));
self.addEventListener("message", event => {
  if (event.data === "open") event.ports[0].postMessage(root + event.source.id);
});

function closed() {
  return new Response(expired, {
    headers: {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"},
  });
}

function sessionId(path) {
  return path.startsWith(root) ? path.slice(root.length).split("/")[0] : "";
}

async function route(event, url) {
  const request = event.request;
  const source = event.clientId && await self.clients.get(event.clientId);
  const from = source && sessionId(new URL(source.url).pathname);
  const target = sessionId(url.pathname);
  if (!from && !target) return fetch(request);
  if (request.destination === "document") return closed();
  if (from && target && from !== target) return closed();
  const id = from || target;
  const owner = await self.clients.get(id);
  if (!owner || owner.frameType !== "top-level") return closed();

  // Also route absolute fetch("/...") calls by the frame that issued them.
  const prefix = root + id;
  const path = (target ? url.pathname.slice(prefix.length) || "/" : url.pathname) + url.search;
  const body = new Uint8Array(await request.arrayBuffer());
  const headers = [...request.headers].filter(([key]) =>
    ["content-type", "hx-request", "x-column-map", "accept"].includes(key));
  const channel = new MessageChannel();
  const reply = new Promise(resolve => {
    const timer = setTimeout(() => resolve(null), 10000);
    channel.port1.onmessage = event => {
      clearTimeout(timer);
      resolve(event.data);
    };
  });
  owner.postMessage({prefix, method: request.method, path, headers, body}, [channel.port2, body.buffer]);
  const response = await reply;
  channel.port1.close();
  if (!response) return closed();
  const empty = [204, 205, 304].includes(response.status) || request.method === "HEAD";
  return new Response(empty ? null : response.body, {
    status: response.status, headers: response.headers,
  });
}

self.addEventListener("fetch", event => {
  const url = new URL(event.request.url);
  // Even an expired address needs the ordinary static stylesheet and icon.
  if (url.origin !== self.location.origin || url.pathname.startsWith(assets)) return;
  if (url.pathname.startsWith(root) || (event.clientId && event.request.mode !== "navigate")) {
    event.respondWith(route(event, url).catch(closed));
  }
});
