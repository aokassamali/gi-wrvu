# M6a · Reader benchmark

## What changed

- `bench build` draws weighted action sets, phrases, note styles and six optional distractors from the supplied inputs.
- `bench score` runs the existing matcher with and without procedure type. Each prediction is scored in two views.
- The report includes breakdowns, per-action results, the top 30 confusions per run and 60 failed examples across six styles.
- `bench agree` prints two counts. `review-sheet` and `review-import` collect physician feedback under `private/`.
- Generated benchmark notes and reports stay in the ignored `bench/out/` directory. No new dependencies were needed.

## Run

From the repository root with Python 3.12 and uv installed, run

```sh
uv sync --locked
uv run giwrvu bench build --split test --n 5000 --seed 7 --out bench/out/test.jsonl
uv run giwrvu bench score --reader matcher --data bench/out/test.jsonl --out bench/out/report-matcher.md
```

All 74 sets had test wording. The 146 held-out phrases passed the exact alias check across all actions. Seed 7 reproduced identical notes and reports in a clean clone.

The independent probability switches are `--history 0.15`, `--not-done 0.10`, `--planned 0.10`, `--size 0.25`, `--filler 0.20` and `--typo 0.10`. Set a switch to zero to disable it. The file records only distractors actually used. Action distractors need a distinct, available action in the same context.

To check the training split without training a model, run

```sh
uv run giwrvu bench build --split train --n 50 --seed 7 --out bench/out/train-smoke.jsonl
```

Training uses aliases and, when present, `bench/phrases_train.csv`. The alias-only run dropped three sets for missing wording. The builder checks candidate phrases and rendered training text for held-out wording before replacing the output.

The private placeholder is `uv run giwrvu bench agree --input private/data/case_text.csv`. It counts nonblank text rows and matches them by exact text to confirmed database rows, using each occurrence once. It opens an existing database read-only. It reports zero confirmed if there is no database. No real log was opened for this milestone.

## Physician review

Generate the sheet from the de-identified log. Use the same source file and row order for each review round. The row ID is the original data row number, starting at 1 after the header. Repeated notes get separate IDs.

```sh
uv run giwrvu bench review-sheet --input private/data/case_text.csv --out private/review/review_sheet.csv --hard 120 --clean 40 --seed 7
```

The command reads the `sheet` and `text` columns and uses the same procedure-type mapping as coverage. It skips empty text. Up to 120 rows are drawn in proportion to the eligible rows on each sheet. Within each sheet, rows with more distinct checks come first. The six checks cover unmapped text, extra words, uncoded phrases, history, negated or attempted actions, and typos. Up to 40 more rows are sampled randomly from those with none of these checks. The command shuffles both groups together and prints only counts.

Open the UTF-8 CSV in Excel or Numbers. The reading uses catalog labels and lists history and steps not done separately. The export masks code and flag tokens and protects cells that look like spreadsheet formulas. Keep the headers and row IDs intact. Sorting the sheet is fine. Fill the last three columns and save a separate UTF-8 CSV inside `private/review/`.

```sh
uv run giwrvu bench review-import --input private/review/review_filled.csv
```

Use `y` or `yes`, `n` or `no`, `?` for unsure, or leave the answer blank. Capitalization does not matter. The command prints counts for all four outcomes. It saves only the answer, correction and comment by row ID in `private/review/review_answers.json`. A later import replaces entries for the IDs in that file, including blank answers, and preserves other IDs.

Both commands write only inside `private/`. The existing identifier check runs on selected text and on new corrections and comments. If it finds a long digit sequence or a full date, correct the source or filled CSV and rerun. A failed check leaves the previous output intact. These commands were verified with synthetic rows only.

## Matcher headline

| View | Procedure type | Cases | Exact | Precision | Recall | F1 | Abstained | Exact if answered | Golden exact |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| As coded | With type | 5000 | 28.78% | 46.01% | 38.06% | 41.66% | 20.94% | 32.51% | 8/10 |
| As coded | Without type | 5000 | 23.64% | 46.25% | 34.48% | 39.51% | 21.72% | 29.02% | 8/10 |
| Flag-aware | With type | 5000 | 23.84% | 43.84% | 33.03% | 37.68% | 20.94% | 27.25% | 7/10 |
| Flag-aware | Without type | 5000 | 20.02% | 44.13% | 30.16% | 35.83% | 21.72% | 24.50% | 7/10 |

Exact match without base-action normalization (with / without type) · As coded 9.08% / 5.58% · Flag-aware 6.18% / 3.84%

**As coded** keeps every returned action. **Flag-aware** moves each occurrence marked `check:negated_or_attempted` to the not-done set. An unflagged occurrence of the same action still counts. The matcher has no planned category.

