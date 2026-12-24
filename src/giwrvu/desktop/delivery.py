"""The installed app shares one background sender. The durable queues stay on disk."""

from threading import Event, Lock, Thread
from time import monotonic

INTERVAL = 4 * 3600


class Delivery:
    def __init__(self):
        self.lock = Lock()
        self.stopped = Event()
        self.pending = {}
        self.active = None
        self.worker = None

    def open(self, sharing, messages):
        self.sharing = sharing
        self.messages = messages
        self.next_pass = monotonic()
        self.tick(self.next_pass)
        Thread(target=self._watch, daemon=True).start()

    def _watch(self):
        while not self.stopped.wait(60):
            self.tick(monotonic())

    def tick(self, when):
        if self.stopped.is_set():
            return
        if when >= self.next_pass:
            self.next_pass = when + INTERVAL
            self.sharing.start()
            self.messages.start()
        else:
            self.sharing.start(errors_only=True)

    def stop(self):
        self.stopped.set()

    def busy(self, task):
        with self.lock:
            return self.active == task or task in self.pending

    def submit(self, task, *, errors_only=False):
        with self.lock:
            if self.stopped.is_set():
                return
            if errors_only and (task == self.active or task in self.pending):
                return
            # Coalesce overlapping triggers, keeping a fresh pass after a
            # save or a token change that arrived during a slow upload.
            self.pending[task] = errors_only
            if self.worker is None:
                self.worker = Thread(target=self._run, daemon=True)
                self.worker.start()

    def _run(self):
        while True:
            with self.lock:
                if not self.pending or self.stopped.is_set():
                    self.active = self.worker = None
                    self.pending.clear()
                    return
                self.active = next(iter(self.pending))
                errors_only = self.pending.pop(self.active)
            if errors_only:
                self.active(errors_only=True)
            else:
                self.active()

    def wait(self):
        with self.lock:
            worker = self.worker
        if worker:
            worker.join(timeout=5)
