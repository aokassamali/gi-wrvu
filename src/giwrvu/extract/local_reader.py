"""Optional local text reader. No training packages, external endpoints or prompt logs."""

import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import time
from dataclasses import replace
from http.client import HTTPConnection
from pathlib import Path
from tempfile import NamedTemporaryFile

from giwrvu.catalog import CONTEXTS
from giwrvu.extract.clinical_phrases import DEVICE_ACTIONS
from giwrvu.extract.phrases import AliasIndex, split_phrases

MODEL = "giwrvu-qwen35-4b-v21-q4_k_m.gguf"
HOST = "127.0.0.1"


def model_file(folder):
    if not folder:
        return None
    path = Path(folder) / MODEL
    return path if path.is_file() and not path.is_symlink() else None


def fingerprint(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


class Protocol:
    """Match the frozen non-thinking chat template and the training field order."""

    def __init__(self, catalog, root):
        from giwrvu.ml.language import Prompts
        from giwrvu.reports.v2_metrics import suppression

        self.prompts = Prompts(catalog, root / "bench/action_sets.csv")
        self.normalize = suppression(self.prompts.lists)
        self.allowed = {
            c: {line.partition(":")[0] for line in self.prompts.lists[c].splitlines()}
            for c in CONTEXTS
        }
        index = AliasIndex(catalog)
        self.vocabulary = index.vocabulary
        # Only expand the grammar. The prompt and the suppression rules stay frozen.
        self.allowed["eus"].update(
            a.action_id
            for group in index.egd_only.values()
            for _, a in group
            if a.action_id in catalog.actions
        )
        for c in ("egd", "eus"):
            self.allowed[c].update(a for _, a in DEVICE_ACTIONS if a in catalog.actions)

    def vocabulary_for(self, text, context):
        # Explicit exam words also switch the matcher in history and plans.
        # Scan without a starting context so EGD inside EUS can supply an upper step.
        allowed = self.allowed[context].copy()
        for phrase in split_phrases(text, None, self.vocabulary):
            if phrase.context:
                allowed.update(self.allowed[phrase.context])
        if re.search(r"\begd\b", text, re.IGNORECASE):
            allowed.update(self.allowed["egd"])
        return allowed

    def request(self, text, context):
        from giwrvu.ml.language import FIELDS

        allowed = self.vocabulary_for(text, context)
        if not allowed:
            raise ValueError("No actions for this procedure type.")
        body = self.prompts.render(text, context, long=True)
        prompt = (
            "<|im_start|>user\n"
            + body
            + "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
        )
        # A GBNF terminal contains the JSON spelling of a catalog ID, quotes included.
        items = " | ".join(json.dumps(json.dumps(k)) for k in sorted(allowed))
        keys = [
            json.dumps(("{" if i == 0 else ",") + json.dumps(k) + ":")
            for i, k in enumerate(FIELDS)
        ]
        grammar = (
            "root ::= " + " group ".join(keys) + ' group "}"\n'
            'group ::= "[" (item ("," item)*)? "]"\n'
            "item ::= " + items + "\n"
        )
        return {
            "prompt": prompt,
            "grammar": grammar,
            "temperature": 0,
            "n_predict": 96,
            "cache_prompt": True,
            "stream": False,
            "seed": 7,
        }

    def decode(self, raw, context, text=""):
        from giwrvu.ml.language import parse_answer

        if not isinstance(raw, str):
            return None
        reading, invalid = parse_answer(raw, self.vocabulary_for(text, context))
        if invalid or reading.abstained:
            return None
        done = reading.actions - reading.history - reading.not_done - reading.planned
        return replace(reading, actions=frozenset(self.normalize(done, context)))


class LocalReader:
    """Own an authenticated loopback process. The OS never receives note text in argv."""

    def __init__(
        self, path, protocol, *, slots=1, timeout=25, cpu=False, cancelled=None
    ):
        self.protocol = protocol
        self.process = None
        self.timeout = timeout
        self.key = secrets.token_urlsafe(32)
        executable = shutil.which("llama-server")
        if not executable:
            raise FileNotFoundError(
                "Install llama-server to enable the AI double-check."
            )
        self.version = fingerprint(path)
        if cancelled and cancelled():
            raise InterruptedError
        with socket.socket() as sock:
            sock.bind((HOST, 0))
            self.port = sock.getsockname()[1]
        with NamedTemporaryFile("w") as token:
            token.write(self.key + "\n")
            token.flush()
            # Ignore user-wide server settings, especially logging and listen addresses.
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("LLAMA_", "HF_"))
            }
            self.process = subprocess.Popen(
                [
                    executable,
                    "-m",
                    str(path),
                    "--offline",
                    "--host",
                    HOST,
                    "--port",
                    str(self.port),
                    "--no-webui",
                    "--no-slots",
                    "--log-disable",
                    "--api-key-file",
                    token.name,
                    "-np",
                    str(slots),
                    "-c",
                    str(2048 * slots),
                    "-ngl",
                    "0"
                    if cpu
                    or (
                        platform.system() == "Darwin" and platform.machine() == "x86_64"
                    )
                    else "auto",
                    "--no-context-shift",
                    # Qwen's recurrent state cannot rewind a whole note without a
                    # checkpoint *inside* the prefix. Keep these in RAM per slot.
                    "-b",
                    "128",
                    "-ub",
                    "128",
                    "--checkpoint-min-step",
                    "128",
                    "--ctx-checkpoints",
                    "4",
                    "--cache-ram",
                    "0",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
            )
            try:
                deadline = time.monotonic() + timeout
                while self.process.poll() is None and time.monotonic() < deadline:
                    if cancelled and cancelled():
                        raise InterruptedError
                    try:
                        if self._call("/health", timeout=1).get("status") == "ok":
                            return
                    except (OSError, ValueError):
                        pass
                    time.sleep(0.08)
                raise TimeoutError("Local reader unavailable.")
            except BaseException:
                self.close()
                raise

    def _call(self, route, payload=None, timeout=None):
        if self.process.poll() is not None:
            raise OSError("Local reader stopped.")
        conn = HTTPConnection(HOST, self.port, timeout=timeout or self.timeout)
        try:
            conn.request(
                "POST" if payload else "GET",
                route,
                json.dumps(payload).encode() if payload else None,
                {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + self.key,
                },
            )
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError(f"Local reader HTTP {response.status}")
            return json.loads(response.read(65536))
        finally:
            conn.close()

    def read(self, text, context, *, slot=0):
        if context not in CONTEXTS:
            return None
        data = self._call(
            "/completion", {**self.protocol.request(text, context), "id_slot": slot}
        )
        if data.get("truncated") or data.get("stop_type") == "limit":
            return None
        return self.protocol.decode(data.get("content"), context, text)

    def close(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
