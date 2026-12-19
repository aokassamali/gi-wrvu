"""Synthetic checks for the optional local reader."""

import pytest


def test_export_uses_only_cpu_and_checks_gguf(tmp_path):
    from scripts.m6c_export import publish

    final = tmp_path / "reader.gguf"
    work = tmp_path / "candidate.gguf"
    work.write_bytes(b"bad")
    with pytest.raises(ValueError):
        publish(work, final)
    assert not final.exists()
    work.write_bytes(b"GGUF" + bytes(32))
    publish(work, final)
    assert final.read_bytes().startswith(b"GGUF")
    with pytest.raises(FileExistsError):
        publish(work, final)


def test_grammar_and_prompt_match_training_and_are_typed():
    from giwrvu.catalog import load_catalog
    from giwrvu.extract.local_reader import Protocol
    from giwrvu.settings import PROJECT_ROOT

    protocol = Protocol(load_catalog(), PROJECT_ROOT)
    payload = protocol.request("test", "colon")
    assert payload["prompt"].startswith("<|im_start|>user\nExtract actions")
    assert payload["prompt"].endswith(
        "Note: test<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
    )
    assert "colon_emr" in payload["grammar"]
    assert "ercp_stone_removal" not in payload["grammar"]
    obj = '{"done":["colon_diagnostic","colon_emr"],"history":[],"not_done":[],"planned":[]}'
    assert protocol.decode(obj, "colon").actions == {"colon_emr"}
    assert protocol.decode(obj, "ercp") is None
    assert protocol.decode('{"done":[]}', "colon") is None
    assert protocol.decode(obj.replace("colon_emr", "Z0001"), "colon") is None
    assert protocol.decode(
        obj.replace('"history":[]', '"history":["colon_emr"]'), "colon"
    ).actions == {"colon_diagnostic"}


def test_no_server_if_model_is_missing(tmp_path):
    from giwrvu.extract.local_reader import model_file

    assert model_file(tmp_path) is None
    assert model_file(tmp_path / "missing") is None
    (tmp_path / "unrelated.gguf").touch()
    assert model_file(tmp_path) is None


def test_equivalence_gate_is_inclusive_and_requires_every_row():
    from scripts.m6c_compare import passed

    assert passed(1003, 117, 1055, 155)
    assert not passed(1002, 121, 1055, 155)
    assert not passed(1055, 116, 1055, 155)
    assert not passed(1054, 155, 1054, 155)
    assert not passed(1055, 155, 1055, 154)
