# Which reader should read a procedure note?

**The rule-based matcher ranked last on the sealed synthetic benchmark and first on the physician’s notes.** Wording helps explain the reversal. In about half the synthetic notes (2,483/5,000), none of the phrases describing performed actions contained a catalog alias. The physician mostly used the shorthand the matcher was built from.

This local GI tracker reads a physician’s short procedure notes before its coding engine assigns codes and calculates work relative value units (wRVUs). A note can be a few phrases separated by bars. For example, the **synthetic** note `Colonoscopy | snare | no biopsy | planned dilation | hx emr` gives four lists in plain words.

- **Done** [snare]
- **Not done** [biopsy]
- **Planned** [dilation]
- **History** [EMR]

**Keep the matcher primary.** It read the most physician notes correctly. Qwen3.5-4B recognized unfamiliar synthetic wording much better and was right on three disagreements the matcher missed. We retained it for a second opinion and retired 0.8B from default use.

| Frozen reader | Physician notes · 95% Wilson interval | Synthetic, with type | No alias overlap, with type | Golden readings |
| --- | ---: | ---: | ---: | ---: |
| **Matcher** | **32/37 (86.49%) · 72.02%–94.09%** | 2,478/5,000 (49.56%) | 686/2,483 (27.63%) | 8/10 |
| Qwen3.5-4B | 29/37 (78.38%) · 62.80%–88.61% | **4,572/5,000 (91.44%)** | **2,271/2,483 (91.46%)** | 7/10 |
| Qwen3.5-0.8B | 21/37 (56.76%) · 40.91%–71.33% | 4,148/5,000 (82.96%) | 1,903/2,483 (76.64%) | 7/10 |

## What counted

Each reader takes a short note, optionally with procedure type. It separates **Done** (performed today), **Not done** (including unfinished steps), **Planned** (future) and **History** (earlier). Exact match requires the entire displayed Done set, with no missing or extra actions. Order and repetitions do not matter. Suppress a plain exam only when another performed action in its context remains. Accept any keyed alternative. Invalid replies miss even an empty target. The frozen parser discarded unknown IDs. The metric precedes coding defaults, inclusion rules, prices and payment.

## Data and answer keys

- **Synthetic.** The generator draws actions before rendering text, so the draws supply the key. Distractors have their own labels. [v1](notes/M6a.md) varied style, wording and distractors. [v2](notes/M6b3.md) added diagnosis and exam-only cases, timing, paired contexts and log-like styles. Training and validation reserve different phrases. The generator checks rendered examples against held-out test wording. [v2.1](notes/M6b5.md) changed only training, drawing equally from aliases and the wording bank when both were available. It retained v2 validation and test data.
- **Reviewed.** The review sheet mixed up to 120 flagged entries with 40 randomly sampled clean entries. Of 160, five lacked a usable target. The physician accepted the original displayed reading on 94. The revised override key supplies the other 61, including accepted alternatives. These 155 guided development, and accepting existing readings can favor the matcher.
- **Fresh.** The physician described each of her 37 new entries in plain words. After tuning stopped and before any reader saw the notes, the developer mapped her descriptions to catalog action IDs with AI assistance. Four notes have accepted alternatives. The keys were not double-annotated. Only the input text and procedure type reached readers. The separate answer key distinguished written actions from steps performed but omitted. Only written actions counted here. One combined entry used two contexts, taking the union before plain-exam suppression. The ten golden targets came from the repository's physician-reviewed examples and were scored separately as readings.

### Recreate synthetic data only

Use Python 3.12 and uv in a separate checkout of the frozen commit. Later catalog changes affect generation. These commands generate data without scoring it. The v2 manifest records the split hashes. Keep the original sealed files untouched.

```sh
git worktree add --detach ../gi-reader-reproduction 2e352a72c9740a899ab37042cf5cb3419ed777da
cd ../gi-reader-reproduction
uv sync --locked
for n in 1000 5000 20000 50000; do
  uv run giwrvu bench build --bench-version 1 --split train --n "$n" --seed 7 --out "bench/out/train-$n.jsonl"
done
uv run giwrvu bench build --bench-version 1 --split val --n 2000 --seed 7 --out bench/out/val.jsonl
uv run giwrvu bench build --bench-version 1 --split test --n 5000 --seed 7 --out bench/out/test.jsonl
uv run giwrvu bench freeze --seed 7
uv run giwrvu bench freeze-v21
```

## Selection before the final comparison

The [v1 baseline](notes/M6b1.md) used the earlier as-coded metric. With type, the matcher scored 28.78%, character TF-IDF with logistic regression 41.82% at 50,000 examples, whole-note fallback 41.46% and union 44.04%. Those scores use different data and scoring from v2.

