"""Pick every hyperparameter and the winning size using validation readings only."""

import json
from importlib.metadata import version
from pathlib import Path
from tempfile import NamedTemporaryFile

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.reports.benchmark import action_bases


def model_dir(root: Path):
    path = root.resolve() / "private/models/m6b1"
    if path.resolve() != path:
        raise BenchmarkError("Use a local private/models/ directory.")
    return path


def _examples(folder, split, size=None):
    name = f"{split}-{size}" if size is not None else split
    path = folder / (name + ".jsonl")
    if path.resolve() != path:
        raise BenchmarkError("Training requires local train and validation files.")
    with path.open(encoding="utf-8") as file:
        rows = [json.loads(line) for line in file]
    if (
        not rows
        or (size is not None and len(rows) != size)
        or any(not row["id"].startswith(split + "-") for row in rows)
    ):
        raise BenchmarkError(
            "Check the split and number of notes in the learning files."
        )
    return rows


def train(root, catalog, sizes, seed):
    from giwrvu.ml.tfidf import fit

    folder = root.resolve() / "bench/out"
    models = model_dir(root)
    models.mkdir(mode=0o700, parents=True, exist_ok=True)
    bases = action_bases(catalog, root / "bench/action_sets.csv")
    validation = _examples(folder, "val")
    results = []
    for size in sorted(set(sizes)):
        examples = _examples(folder, "train", size)
        print(f"Training tfidf on {size:,} notes", flush=True)
        result, reader = fit(examples, validation, bases, seed)
        result["size"] = size
        results.append(result)
        reader.save(models / f"tfidf-{size}.npz")
        print(json.dumps(result), flush=True)
    # Exact-match counts have equal denominators in both context modes.
    best = max(results, key=lambda r: (sum(r["validation"]), -r["size"]))
    selection = {
        "seed": seed,
        "validation_cases": len(validation),
        "best_size": best["size"],
        "versions": {"numpy": version("numpy")},
        "models": results,
    }
    with NamedTemporaryFile(
        "w", encoding="utf-8", dir=models, delete_on_close=False
    ) as f:
        json.dump(selection, f, indent=2)
        f.close()
        Path(f.name).replace(models / "selection.json")
    print(f"Chosen by validation exact match: {best['size']:,} notes")
