"""One pass of answer-only LoRA training. Imported only by the offline sweep."""

import json
from importlib.metadata import version
from inspect import getclosurevars
from random import Random
from time import perf_counter

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml import pause, restart
from giwrvu.ml.inference import encode
from giwrvu.ml.language import FIELDS
from giwrvu.ml.stage_a import SEED

RANK = 8
ALPHA = 16
TARGETS = ("q_proj", "v_proj")
BATCH = 8
FEED = 2


def attach(base, path):
    """Load local weights without redispatching Gemma's CPU table or the CPU export."""
    from peft import (
        LoraConfig,
        get_peft_model,
        load_peft_weights,
        set_peft_model_state_dict,
    )

    config = LoraConfig.from_pretrained(path, local_files_only=True)
    model = get_peft_model(base, config)
    weights = load_peft_weights(str(path), device="cpu", local_files_only=True)
    info = set_peft_model_state_dict(model, weights)
    if info.unexpected_keys or any("lora_" in key for key in info.missing_keys):
        raise BenchmarkError("Incomplete adapter weights.")
    return model.eval()


def note_order(n):
    order = list(range(n))
    Random(SEED).shuffle(order)
    return order


def training_order(n, seed):
    """Vary the ordering while preserving each example's seed-7 prompt mode."""
    order = note_order(n)
    if seed != SEED:
        rng = Random(seed)
        for start in (0, 1):
            positions = order[start::2]
            rng.shuffle(positions)
            order[start::2] = positions
    return order


def examples(rows, prompts, tokenizer, end, long, *, order=None):
    if order is None:
        order = note_order(len(rows))
    inputs, answers = [], []
    for i, at in enumerate(order):
        row = rows[at]
        inputs.append(
            prompts.render(row["text"], row["context"] if i % 2 else None, long=long)
        )
        answers.append(
            json.dumps({k: row["labels"][k] for k in FIELDS}, separators=(",", ":"))
        )
    targets = tokenizer(answers, add_special_tokens=False, return_attention_mask=False)[
        "input_ids"
    ]
    return list(
        zip(encode(tokenizer, inputs), [t + [end] for t in targets], strict=True)
    )


def turn_end(tokenizer, stops):
    rendered = tokenizer.apply_chat_template(
        [{"role": "user", "content": "x"}, {"role": "assistant", "content": "ANSWER"}],
        enable_thinking=False,
        tokenize=False,
    )
    suffix = rendered.rsplit("ANSWER", 1)[1].strip()
    ids = tokenizer(suffix, add_special_tokens=False)["input_ids"]
    if len(ids) != 1 or ids[0] not in stops:
        raise BenchmarkError("The training template and generation stop IDs differ.")
    return ids[0]


def collate(batch, pad):
    """Align final prompt tokens. Only the last T logits predict answer tokens."""
    width = max(len(p) for p, _ in batch)
    count = max(len(t) for _, t in batch)
    ids, masks, targets = [], [], []
    for prompt, answer in batch:
        left, right = width - len(prompt), count - len(answer)
        ids.append(([pad] * left + prompt + answer + [pad] * right)[:-1])
        masks.append(
            ([0] * left + [1] * (len(prompt) + len(answer)) + [0] * right)[:-1]
        )
        targets.append(answer + [-100] * right)
    return ids, masks, targets


def backward(model, batch, pad, denominator):
    import torch
    from torch.nn.functional import cross_entropy

    tokens, mask, labels = (
        torch.tensor(values, device=model.device) for values in collate(batch, pad)
    )
    with torch.autocast(
        "cuda", dtype=torch.bfloat16, enabled=model.device.type == "cuda"
    ):
        logits = model(
            input_ids=tokens,
            attention_mask=mask,
            position_ids=(mask.cumsum(-1) - 1).clamp_min(0),
            use_cache=False,
            logits_to_keep=labels.size(1),
        ).logits
        loss = cross_entropy(logits.flatten(0, 1), labels.flatten(), reduction="sum")
    normalized = loss / denominator
    normalized.backward()
    return normalized.detach()