After that step, each side drops a base only if another action from the same context remains. The scorer uses the context in `action_sets.csv`, then catalog family, then a unique alias context. A base in another context stays. This raised the as-coded count with type from 454 to 1,439 exact matches, including 176 of 1,523 multi-action notes.

Precision, recall and F1 pool action decisions across the whole run. Abstentions are cases with `needs:unmapped` or `needs:procedure_type`. Only “Exact if answered” excludes them.

The golden column counts exact action sets before engine defaults. In `g08` and `g09`, the engine supplies `ercp_image_interpretation` by default. The flag-aware view also moves `eus_exam` out of the done set for `g05`. The separate end-to-end golden tests passed 10/10 from actions and 10/10 from text.

## alias_overlap

Overlap uses the original gold phrases before typos. A match requires consecutive words from an alias for the same action.

| alias_overlap | View | Procedure type | Cases | Exact | Precision | Recall | F1 | Abstained | Exact if answered |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| all | As coded | With type | 1023 | 91.89% | 94.04% | 98.09% | 96.02% | 0.10% | 91.98% |
| all | As coded | Without type | 1023 | 83.19% | 89.98% | 92.29% | 91.12% | 5.08% | 87.64% |
| all | Flag-aware | With type | 1023 | 83.09% | 88.37% | 88.81% | 88.59% | 0.10% | 83.17% |
| all | Flag-aware | Without type | 1023 | 75.46% | 84.60% | 83.83% | 84.21% | 5.08% | 79.51% |
| some | As coded | With type | 721 | 3.61% | 85.51% | 48.44% | 61.84% | 1.53% | 3.66% |
| some | As coded | Without type | 721 | 3.61% | 83.96% | 45.64% | 59.13% | 5.69% | 3.82% |
| some | Flag-aware | With type | 721 | 2.91% | 82.94% | 45.19% | 58.51% | 1.53% | 2.96% |
| some | Flag-aware | Without type | 721 | 2.91% | 81.56% | 42.52% | 55.90% | 5.69% | 3.09% |
| none | As coded | With type | 3256 | 14.53% | 17.96% | 15.54% | 16.66% | 31.79% | 14.36% |
| none | As coded | Without type | 3256 | 9.37% | 16.64% | 12.32% | 14.16% | 30.50% | 11.44% |
| none | Flag-aware | With type | 3256 | 9.86% | 14.61% | 11.10% | 12.61% | 31.79% | 9.28% |
| none | Flag-aware | Without type | 3256 | 6.39% | 13.44% | 8.79% | 10.62% | 30.50% | 7.34% |

The “some” group always has multiple gold actions. With type, the as-coded matcher found 98.09% of gold actions in the “all” group and 15.54% in the “none” group.

## Distractor errors

| View | Procedure type | History mentions coded as done | Not-done steps coded as done | Planned steps coded as done |
| --- | --- | --- | --- | --- |
| As coded | With type | 3.42% (25/731) | 25.05% (117/467) | 20.93% (108/516) |
| As coded | Without type | 2.19% (16/731) | 22.91% (107/467) | 18.80% (97/516) |
| Flag-aware | With type | 3.42% (25/731) | 8.57% (40/467) | 22.29% (115/516) |
| Flag-aware | Without type | 2.33% (17/731) | 7.92% (37/467) | 20.35% (105/516) |

These are intersections with each view's normalized done set. Moving a flagged action can leave a base as the only remaining action in its context, so an error rate can increase. With procedure type, treating every flagged occurrence as not done reduced not-done errors by 77 but also reduced exact matches by 247.

## Tests

```sh
uv run pytest tests/test_bench.py tests/test_bench_score.py tests/test_bench_review.py
uv run pytest tests/test_golden.py -m refdata
uv run pytest
uv run ruff check
uv run ruff format --check
```

All 666 tests passed locally. A clean clone without `private/` passed 633 and skipped 33 reference-data tests. Both Ruff checks passed in each environment.

## Why the reader is constrained

The [design](../../DESIGN.md#reader-benchmark-and-fine-tuned-model) separates reading a note from choosing a code. A reader suggests catalog actions. The engine applies the coding rules. A reader can recognize some words and still return the wrong action set. Holding back wording gives a way to measure that difference without using patient text.

## Check by hand

1. In `bench/out/test.jsonl`, find a note with a planned step. Check the final segment against its recorded phrase and verify that its action is absent from the gold set.
2. In `bench/out/report-matcher.md`, compare the two as-coded columns in the failed examples. Check a miss against the same ID in the notes. Each style contributes ten examples.
3. Compare the raw and normalized exact rates above. A single base still has to match when it is the only action from its context.

## Open questions

None for M6a. `bench agree` counts text matches only. The review answers stay separate from the benchmark scores.
