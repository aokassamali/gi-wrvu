# Which reader should read a procedure note?

**Keep the matcher primary.** It read the most physician notes correctly. Qwen3.5-4B recognized unfamiliar synthetic wording much better and was right on three disagreements the matcher missed. We retained it for a second opinion and retired 0.8B from default use.

| Frozen reader | Physician notes | Synthetic, with type | No alias overlap, with type | Golden readings |
| --- | ---: | ---: | ---: | ---: |
| **Matcher** | **32/37 (86.49%)** | 2,478/5,000 (49.56%) | 686/2,483 (27.63%) | 8/10 |
| Qwen3.5-4B | 29/37 (78.38%) | **4,572/5,000 (91.44%)** | **2,271/2,483 (91.46%)** | 7/10 |
| Qwen3.5-0.8B | 21/37 (56.76%) | 4,148/5,000 (82.96%) | 1,903/2,483 (76.64%) | 7/10 |

## What counted

Each reader takes a short note, optionally with procedure type. It separates **Done** (performed today), **Not done** (including unfinished steps), **Planned** (future) and **History** (earlier). Exact match requires the entire displayed Done set, with no missing or extra actions. Order and repetitions do not matter. Suppress a plain exam only when another performed action in its context remains. Accept any keyed alternative. Invalid replies miss even an empty target. The frozen parser discarded unknown IDs. The metric precedes coding defaults, inclusion rules, prices and payment.

## Data and answer keys

- **Synthetic.** The generator draws actions before rendering text, so the draws supply the key. Distractors have their own labels. [v1](notes/M6a.md) varied style, wording and distractors. [v2](notes/M6b3.md) added diagnosis and exam-only cases, timing, paired contexts and log-like styles. Training and validation reserve different phrases. The generator checks rendered examples against held-out test wording. [v2.1](notes/M6b5.md) changed only training, drawing equally from aliases and the wording bank when both were available. It retained v2 validation and test data.
- **Reviewed.** The review sheet mixed up to 120 flagged entries with 40 randomly sampled clean entries. Of 160, five lacked a usable target. The physician accepted the original displayed reading on 94. The revised override key supplies the other 61, including accepted alternatives. These 155 guided development, and accepting existing readings can favor the matcher.
- **Fresh.** The physician supplied 37 new entries. Only the input text and procedure type reached readers. The separate answer key distinguished written actions from steps performed but omitted. Only written actions counted here. One combined entry used two contexts, taking the union before plain-exam suppression. The ten golden targets came from the repository's physician-reviewed examples and were scored separately as readings.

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

The [model sweep](notes/M6b2.md) compared untrained readers and then adapters. The long prompt added the action list. We added that comparison after seeing the first validation results. Each fitted cell uses one seed and averages with and without type on 500 v1 validation notes. Untrained scores below use 1,000 with type. A dash indicates no fit.

| Reader | Untrained | 5k short | 5k long | 20k short | 20k long |
| --- | ---: | ---: | ---: | ---: | ---: |
| Qwen3.5-4B | 55.80% | 86.3% | 91.6% | 82.5% | 92.2% |
| Gemma 4 E2B | 28.70% | 75.4% | 90.2% | — | 91.2% |
| MiniCPM5-2B | 0.10% | 79.2% | 89.4% | — | 94.0% |
| Qwen3.5-2B | 0% | 73.5% | 88.3% | — | — |
| Qwen3.5-0.8B | 0.10% | 62.1% | 86.4% | — | 92.8% |
| MiniCPM5-1B | 0% | 61.4% | 68.9% | — | — |

The 0.8B 4-bit control averaged 65.5% and was ineligible. The 20k short result is the verified replacement fit. Only the two Qwen v2.1 fits entered the frozen comparison alongside the matcher.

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

The secondary engine comparison included omitted steps and applied all three saved defaults. It matched 31/37 after excluding the one default outside the answer key.

One physician and 37 fresh notes cannot establish general accuracy or guarantee correct agreements. The matcher did best here despite ranking last on synthetic notes. After [development fixes](notes/M6b8.md), it matched 37/37 and stayed at 139/155 reviewed. Both sets now inform development. The only independent check going forward is newly confirmed app entries.

## Compute and cost

The local RTX 3070 ran the early sweep and private inference. Synthetic cloud jobs used NVIDIA A40s. The final 0.8B and 4B training runs cost approximately $0.78 and $2.22 including setup and collection. The sealed scoring Pod used 0.713 hours, about $0.43. The [running estimate at final scoring](notes/M6b7.md#run-records-and-cost) was **$12.26 of $40** including prior work and estimated storage. It excludes local hardware and electricity. The retained disk was subsequently deleted.
