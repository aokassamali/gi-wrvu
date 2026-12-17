"""One atomic, local restart file per unfinished adapter."""

import os
import random

from giwrvu.extract.benchmark import BenchmarkError


def random_state(cuda):
    import numpy as np
    import torch

    # Store the NumPy array as plain values for torch.load(weights_only=True).
    name, keys, *tail = np.random.get_state()
    return {
        "python": random.getstate(),
        "numpy": (name, keys.tolist(), *tail),
        "torch": torch.get_rng_state(),
        "cuda": torch.cuda.get_rng_state_all() if cuda else [],
    }


def restore_random_state(saved):
    import numpy as np
    import torch

    random.setstate(saved["python"])
    np.random.set_state(saved["numpy"])
    torch.set_rng_state(saved["torch"])
    if saved["cuda"]:
        torch.cuda.set_rng_state_all(saved["cuda"])


def load(path, state):
    import torch

    if not path.exists():
        return {}
    saved = torch.load(path, map_location="cpu", weights_only=True)
    if (
        saved["signature"] != state["signature"]
        or saved["quantized"] != state["quantized"]
    ):
        raise BenchmarkError("Adapter restart does not match the current run.")
    return saved


def restore(saved, params, optimizer, scheduler, state):
    import torch

    if not saved:
        return
    with torch.no_grad():
        for name, p in params.items():
            p.copy_(saved["params"][name])
    optimizer.load_state_dict(saved["optimizer"])
    if "scheduler" in saved:
        scheduler.load_state_dict(saved["scheduler"])
        # This file is authoritative if a crash preceded the run JSON update.
        state.update(saved["progress"])
        restore_random_state(saved["rng"])
    else:
        # Older sweeps used a constant rate and stored only the optimizer.
        scheduler.last_epoch = int(next(iter(optimizer.state.values()))["step"])
    state.update(trained_notes=saved["offset"], steps=scheduler.last_epoch)


def save(path, state, params, optimizer, scheduler, order, cuda):
    import torch

    progress = {
        k: state[k]
        for k in ("train_seconds", "steps", "loss", "micro", "pauses")
        if k in state
    }
    payload = {
        "signature": state["signature"],
        "quantized": state["quantized"],
        "offset": state["trained_notes"],
        "params": params,
        "optimizer": optimizer.state_dict(),
        "scheduler": scheduler.state_dict(),
        "rng": random_state(cuda),
        "order": order,
        "progress": progress,
    }
    tmp = path.with_suffix(".tmp")
    try:
        with tmp.open("wb") as file:
            torch.save(payload, file)
            file.flush()
            os.fsync(file.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
