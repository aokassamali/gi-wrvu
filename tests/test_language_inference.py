"""Exercise the real Transformers cache on tiny random CPU weights, offline."""

from contextlib import nullcontext

import pytest

from giwrvu.ml import inference


def tiny_config(hf, family):
    common = {
        "vocab_size": 64,
        "num_hidden_layers": 2,
        "num_attention_heads": 2,
        "num_key_value_heads": 1,
        "hidden_size": 32,
        "intermediate_size": 48,
        "head_dim": 16,
        "pad_token_id": 0,
    }
    if family == "llama":
        cfg = hf.LlamaConfig(**common)
    elif family == "gemma":
        cfg = hf.Gemma4TextConfig(
            **common,
            global_head_dim=16,
            layer_types=["sliding_attention", "full_attention"],
            num_kv_shared_layers=0,
            hidden_size_per_layer_input=0,
            sliding_window=32,
            vocab_size_per_layer_input=64,
        )
    else:
        cfg = hf.Qwen3_5TextConfig(
            **common,
            layer_types=["linear_attention", "full_attention"],
            linear_key_head_dim=16,
            linear_value_head_dim=16,
            linear_num_key_heads=1,
            linear_num_value_heads=1,
        )

    return cfg


@pytest.mark.parametrize("family", ["llama", "qwen", "gemma"])
def test_cached_greedy_decode_matches_direct_decode(monkeypatch, family):
    torch = pytest.importorskip("torch")
    hf = pytest.importorskip("transformers")
    cfg = tiny_config(hf, family)

    class Tokens:
        pad_token_id = 0

        def pad(self, values, **kwargs):
            rows = values["input_ids"]
            width = max(map(len, rows))
            ids = torch.tensor([[0] * (width - len(row)) + row for row in rows])
            return hf.BatchEncoding(
                {"input_ids": ids, "attention_mask": ids.ne(0).long()}
            )

        def batch_decode(self, ids, **kwargs):
            assert not kwargs["skip_special_tokens"]
            return ids

    with torch.random.fork_rng(devices=[]):
        torch.random.default_generator.manual_seed(7)
        model = hf.AutoModelForCausalLM.from_config(cfg).eval()
        model.generation_config = hf.GenerationConfig(
            do_sample=False, max_new_tokens=4, pad_token_id=0, eos_token_id=[63]
        )
        batch = [[2] * 128 + [3, 4], [2] * 128 + [7, 9], [2] * 128 + [1]]
        cached = inference.generate(model, Tokens(), batch)
        monkeypatch.setattr(inference, "prefix_plan", lambda batch: (0, [], []))
        assert cached == inference.generate(model, Tokens(), batch)


def test_cpu_embedding_returns_the_requested_rows_unchanged():
    torch = pytest.importorskip("torch")
    pytest.importorskip("accelerate")
    from accelerate.hooks import AlignDevicesHook, add_hook_to_module

    table = torch.nn.Embedding(16, 4, dtype=torch.bfloat16)
    inputs = torch.tensor([[0, 2, 2], [1, 0, 5]])
    expected = table(inputs)
    add_hook_to_module(table, AlignDevicesHook(execution_device="cpu", offload=True))
    inference.keep_table_on_cpu(table)
    assert table.weight.device.type == "cpu"
    assert torch.equal(table(inputs), expected)
    assert table.weight.device.type == "cpu"


def test_gemma_loads_the_text_parameters_from_multimodal_checkpoint():
    torch = pytest.importorskip("torch")
    hf = pytest.importorskip("transformers")

    cfg = hf.Gemma4TextConfig(
        vocab_size=64,
        vocab_size_per_layer_input=64,
        num_hidden_layers=2,
        num_attention_heads=2,
        num_key_value_heads=1,
        hidden_size=32,
        intermediate_size=48,
        head_dim=16,
        global_head_dim=16,
        layer_types=["sliding_attention", "full_attention"],
        num_kv_shared_layers=0,
        hidden_size_per_layer_input=4,
        sliding_window=32,
    )
    original = hf.Gemma4ForCausalLM(cfg)
    checkpoint = {
        name.replace("model.", "model.language_model.", 1): value
        for name, value in original.state_dict().items()
        if name.startswith("model.")
    }
    checkpoint["model.vision_tower.weight"] = torch.ones(2)
    loaded, info = hf.Gemma4ForCausalLM.from_pretrained(
        None,
        config=cfg,
        state_dict=checkpoint,
        output_loading_info=True,
        key_mapping=inference.GEMMA_TEXT_KEYS,
    )
    assert not info["missing_keys"] and not info["mismatched_keys"]
    assert all(
        torch.equal(loaded.state_dict()[key], value)
        for key, value in original.state_dict().items()
    )


@pytest.mark.parametrize("family", ["llama", "qwen", "gemma"])
def test_cpu_export_reloads_without_an_adapter_or_gpu(tmp_path, family):
    torch = pytest.importorskip("torch")
    hf = pytest.importorskip("transformers")
    peft = pytest.importorskip("peft")
    from giwrvu.ml.adapters import TARGETS, attach
    from giwrvu.ml.export import merge

    kernels = inference.cpu_delta_rules() if family == "qwen" else nullcontext()
    with torch.random.fork_rng(devices=[]), kernels:
        torch.random.default_generator.manual_seed(7)
        cfg = tiny_config(hf, family)
        hf.AutoModelForCausalLM.from_config(cfg).save_pretrained(tmp_path / "base")
        base = hf.AutoModelForCausalLM.from_pretrained(
            tmp_path / "base", local_files_only=True
        )
        adapter = peft.get_peft_model(
            base,
            peft.LoraConfig(
                task_type="CAUSAL_LM",
                r=2,
                target_modules=list(TARGETS),
                init_lora_weights=False,
            ),
        ).eval()
        trainable = [n for n, p in adapter.named_parameters() if p.requires_grad]
        assert trainable and all(
            n.startswith("base_model.model.model.layers.")
            and any(f".self_attn.{target}.lora_" in n for target in TARGETS)
            for n in trainable
        )
        ids = torch.tensor([[1, 2, 3, 4]])
        before = adapter(input_ids=ids).logits
        adapter.save_pretrained(tmp_path / "adapter", save_embedding_layers=False)
        fresh = hf.AutoModelForCausalLM.from_pretrained(
            tmp_path / "base", device_map={"": "cpu"}, local_files_only=True
        )
        restored = attach(fresh, tmp_path / "adapter")
        assert all(p.device.type == "cpu" for p in restored.parameters())
        torch.testing.assert_close(before, restored(input_ids=ids).logits)
        merge(restored, tmp_path)
        reloaded = hf.AutoModelForCausalLM.from_pretrained(
            tmp_path, local_files_only=True
        )
        assert reloaded.device.type == "cpu"
        torch.testing.assert_close(
            before, reloaded(input_ids=ids).logits, atol=1e-5, rtol=1e-5
        )


def test_qwen_cpu_kernels_restore_accelerated_dispatch_even_on_error():
    pytest.importorskip("transformers")
    from inspect import unwrap

    from transformers.models.qwen3_5 import modeling_qwen3_5 as qwen

    original = qwen.torch_chunk_gated_delta_rule
    with pytest.raises(RuntimeError, match="interrupted"), inference.cpu_delta_rules():
        assert qwen.torch_chunk_gated_delta_rule is unwrap(original)
        raise RuntimeError("interrupted")
    assert qwen.torch_chunk_gated_delta_rule is original
