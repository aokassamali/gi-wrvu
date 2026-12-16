"""Final scoring only. Load the saved selection before opening the evaluation set."""

import json

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.reader import MatcherPlus, MatcherReader, MatcherThen
from giwrvu.ml.tfidf import TfidfReader
from giwrvu.ml.training import model_dir
from giwrvu.reports.benchmark import MODES, Report, action_bases, score
from giwrvu.reports.learning import Agreement, Comparison


class _Predictions:
    """Reuse the same predictions for scoring, fallback and agreement."""

    def __init__(self, pairs, readings):
        self.cache = dict(zip(pairs, readings, strict=True))

    def read(self, text, context=None):
        return self.cache[text, context]


def _compare(data, golden, matcher, bases, selection, models):
    with data.open(encoding="utf-8") as file:
        cases = [json.loads(line) for line in file if line.strip()]
    if not cases:
        raise BenchmarkError("The benchmark file has no cases.")
    examples = json.loads(golden.read_text(encoding="utf-8"))["cases"]
    pairs = list(
        dict.fromkeys(
            (case["text"], context)
            for case in cases + examples
            for context in (case["context"], None)
        )
    )
    first = _Predictions(pairs, (matcher.read(*pair) for pair in pairs))
    reports, agreements = {}, {}
    triggers = {
        mode: sum(
            first.read(
                case["text"], case["context"] if mode == MODES[0] else None
            ).needs_fallback
            for case in cases
        )
        for mode in MODES
    }

    def evaluate_reader(name, reader):
        report = Report(bases)
        for case in cases:
            report.read(reader, case)
        for case in examples:
            report.read(reader, case, golden=True)
        reports[name] = report

    evaluate_reader("matcher", first)
    for size, model in models.items():
        name = f"tfidf {size}"
        predictions = _Predictions(pairs, model.predict(pairs))
        evaluate_reader(name, predictions)
        if size == selection["best_size"]:
            chosen = predictions
        for mode in MODES:
            tally = Agreement()
            for case in cases:
                pair = case["text"], case["context"] if mode == MODES[0] else None
                tally.add(
                    set(case["gold_actions"]),
                    first.read(*pair).actions,
                    predictions.read(*pair).actions,
                    bases,
                )
            agreements[name, mode] = tally
    evaluate_reader("matcher_then_tfidf", MatcherThen(first, chosen))
    evaluate_reader("matcher_plus_tfidf", MatcherPlus(first, chosen))
    return Comparison(selection, reports, agreements, triggers)


def evaluate(root, catalog, data, name, size, all_sizes):
    folder = model_dir(root)
    selection = json.loads((folder / "selection.json").read_text(encoding="utf-8"))
    bases = action_bases(catalog, root / "bench/action_sets.csv")
    matcher = MatcherReader(catalog)
    golden = root / "tests/golden/golden_cases.json"
    sizes = [row["size"] for row in selection["models"]]
    if size is None:
        size = selection["best_size"]
    if size not in sizes or selection["best_size"] not in sizes:
        raise BenchmarkError("Choose a saved training size.")
    models = {
        n: TfidfReader.load(folder / f"tfidf-{n}.npz")
        for n in sizes
        if all_sizes or size == n
    }
    if all_sizes:
        return _compare(data, golden, matcher, bases, selection, models)
    reader = models[size]
    if name == "matcher_then_tfidf":
        reader = MatcherThen(matcher, reader)
    elif name == "matcher_plus_tfidf":
        reader = MatcherPlus(matcher, reader)
    return score(data, reader, golden, bases=bases)
