"""Score the reviewed workbook only. No free text, raw replies or per-row logs."""

import csv
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from giwrvu.extract.benchmark import BenchmarkError
from giwrvu.extract.display import displayed
from giwrvu.extract.matcher import Matcher
from giwrvu.reports.benchmark_v2 import PILOT_READER, base_suppression
from giwrvu.reports.review_sheet import HEADERS
from giwrvu.settings import DEFAULT_SHEET_CONTEXTS

SHEETS = (
    "review_sheet_12.17.26.xlsx",
    "review_sheet_12_17.xlsx",
    "review_sheet_12_17.csv",
)
ALTERNATIVES = {"upper_dilation_balloon", "upper_dilation_wire"}


def _xlsx(path):
    """Read only the first worksheet. Never evaluate formulae or follow relationships."""
    with ZipFile(path) as book:

        def rich(item):
            return "".join(e.text or "" for e in item.findall(".//{*}t"))

        shared = []
        if "xl/sharedStrings.xml" in book.namelist():
            shared = [
                rich(e)
                for e in ElementTree.fromstring(book.read("xl/sharedStrings.xml"))
            ]

        def value(cell):
            if cell.get("t") == "inlineStr":
                return rich(cell)
            raw = cell.findtext("{*}v") or ""
            return shared[int(raw)] if cell.get("t") == "s" else raw

        rows = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml")).findall(
            ".//{*}row"
        )
        header = None
        for row in rows:
            values = {
                item.get("r").rstrip("0123456789"): value(item)
                for item in row.findall("{*}c")
            }
            if not any(values.values()):
                continue
            if header is None:
                header = {key: v.strip() for key, v in values.items()}
                if not set(HEADERS[:5]) <= set(header.values()):
                    raise ValueError
                continue
            yield {name: values.get(k, "") for k, name in header.items()}


def _rows(path):
    if path.suffix == ".xlsx":
        yield from _xlsx(path)
    else:
        with path.open(encoding="utf-8-sig", newline="") as f:
            yield from csv.DictReader(f, strict=True)


def _number(text):
    number = Decimal(text)
    if not number.is_finite() or number != int(number) or not 0 < number < 10**9:
        raise ValueError
    return str(int(number))


def _ids(text):
    return frozenset(s.strip() for s in text.split(";") if s.strip())


def _ratio(hits, n):
    return f"{hits}/{n} ({hits / n:.1%})" if n else "—"


def _file(folder, name):
    path = folder / name
    if path.resolve() != path:
        raise ValueError
    return path


def _reviewed(root, source):
    folder = root.resolve() / "private/review"
    options = [folder / name for name in SHEETS]
    if source is not None:
        path = root.resolve() / source
        if path not in options:
            raise BenchmarkError("Only the reviewed worksheet is allowed.")
    else:
        path = next((p for p in options if p.is_file()), None)
    if not path or _file(folder, path.name) != path:
        raise ValueError
    return folder, path