The [model sweep](notes/M6b2.md) compared untrained readers and then adapters. The long prompt added the action list. We added that comparison after seeing the first validation results. Each fitted cell uses one seed and averages with and without type on 500 v1 validation notes. At 5k, repeating MiniCPM5-2B with the short prompt and eight notes per pass gave a spread of about four percentage points across seeds (74.0% to 78.1%). Untrained scores below use 1,000 with type. A dash indicates no fit.

| Reader | Untrained | 5k short | 5k long | 20k short | 20k long |
| --- | ---: | ---: | ---: | ---: | ---: |
| Qwen3.5-4B | 55.80% | 86.3% | 91.6% | 82.5% | 92.2% |
| Gemma 4 E2B | 28.70% | 75.4% | 90.2% | — | 91.2% |
| MiniCPM5-2B | 0.10% | 79.2% | 89.4% | — | 94.0% |
| Qwen3.5-2B | 0% | 73.5% | 88.3% | — | — |
| Qwen3.5-0.8B | 0.10% | 62.1% | 86.4% | — | 92.8% |
| MiniCPM5-1B | 0% | 61.4% | 68.9% | — | — |

The 0.8B 4-bit control averaged 65.5% and was ineligible. The 20k short result is the verified replacement fit. To limit compute, we refit only the two Qwen sizes on v2.1 for the frozen comparison alongside the matcher. MiniCPM5-2B and Gemma 4 E2B were competitive on v1 and did not enter the final comparison.

**Final recipe.** Long prompt, 20,000 synthetic notes, alternating typed and untyped inputs, seed 7, one epoch, final checkpoint. LoRA rank 8, alpha 16, zero dropout, query and value projections. AdamW at 0.0002, two examples per pass and four passes per update. The [0.8B fit](notes/M6b5.md) used bf16 LoRA and the [4B fit](notes/M6b6.md) used 4-bit QLoRA.

| v2 validation | Matcher | 0.8B v2 pilot, 5k | 0.8B v2.1, 20k | 4B v2.1, 20k |
| --- | ---: | ---: | ---: | ---: |
| With type | 355/500 | 411/500 | 454/500 | 473/500 |
| Without type | 302/452 | 358/452 | 405/452 | 414/452 |

## Sealed test and decision

