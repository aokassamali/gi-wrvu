"""Text-only, local generation for the optional benchmark. Never execute remote code."""

import os

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.ml.snapshots import CANDIDATES, environment, folder

MAX_ANSWER = 64


def chat(tokenizer, prompt):
    return tokenizer.apply_chat_template(
        [{"role": "user", "content": prompt}],
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )


def offline(root):
    environment(root)
    os.environ.update(
        HF_HUB_OFFLINE="1",
        TOKENIZERS_PARALLELISM="false",
        TRANSFORMERS_VERBOSITY="error",
    )


def stops(model_end, chat_end):
    tokens = model_end if isinstance(model_end, list) else [model_end]
    return sorted(set(tokens + [chat_end]) - {None})


def load(root, name, quantized):
    import torch
    from transformers import (
        AutoModelForCausalLM,
        AutoTokenizer,
        BitsAndBytesConfig,
        Gemma4ForCausalLM,
        GenerationConfig,
        Qwen3_5ForCausalLM,
    )

    path = folder(root, name)
    if (
        not (path / ".complete").exists()
        or (path / ".complete").read_text() != CANDIDATES[name].revision
    ):
        raise BenchmarkError(f"Download {name} before running it.")
    tokenizer = AutoTokenizer.from_pretrained(
        path, local_files_only=True, trust_remote_code=False, padding_side="left"
    )
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token
    cls = AutoModelForCausalLM
    if name.startswith("qwen"):
        cls = Qwen3_5ForCausalLM
    elif name.startswith("gemma"):
        cls = Gemma4ForCausalLM
    options = {}
    if quantized:
        options["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=torch.bfloat16,
        )
    model, info = cls.from_pretrained(
        path,
        local_files_only=True,
        dtype=torch.bfloat16,
        device_map={"": 0},
        output_loading_info=True,
        **options,
    )
    if info["missing_keys"] or info["mismatched_keys"]:
        raise BenchmarkError(f"Incomplete text weights for {name}.")
    model.generation_config = GenerationConfig(
        do_sample=False,
        num_beams=1,
        max_new_tokens=MAX_ANSWER,
        use_cache=True,
        eos_token_id=stops(
            model.generation_config.eos_token_id, tokenizer.eos_token_id
        ),
        pad_token_id=tokenizer.pad_token_id,
        disable_compile=True,
    )
    return model.eval(), tokenizer


def encode(tokenizer, prompts):
    rendered = [chat(tokenizer, prompt) for prompt in prompts]
    return tokenizer(rendered, add_special_tokens=False, return_attention_mask=False)[
        "input_ids"
    ]


def prefix_plan(batch):
    """Group identical padded prefixes, leaving the last 64 prompt tokens uncached."""
    width = max(map(len, batch))
    groups, originals, indices = {}, [], []
    for i, tokens in enumerate(batch):
        key = (width - len(tokens), tuple(tokens[:-64]))
        if key not in groups:
            groups[key] = len(originals)
            originals.append(i)
        indices.append(groups[key])
    return width - 64, originals, indices


def generate(model, tokenizer, batch):
    import torch

    padded = tokenizer.pad({"input_ids": batch}, padding=True, return_tensors="pt").to(
        model.device
    )
    with torch.inference_mode():
        length, originals, indices = prefix_plan(batch)
        cache = None
        if length > 0 and len(originals) < len(batch):
            mask = padded.attention_mask[originals, :length]
            positions = (mask.cumsum(-1) - 1).clamp_min(0)
            cache = model(
                input_ids=padded.input_ids[originals, :length],
                attention_mask=mask,
                position_ids=positions,
                use_cache=True,
                logits_to_keep=1,
            ).past_key_values
            cache.reorder_cache(torch.tensor(indices, device=model.device))
        outputs = model.generate(
            input_ids=padded.input_ids,
            attention_mask=padded.attention_mask,
            past_key_values=cache,
        )
    ids = outputs[:, padded.input_ids.shape[1] :].tolist()
    stops = model.generation_config.eos_token_id
    stops = set(stops if isinstance(stops, list) else [stops])
    stops.add(tokenizer.pad_token_id)
    # Do not hide generated control tokens or clean up malformed JSON.
    for row in ids:
        while row and row[-1] in stops:
            row.pop()
    return tokenizer.batch_decode(
        ids, skip_special_tokens=False, clean_up_tokenization_spaces=False
    )
