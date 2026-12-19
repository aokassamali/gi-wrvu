# M6c · Local second reader and review labels

## What changed

- The primary matcher now has an optional Qwen3.5-4B second reading on the same computer.
- A disagreement requires a decision. A small sample of agreements gets a quick check. [M6c.1](M6c_1.md) extended sampling to flagged cases.
- SQLite records both readings, their versions, the final actions and sources, removed actions, review outcome, tier and holdout status.
- Added saved personal phrases, a confirmed-label CSV export and a monthly Accuracy page.
- The [reader evaluation](../EVAL.md) summarizes the frozen comparison. No training, Pod or repeat sealed scoring took place.

## Local equivalence

The 4-bit file passed both conditions on the first completed comparison. Agreement with the original adapter measures fidelity. The reviewed result measures agreement with the physician's development key.

| Measure | Result | Required |
| --- | ---: | ---: |
| Same displayed Done as saved M6b-6 adapter | 1,010/1,055 (95.73%) | At least 95% |
| Reviewed exact match, exported reader | 127/155 (81.94%) | At least 117/155 |
| Reviewed exact match, saved adapter | 121/155 (78.06%) | Reference |

The 45 differences are retained locally as comparisons of saved predictions. One worksheet input had a different masked rendering. That required 1,056 generations across the two views while keeping the log denominator at 1,055. The reviewed data already informed development. The six additional correct readings do not establish an independent improvement.

### Runtime and file