def _score(
    root,
    catalog,
    reader,
    source,
    before,
    use_saved,
    *,
    row_results=None,
    matcher=None,
    predictions=None,
):
    folder, path = _reviewed(root, source)
    answers = list(_rows(_file(folder, "review_gold_overrides.csv")))
    overrides = {_number(x["row_id"]): x for x in answers}
    if len(overrides) != len(answers):
        raise ValueError
    # These are the physician's frozen display IDs, never today's matcher.
    saved = defaultdict(dict)
    for r in _rows(_file(folder, "real_notes_predictions.csv")):
        number = _number(r["row_id"])
        if number in saved[r["reader"]]:
            raise ValueError
        prediction = _ids(r["predicted_done"])
        if not r["reader"].startswith("matcher_"):
            for role in ("history", "not_done", "planned"):
                prediction -= _ids(r.get("predicted_" + role, ""))
        saved[r["reader"]][number] = prediction
    rows = list(_rows(path))
    if predictions is not None:
        saved[reader] = predictions
    elif use_saved:
        from giwrvu.reports.comparison_v21 import saved_review

        if before:
            raise BenchmarkError("Saved v2 readings require current overrides.")
        saved[reader] = saved_review(root, reader, catalog)
    elif reader == PILOT_READER:
        if before:
            raise BenchmarkError(
                "The v2 pilot requires the current overrides and matcher."
            )
        from giwrvu.ml.pilot_v2 import reviewed

        scored = []
        for row in rows:
            i = _number(row["Row ID"])
            if (
                i in overrides
                and overrides[i]["use_for_scoring"].strip().lower() != "yes"
            ):
                continue
            scored.append(
                {
                    "id": i,
                    "text": row["Her text"],
                    "context": DEFAULT_SHEET_CONTEXTS[row["Procedure type"].strip()],
                }
            )
        saved[reader] = reviewed(root, catalog, scored)
    if isinstance(reader, str) and reader not in {
        "matcher",
        "matcher_as_coded",
        "matcher_flag_aware",
    }:
        if reader in {"tfidf", "matcher_then_tfidf", "matcher_plus_tfidf"}:
            from giwrvu.extract.reader import MatcherPlus, MatcherReader, MatcherThen
            from giwrvu.ml.tfidf import TfidfReader
            from giwrvu.ml.training import model_dir

            directory = model_dir(root)
            size = json.loads((directory / "selection.json").read_bytes())["best_size"]
            model = TfidfReader.load(directory / f"tfidf-{size}.npz")
            if reader == "tfidf":
                reader = model
            else:
                combined = (
                    MatcherPlus if reader == "matcher_plus_tfidf" else MatcherThen
                )
                reader = combined(MatcherReader(catalog), model)
        elif reader not in saved:
            raise BenchmarkError(
                "Use matcher, tfidf or a reader from the private predictions CSV."
            )
    norm = base_suppression(root, catalog)
    if matcher is None:
        matcher = Matcher(catalog)
    seen = set()
    counts = defaultdict(Counter)
    coded = defaultdict(Counter)
    pairs = Counter()
    for row in rows:
        i = _number(row["Row ID"])
        if i in seen:
            raise ValueError
        seen.add(i)
        c = DEFAULT_SHEET_CONTEXTS[row["Procedure type"].strip()]
        if i in overrides:
            review = overrides[i]
            use = review["use_for_scoring"].strip().lower()
            if use == "no":
                continue
            if use != "yes":
                raise ValueError
            keys = _ids(review["gold_text_actions"])
            ids = {
                a.removeprefix("NEW:")
                if not before and a.startswith("NEW:") and a[4:] in catalog.actions
                else a
                for a in keys
            }
            options = [norm(ids, c)]
            if i == "888" and ids & ALTERNATIVES:
                options = [norm((ids - ALTERNATIVES) | {a}, c) for a in ALTERNATIVES]
            category = review["category"].strip()
            if not re.fullmatch("[a-z][a-z0-9_]{0,48}", category):
                raise ValueError
            labels = ["Overrides", category]
        else:
            if row[HEADERS[4]].strip().casefold() not in ("y", "yes"):
                raise ValueError
            options = [saved["matcher_displayed"][i]]
            labels = ["Confirmed"]
        if before:
            baseline = saved["matcher_displayed"][i]
            secondary = saved["matcher_as_coded"][i]
        else:
            result = matcher.match(row["Her text"], c)
            baseline = displayed(result, catalog).actions
            secondary = displayed(result, catalog, as_coded=True).actions
        if not isinstance(reader, str):
            guess = reader.read(row["Her text"], c).flag_aware()
            pred = norm(
                guess.actions - guess.not_done - guess.history - guess.planned, c
            )
        elif reader == "matcher_as_coded":
            pred = secondary
        elif reader in ("matcher", "matcher_flag_aware"):
            pred = baseline
        else:
            pred = norm(saved[reader][i], c)
        if row_results is not None:
            row_results[i] = pred in options
        for label in ["Overall", *labels]:
            coded[label][secondary in options] += 1
            counts[label][pred in options] += 1
        pairs[(pred == baseline, baseline in options, pred in options)] += 1
    if not overrides.keys() <= seen or not counts:
        raise ValueError
    return counts, coded, pairs


def format_review(reader, counts, coded, pairs):
    order = ["Overall", "Confirmed", "Overrides"]
    lines = [
        "Group  Displayed Done  Matcher as coded"
        if reader == "matcher"
        else "Group  Exact match"
    ]
    for k in (*order, *sorted(counts.keys() - set(order))):
        line = f"{k}  {_ratio(counts[k][True], counts[k].total())}"
        if reader == "matcher":
            line += f"  {_ratio(coded[k][True], coded[k].total())}"
        lines.append(line)
    n = sum(q for (same, _, _), q in pairs.items() if same)
    lines += [
        f"Agreement  {_ratio(n, pairs.total())}",
        f"Right when agreeing  {_ratio(pairs[True, True, True], n)}",
        f"Disagreements  matcher only {pairs[False, True, False]}  reader only {pairs[False, False, True]}  both {pairs[False, True, True]}  neither {pairs[False, False, False]}",
    ]
    return "\n".join(lines)


def score_review(
    root, catalog, reader="matcher", source=None, *, before=False, use_saved=False
):
    try:
        return format_review(
            reader, *_score(root, catalog, reader, source, before, use_saved)
        )
    except BenchmarkError:
        raise
    except (
        ValueError,
        ArithmeticError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OSError,
        csv.Error,
        BadZipFile,
        ElementTree.ParseError,
    ) as exc:
        raise BenchmarkError(
            "Check the reviewed workbook, overrides and frozen prediction IDs in private/review/."
        ) from exc
