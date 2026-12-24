const defaultSeconds = 57;

export function shouldIgnoreWorkerError(error, {detached = false, tabClosed = false}) {
  return error.code === -32001 && (detached || tabClosed);
}

export function checkTimeouts(setting) {
  const seconds = Number(setting || defaultSeconds);
  if (!Number.isFinite(seconds) || seconds <= 0 || seconds * 1000 > 2 ** 31 - 1) {
    throw new Error("DEMO_CHECK_SECONDS must be a positive duration within Node's timer range");
  }
  const scale = Math.max(1, seconds / defaultSeconds);
  return {
    wait: ms => ms * scale,
    start: fail => setTimeout(() => fail(`Exceeded the ${seconds} second limit`), seconds * 1000),
  };
}