The [pre-scoring rule](notes/M6b7.md#decision-fixed-before-scoring) ranks by exact match **with type and no alias overlap**. Exclude anyone below the matcher on the ten golden readings or worse on **any** of history, not-done or planned error rates with type. Within four percentage points of the best eligible reader, prefer smaller, then faster. Diagnosis errors and fresh results were reported separately.

Alias overlap measures whether none, some or all target phrases contain catalog wording. The second column in each pair below omits type and excludes the two bare styles. Error rows count distractor actions wrongly returned in Done. Diagnosis errors count exam-only notes with an extra intervention.

| With type / without type | Matcher | 0.8B | 4B |
| --- | ---: | ---: | ---: |
| Overall | 2478/5000 · 1947/4449 | 4148/5000 · 3530/4449 | 4572/5000 · 3892/4449 |
| No overlap | 686/2483 · 380/2081 | 1903/2483 · 1468/2081 | 2271/2483 · 1776/2081 |
| Some overlap | 14/652 · 12/584 | 493/652 · 419/584 | 550/652 · 460/584 |
| All overlap | 1778/1865 · 1555/1784 | 1752/1865 · 1643/1784 | 1751/1865 · 1656/1784 |
| History errors | 28/913 · 19/830 | 5/913 · 7/830 | 0/913 · 1/830 |
| Not-done errors | 77/647 · 65/584 | 5/647 · 6/584 | 6/647 · 7/584 |
| Planned errors | 3/453 · 3/397 | 13/453 · 15/397 | 0/453 · 4/397 |
| Diagnosis errors | 12/656 · 22/474 | 54/656 · 29/474 | 50/656 · 48/474 |
| Golden readings | 8/10 · 8/10 | 7/10 · 7/10 | 7/10 · 7/10 |

**Only the matcher qualified.** Both models fell one golden reading short. The smaller model also exceeded the planned-error limit. The tie rule never applied.

## Fresh agreement and limits

The headline table gives exact matches on all 37. Excluding the combined entry gave 31/36 for the matcher, 21/36 for 0.8B and 29/36 for 4B. The last four columns divide disagreements. Different accepted alternatives can both be right.

| Paired with matcher | Agree | Right if equal | Disagree | Matcher only right | Model only right | Both right | Neither right |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0.8B | 21/37 | 20/21 | 16 | 12 | 1 | 0 | 3 |
| 4B | 25/37 | 25/25 | 12 | 6 | 3 | 1 | 2 |

**What an AI double-check caught.** The frozen matcher and 4B agreed on 25 notes and were right on all 25. Their 12 disagreements contained all 5 matcher misses. The 4B reader got three of those five right. Both readers missed the other two.

**Uncertainty.** The headline shows a 95% Wilson interval for each reader’s exact-match rate. The paired comparison counts only notes on which one reader was right and the other wrong, with matcher wins first. The two-sided exact McNemar results were 6 versus 3 (p = 0.5078) against 4B and 12 versus 1 (p = 0.0034) against 0.8B. These 37 notes cannot statistically distinguish the matcher from 4B. The rule fixed before scoring chose the matcher.

The secondary engine comparison included omitted steps and applied all three saved defaults. It matched 31/37 after excluding the one default outside the answer key.

One physician and 37 fresh notes cannot establish general accuracy or guarantee correct agreements. The matcher did best here despite ranking last on synthetic notes. After [development fixes](notes/M6b8.md), it matched 37/37 and stayed at 139/155 reviewed. Both sets now inform development. The only independent check going forward is newly confirmed app entries.

## Error categories on the 37 notes

Each miss by the frozen matcher or the 4B adapter appears in one category.

| Category | Matcher | Qwen3.5-4B |
| --- | ---: | ---: |
| Shorthand with no alias in that procedure type | 2 | 0 |
| Location word read as a procedure | 1 | 0 |
| Failed access not recognized | 1 | 0 |
| History scope, tool and finding in one note | 1 | 0 |
| Diagnosis or finding word read as a procedure | 0 | 3 |
| Tool or closure device read as a separate action | 0 | 2 |
| Step done today read as history | 0 | 1 |
| Device placement read as its later interpretation | 0 | 1 |
| Two-context entry | 0 | 1 |
| **Total misses** | **5** | **8** |

## Deployed reader

The [public model card and files](https://huggingface.co/asadkass/gi-wrvu-readers) include both adapters and the 4-bit export. The Mac installer uses the [pinned revision and hash](../src/giwrvu/desktop/model.json). Both adapters were trained on synthetic data only. No physician entries or predictions are part of the distribution.

The [app](notes/M6c.md) runs the 4B reader locally as a 2.55 GiB, 4-bit GGUF file (Q4_K_M). A grammar restricts its answers to catalog actions for the procedure type. Its displayed Done set matched the adapter’s on 1,010/1,055 log entries (95.73%). After startup, one application slot averaged 0.446 seconds per note over nine synthetic readings on an RTX 3070 under WSL.

**Development data.** The [single local pass](notes/M6c_1.md) used the same 37 notes after they had informed matcher fixes. The first row preserves the original fresh comparison. The final four columns divide the disagreements.

| Pair | Matcher | 4B | Agree | Right if equal | Disagree | Matcher only right | 4B only right | Both right | Neither right |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Frozen matcher + adapter | 32/37 | 29/37 | 25/37 | 25/25 | 12 | 6 | 3 | 1 | 2 |
| Current matcher + GGUF | 37/37 | 25/37 | 25/37 | 25/25 | 12 | 12 | 0 | 0 | 0 |

The original export matched 25/37 (67.57%), four fewer notes than the frozen adapter. **M11a** kept the prompt fixed and compared three local configurations on both development keys. The reviewed and development columns count exact matches of displayed Done. The agreement column counts matches with the saved adapter across the same 192 notes.

| Reader | Size | CPU seconds per note | Reviewed | Development | Total | Same as adapter |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Saved 4B adapter | — | — | 121/155 | 29/37 | 150/192 | — |
| 4-bit, corrected grammar | 2.55 GiB | 7.26 | 126/155 | 25/37 | 151/192 | 167/192 |
| 4-bit, no grammar | 2.55 GiB | 7.24 | 126/155 | 25/37 | 151/192 | 167/192 |
| 8-bit, corrected grammar | 4.17 GiB | 12.24 | 124/155 | 26/37 | 150/192 | 174/192 |

The corrected grammar allows borrowed and combined procedures. Without a grammar the frozen parser drops unknown IDs. Removing the grammar left both exact-match counts unchanged. Moving from four to eight bits gained one match on the 37 and lost two on the 155. Neither alternative gained the required five matches overall. **The app keeps the 4-bit file with the corrected grammar.** The adapter ran in a different runtime, so the remaining difference cannot be attributed to runtime alone.

CPU timings are means of five synthetic notes after warm-up on a Linux Intel Core i5-11600K with GPU offload disabled. Each note used a different procedure type. The app measures speed separately on each Mac.

## Compute and cost

The local RTX 3070 ran the early sweep and private inference. Synthetic cloud jobs used NVIDIA A40s. The final 0.8B and 4B training runs cost approximately $0.78 and $2.22 including setup and collection. The sealed scoring Pod used 0.713 hours, about $0.43. The [running estimate at final scoring](notes/M6b7.md#run-records-and-cost) was **$12.26 of $40** including prior work and estimated storage. It excludes local hardware and electricity. The retained disk was subsequently deleted.