The original v2.1 20k adapter and its receipt were verified before merging into the cached Qwen3.5-4B text weights on CPU. The intermediate FP16 file was quantized as Q4_K_M. Temporary weights were removed. The adapter stayed unchanged. The [official llama.cpp release](https://github.com/ggml-org/llama.cpp/releases/tag/v1.2.0) includes the [converter](https://github.com/ggml-org/llama.cpp/blob/v1.2.0/conversion/qwen.py) and [Qwen3.5 runtime](https://github.com/ggml-org/llama.cpp/blob/v1.2.0/src/models/qwen35.cpp). Linux used llama-server and llama-quantize b13132. The converter used the existing optional Python ML environment. There are no new application package dependencies.

- File `private/models/m6c/giwrvu-qwen35-4b-v21-q4_k_m.gguf`, 2,741,241,728 bytes (2.55 GiB), ignored by Git.
- SHA-256 `d8a2adeacbdca578cc319114db23a0256caad0f1c7ddd44e6607760da0b5a8ca`.
- The typed long prompt uses the non-thinking chat template, temperature zero and the four training fields. A grammar restricts output to catalog action IDs allowed for that procedure type. Invalid, truncated and over-limit answers are unavailable. Both readers suppress a plain exam when another performed action in its context remains.

| Linux under WSL, RTX 3070 | Four comparison slots | One application slot |
| --- | ---: | ---: |
| Startup | 4.33 s including file hash | 4.16 s through first saved answer |
| Seconds per note after startup | 0.292 effective throughput | 0.446 mean, 0.414 median |
| Server peak resident memory | 3,003 MiB | 3,003 MiB |
| GPU memory, baseline → sampled peak | 2,955 → 6,368 MiB | 2,839 → 5,826 MiB |
| GPU increase over baseline | 3,413 MiB | 2,987 MiB |

The comparison took 307.87 s after loading. The application measurement used ten synthetic drafts in a temporary database, with nine warm readings. Draft saves responded in 17–27 ms. GPU figures are device-wide samples and may include unrelated processes. The application server shut down with the app. Apple silicon remains unmeasured until M11.

### Effect on the existing log

The comparison used saved answers, the current matcher, the coverage procedure type mapping, RVU27A and the same saved defaults as M6b-8. Totals are per original log row. The app compares split entries separately.

| Procedure type | Rows | Disagreements |
| --- | ---: | ---: |
| ERCP | 413 | 19 |
| EUS | 247 | 16 |
| EGD | 280 | 51 |
| Colonoscopy | 112 | 8 |
| Flex sig | 3 | 1 |
| **Total** | **1,055** | **95 (9.00%)** |

| Level | Matcher alone | With `needs:readers_disagree` |
| --- | ---: | ---: |
| Clear | 306 | 290 |
| Check | 637 | 591 |
| Needs | 112 | 174 |

There were 960 agreements. Of the 95 disagreements, 33 were already needs, 46 were check and 16 were clear. This simulation excludes spot audits because those depend on saved case IDs.

## Review and export

The first reading drives provisional codes. A disagreement can be parked. Confirmation is blocked until the physician selects the first or second reading or opens the editor with Neither. The engine applies her coding defaults and prices the result. A pending case cannot be confirmed in bulk. A missing model, a timeout or an unusable reply leaves no second reading.

A SHA-256 of the case ID with separate purpose strings selects approximately 20% for holdout and one in twenty agreements for audit. The original clear-only restriction ended in M6c.1. Yes accepts the reading before ordinary confirmation. Edit opens the editor. Not now records a skip and does not count as audited. It confirms as silver when no required questions remain. Accepted cases are silver. Edits, answered disagreements and completed audits are gold.

Add a catalog action and mark whether it was written. The initial answer is No. If Yes, select whole words from the case and choose **Remember this phrase**. Only local SQLite changes. Remove a phrase in **Settings → My saved phrases**. Previously saved entries retain their original evidence. Holdout cases and phrases derived from them must stay out of shared aliases, rule development and training. Her explicit personal choice still works locally. The export marks both the source and uses of that wording.

Accuracy uses confirmed cases only. It excludes defaults and unwritten additions before plain-exam suppression. It shows audited, disagreement, edited and accepted holdouts separately. Only paired cases enter agreement rates. After 20 completed audits the overall estimate weights the audited exact-match rate by the agreement share and the disagreement exact-match rate by the disagreement share. Old cases without saved reading snapshots have no reconstructed predictions.

### Synthetic screenshots

[Disagreement card](../screenshots/m6c-disagreement.png) · [Quick check](../screenshots/m6c-audit.png) · [Accuracy](../screenshots/m6c-accuracy.png)

## Commands

Follow [local installation](../LOCAL_READER.md) for Mac or Linux. The second reader is optional and the model file stays off Git. From the repository root, run the server or export to a new, unsynced local CSV.

```sh
uv run --locked giwrvu serve
uv run --locked giwrvu export-labels --db private/data/giwrvu.sqlite3 --out private/review/confirmed-labels.csv
```

The CSV contains the original text, procedure type, both reading objects, final list with sources, removals, outcome, tier, holdout, audit skip, holdout phrase marker and versions. It omits case date, site, contract and free-text comments. Spreadsheet formula prefixes receive a leading apostrophe. A fresh identifier scan excludes flagged rows and prints only their case IDs. The command reports omitted draft, parked and older unlabelled counts. It refuses to overwrite an existing file or write into the public repository tree.

The following commands document the local build. Rebuilding is unnecessary if the verified file is present. The export requires the cached base revision, verified M6b-6 adapter, optional ML environment and llama-quantize on PATH. The [source archive](https://codeload.github.com/ggml-org/llama.cpp/tar.gz/refs/tags/v1.2.0) was extracted under the ignored build directory.

```sh
echo '37b7738ab4410424bc0534720c39b9cfd0157f2ee99f971b2428f512c386f895  bench/out/m6c/llama.cpp.tar.gz' | sha256sum -c -
tar -xzf bench/out/m6c/llama.cpp.tar.gz -C bench/out/m6c
CUDA_VISIBLE_DEVICES="" OMP_NUM_THREADS=6 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=6 HF_HUB_OFFLINE=1 \
  .venv/bin/python -u -m scripts.m6c_export --converter bench/out/m6c/llama.cpp-1.2.0/convert_hf_to_gguf.py
timeout --kill-after=3 880 .venv/bin/python -u -m scripts.m6c_compare
uv run --locked python -m scripts.m6c_compare --flags
```

The comparison resumes from local action IDs after checking the model and input hashes. The flags command only reads saved predictions. The export refuses to replace an existing model.

### Verification

```sh
export UV_PROJECT_ENVIRONMENT="$PWD/bench/out/v2.1/check-env"
export CUDA_VISIBLE_DEVICES=""
uv run --offline --locked pytest -q --tb=short --show-capture=no -rs
uv run --offline --locked ruff check
```

1,019 tests passed. The 18 skips require optional ML packages. All ten golden coding cases passed from action inputs and again from text inputs. These check final code lines, a different metric from the frozen readers' exact action sets. Ruff passed. A Chromium walkthrough used the sample catalog, synthetic notes and a fake reader. It checked delayed comparison, both editor shortcuts and saving a selected phrase. The real model also ran separately on ten synthetic entries.

A clean archive of the committed project, without `private/`, a model or the ML group, passed 986 tests and Ruff. The 51 skips include the 33 checks requiring local reference files.

## Billing concept

A reading says what the words describe. The engine alone maps those actions to codes, applies saved defaults, checks which services include others and computes work credit. An included action can still belong in the physician's performed list. An unwritten default can affect credit without counting as something either reader should have found in the text.

## Manual checks and open questions

Verify the hash in Settings and try a disagreement, an audit skip and a personal phrase in a demo database. Check the exported file stays in an unsynced folder. The open deployment question is Mac runtime and memory in M11. Future independent evidence comes from new confirmations, especially completed spot audits.
