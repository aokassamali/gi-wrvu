import assert from "node:assert/strict";
import {test} from "node:test";
import {checkTimeouts, shouldIgnoreWorkerError} from "../scripts/web_demo_timeouts.mjs";

test("the browser check scales waits up and reports its actual deadline", t => {
  t.mock.timers.enable({apis: ["setTimeout"]});
  for (const [setting, seconds, scale] of [
    [undefined, 57, 1], ["10", 10, 1], ["150", 150, 150 / 57], ["240", 240, 240 / 57],
  ]) {
    const limit = checkTimeouts(setting);
    for (const ms of [4500, 8000, 32000]) assert.equal(limit.wait(ms), ms * scale);
    let failure;
    limit.start(message => { failure = message; });
    t.mock.timers.tick(seconds * 1000 - 1);
    assert.equal(failure, undefined);
    t.mock.timers.tick(1);
    assert.equal(failure, `Exceeded the ${seconds} second limit`);
  }
});

test("invalid time limits fail before launching Chrome", () => {
  for (const value of ["0", "-1", "slow", "1e9"]) {
    assert.throws(() => checkTimeouts(value), /DEMO_CHECK_SECONDS/);
  }
});

test("only a missing session on a detached worker or closed tab is ignored", () => {
  const missing = {code: -32001, message: "Session with given id not found."};
  assert.equal(shouldIgnoreWorkerError(missing, {detached: true}), true);
  assert.equal(shouldIgnoreWorkerError(missing, {tabClosed: true}), true);
  assert.equal(shouldIgnoreWorkerError(missing, {}), false);
  assert.equal(shouldIgnoreWorkerError({...missing, code: -32000}, {detached: true}), false);
});

// Run the real loading page against a worker whose messages we can delay.
async function openDemo(t) {
  t.mock.timers.enable({apis: ["setTimeout"]});
  const elements = {
    "#app": Object.assign(new EventTarget(), {hidden: true}),
    "#actions": {hidden: true},
    "#retry": new EventTarget(),
    "#download": {value: 0},
    "#status": {},
    "#loading": {},
  };
  globalThis.document = {querySelector: selector => elements[selector]};
  globalThis.window = new EventTarget();
  const active = {
    postMessage(_, [port]) {
      port.postMessage("/gi-wrvu/s/test");
      port.close();
    },
  };
  navigator.serviceWorker = {register() {}, addEventListener() {}, ready: {active}};
  const started = Promise.withResolvers();
  globalThis.Worker = class {
    postMessage() { started.resolve(this); }
    terminate() {}
  };
  await import(`../webdemo/shell.js?${t.name}`);
  const worker = await started.promise;
  return {
    send: data => worker.onmessage({data}),
    status: () => elements["#status"].textContent,
    actions: elements["#actions"],
    frame: elements["#app"],
  };
}

test("only new bytes extend the 30-second download wait", async t => {
  const {send, status, actions} = await openDemo(t);
  t.mock.timers.tick(29000);
  send({loaded: 1, total: 2});
  t.mock.timers.tick(29000);
  send({step: "Loading Python packages…"});
  send({loaded: 1, total: 2});
  assert.ok(actions.hidden);
  t.mock.timers.tick(1000);
  assert.match(status(), /download stopped/);
});

test("the last byte starts a two-minute wait for the practice log", async t => {
  const {send, status, actions, frame} = await openDemo(t);
  t.mock.timers.tick(10000);
  send({loaded: 2, total: 2});
  t.mock.timers.tick(20000);
  send({step: "Opening the practice cases…"});
  send({ready: true});
  t.mock.timers.tick(99999);
  assert.ok(actions.hidden);
  t.mock.timers.tick(1);
  assert.match(status(), /GI Log stopped working/);
  assert.ok(frame.hidden && !actions.hidden);
});

test("an error unpacking the final download reports an app failure", async t => {
  const {send, status} = await openDemo(t);
  send({loaded: 2, total: 2});
  send({error: "download"});
  assert.match(status(), /GI Log stopped working/);
});

test("a slow successful first page cancels the startup timeout", async t => {
  const {send, frame, actions} = await openDemo(t);
  send({loaded: 2, total: 2});
  t.mock.timers.tick(60000);
  send({ready: true});
  frame.contentDocument = {querySelector: selector => selector === "#queue"};
  frame.dispatchEvent(new Event("load"));
  t.mock.timers.tick(120000);
  assert.ok(!frame.hidden && actions.hidden);
});
