"""The v2.1 sampler changes training wording only."""

from dataclasses import replace
from pathlib import Path
from random import Random

from giwrvu.catalog import load_catalog
from giwrvu.extract.benchmark import Phrase, _words
from giwrvu.extract.benchmark_v21 import AliasBank, alias_pool, choose


def test_alias_rules_skip_reserved_words_and_special_actions():
    cat = load_catalog(Path("sample/catalog"))
    rows = [
        replace(cat.aliases[0], context="colon", action_id=name, pattern=text)
        for name, text in [
            ("piece", "AXIOS"),
            ("piece", "lams"),
            ("piece", "Kept"),
            ("piece", "Reserved"),
            ("piece", "Other"),
            ("_indication", "ignore"),
        ]
    ]
    pools, counts = alias_pool(
        replace(cat, aliases=rows), {_words("reserved")}, {_words("other")}
    )
    assert counts == {"paired": 2, "validation": 1, "test": 1, "eligible": 1}
    assert pools["colon"]["piece"] == ["Kept"]


def test_half_by_source_not_by_pool_length():
    rng = Random(7)
    bank = [Phrase("piece", str(i), "train", False) for i in range(50)]
    drawn = [choose(rng, "piece", bank, ["ROUND"]) for _ in range(4000)]
    words = [p.phrase for p in drawn if p.tier == "alias"]
    assert 1850 < len(words) < 2150
    assert set(words) == {"ROUND", "round", "Round"}
    assert choose(rng, "piece", bank, []).tier == "train"
    assert choose(rng, "piece", [], ["ROUND"]).tier == "alias"


def test_held_out_vocabulary_stays_frozen(tmp_path):
    import shutil

    from giwrvu.extract.benchmark_v2 import Bank

    for file in Path("bench").glob("*.csv"):
        if file.name != "phrases_train.csv":
            shutil.copy(file, tmp_path)
    (tmp_path / "phrases_train.csv").write_text("action_id,context,phrase\n")
    cat = load_catalog()
    base = Bank(tmp_path, cat, "train", 7)
    mixed = AliasBank(tmp_path, cat, 7)
    assert mixed.forbidden == base.forbidden
    for pool in mixed.alias_pool.values():
        for choices in pool.values():
            assert not any(
                _words(w) in mixed.forbidden or w.lower() in {"lams", "axios"}
                for w in choices
            )