def shorten(tokenizer, batch):
    """Remove whole entries only, preserving every note, chat marker and target."""
    output = []
    for prompt, target in batch:
        raw = tokenizer.decode(
            prompt, skip_special_tokens=False, clean_up_tokenization_spaces=False
        )
        header, marker, rest = raw.partition("\nAllowed actions:\n")
        actions, note, text = rest.partition("\nNote: ")
        lines = actions.splitlines()
        if marker and note and len(lines) > 1:
            reduced = (
                header + marker + "\n".join(lines[: len(lines) // 2]) + note + text
            )
            prompt = tokenizer(reduced, add_special_tokens=False)["input_ids"]
        output.append((prompt, target))
    return output


def microbatches(batch, size):
    """Minimize padding within one optimizer update, keeping its eight examples."""

    def split(items):
        return [items[i : i + size] for i in range(0, len(items), size)]

    if size == 1 or len(batch) <= size:
        return split(batch)

    def padded_tokens(groups):
        # collate pads prompts and answers separately.
        return sum(
            len(group)
            * (max(len(p) for p, _ in group) + max(len(t) for _, t in group) - 1)
            for group in groups
        )

    by_prompt = sorted(batch, key=lambda pair: (len(pair[0]), len(pair[1])))
    by_answer = sorted(batch, key=lambda pair: (len(pair[1]), len(pair[0])))
    return min((split(by_prompt), split(by_answer), split(batch)), key=padded_tokens)


def _step(model, tokenizer, batch, params, optimizer, state):
    import torch

    denominator = sum(len(answer) for _, answer in batch)
    optimizer.zero_grad(set_to_none=True)
    loss = sum(
        backward(model, group, tokenizer.pad_token_id, denominator)
        for group in microbatches(batch, state["micro"])
    )
    torch.nn.utils.clip_grad_norm_(params.values(), 1.0, error_if_nonfinite=True)
    optimizer.step()
    return loss


def record_training_path(state, offset, rules):
    """Read the implementations captured at import by the pinned Transformers dispatcher."""

    def backend(wrapper):
        impl = getclosurevars(wrapper).nonlocals.get("implementation", wrapper)
        if impl.__module__.startswith("fla."):
            return f"fla {version('fla-core')}"
        if impl.__module__.startswith("causal_conv1d"):
            return "causal_conv1d"
        return "torch"

    entry = {
        "offset": offset,
        "chunk": backend(rules.torch_chunk_gated_delta_rule),
        "recurrent": backend(rules.torch_recurrent_gated_delta_rule),
        "conv1d": backend(rules.causal_conv1d_fn),
    }
    state.setdefault("training_paths", []).append(entry)
    print("DeltaNet", entry, flush=True)


def train(base, tokenizer, run, rows, prompts, path, state, checkpoint):
    import torch
    from peft import LoraConfig, get_peft_model

    end = turn_end(tokenizer, base.generation_config.eos_token_id)
    path.mkdir(parents=True, exist_ok=True)
    resume = path / ("resume-1x8.pt" if state.get("feed_fallback") else "resume.pt")
    saved = restart.load(resume, state)
    seed = state.get("seed", SEED)
    order = saved["order"] if "order" in saved else training_order(len(rows), seed)
    data = examples(rows, prompts, tokenizer, end, run.long, order=order)
    base.requires_grad_(False)
    base.gradient_checkpointing_enable(
        gradient_checkpointing_kwargs={"use_reentrant": False}
    )
    config = LoraConfig(
        task_type="CAUSAL_LM",
        r=RANK,
        lora_alpha=ALPHA,
        lora_dropout=0,
        target_modules=list(TARGETS),
        bias="none",
    )
    model = get_peft_model(base, config).train()
    params = {name: p for name, p in model.named_parameters() if p.requires_grad}
    optimizer = torch.optim.AdamW(params.values(), lr=run.rate, weight_decay=0.0)
    # The protocol uses a constant rate. Keep its step position explicit.
    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, lambda step: 1.0)
    start = saved.get("offset", 0)
    if run.name.startswith("qwen"):
        from transformers.models.qwen3_5 import modeling_qwen3_5

        record_training_path(state, start, modeling_qwen3_5)
    state.setdefault("group_lengths_from", start)
    requested = state.setdefault("micro", FEED)
    if (
        requested not in (1, 2, 4, 8)
        or state.get("accumulation_steps", BATCH // requested) * requested != BATCH
    ):
        raise BenchmarkError("Each training update must cover eight examples.")
    state["parameters"] = sum(p.numel() for p in params.values())
    state["mean_tokens"] = sum(len(p) + len(a) for p, a in data) / len(data)
    cuda = model.device.type == "cuda"
    if not saved and seed != SEED:
        # Initialize the adapter identically, then vary training randomness only.
        torch.manual_seed(seed)
    restart.restore(saved, params, optimizer, scheduler, state)
    del saved
    if state["micro"] != requested:
        raise BenchmarkError("The unfinished adapter used a different feed size.")
    offset = start
    elapsed = state.get("train_seconds", 0)
    loss = None

    def persist():
        restart.save(resume, state, params, optimizer, scheduler, order, cuda)
        checkpoint()

    if cuda:
        torch.cuda.synchronize()
    before = perf_counter()
    while offset < len(data):
        if not pause.requested():
            batch = data[offset : offset + BATCH]
            loss = _step(model, tokenizer, batch, params, optimizer, state)
            scheduler.step()
            offset += len(batch)
        if (
            offset % 512 == 0
            or offset == len(data)
            or offset == start + BATCH
            or pause.requested()
        ):
            if cuda:
                torch.cuda.synchronize()
            elapsed += perf_counter() - before
            state.update(
                train_seconds=round(elapsed, 6),
                trained_notes=offset,
                steps=scheduler.last_epoch,
            )
            if loss is not None:
                state["loss"] = loss.item()
            pause.boundary(state, "training", offset, persist)
            print(
                f"{run.key} trained {offset}/{len(data)} · {elapsed:.3f} s · {state['peak_mib']} MiB",
                flush=True,
            )
            before = perf_counter()
    model.save_pretrained(path, save_embedding_layers=False)
    state["trained"] = True

    def finish():
        checkpoint()
        resume.unlink(missing_ok=True)

    pause.boundary(state, "training", offset, finish)
