# M6b2 · Synthetic validation on one Runpod GPU

**The two 5k gates and five 20k results are complete.** See the [validation results](M6b2.md#verified-20k-results). Keep the original Pod stopped with its disk intact. The replacement was deleted after verification. A 4090 and any 50k cycle need separate approval. The authenticated Runpod plugin handles provisioning and lifecycle. Keep all case data and the held-out benchmark local.

## Experiment

Train from the original public snapshots with `sweep.fit`. Preserve seed 7, feed 2 × 4, one epoch, LR 0.0002, rank 8, alpha 16, original prompts and final checkpoint. No prefix-sharing experiment, learning-rate search or model promotion runs here. Every fit uses the same 500 B2 validation notes, with and without type, scored strictly.

| Order | Reader | Prompt | Notes | Method |
| ---: | --- | --- | ---: | --- |
| Gate 1 | Qwen3.5-0.8B | Long | 5,000 | bf16 LoRA |
| Gate 2 | MiniCPM5-2B | Long | 5,000 | 4-bit QLoRA |
| 1 | Qwen3.5-0.8B | Long | 20,000 | bf16 LoRA |
| 2 | Qwen3.5-4B | Long | 20,000 | 4-bit QLoRA |
| 3 | Gemma 4 E2B | Long | 20,000 | 4-bit QLoRA |
| 4 | MiniCPM5-2B | Long | 20,000 | 4-bit QLoRA |
| 5 | Qwen3.5-4B | Short | 20,000 | 4-bit QLoRA |

Train both gates concurrently using fresh adapters. Qwen originally scored 448 and 416 out of 500. Accept 824–904 total correct across both modes. MiniCPM5 originally scored 447 and 447. Accept 854–934. Both intervals include their endpoints. Failure of either gate interrupts its peer, blocks all 20k work and triggers Pod stop. A later individual failure is recorded and the queue continues. The seven-run Stage C plan remains separate.

Run sequentially. Each worker has its own process, RNG, checkpoint, answer file and adapter. The optional `--jobs` cap is three. The supervisor checks device and host memory, isolates the gate and excludes simultaneous runs of the same base. Available memory influences the existing validation batch limits. Keep `--jobs 3` for this experiment unless identical results under overlap are established first. No savings from overlap enter the budget.

## Budget and placement

Use `list-gpu-types` with availability, Secure, Pod, count 1, minimum CUDA 13.2 and US first. Cross-check `get-capacity` with Secure Cloud only, then verify the data center and `podDiskPrice` with `list-data-centers`. Recheck stock and price immediately before deployment and verify actual placement, price, disk, access and `stopAt` before sending data. Stop on mismatch. There is no spot bid, capacity queue or automatic replacement. Never leave two Pods running.

The December 17 inventory changed between queries. The following are planning rates, in USD per hour. The disks cost $10 per month while running. The estimate rounds up to $0.015/hour even in a 28-day month.

| GPU | GPU alone | Running with disks | 24 h ceiling | 16 h ceiling |
| --- | ---: | ---: | ---: | ---: |
| RTX A5000 | 0.27 | 0.285 | 6.84 | 4.56 |
| RTX 3090 | 0.50 | 0.515 | 12.36 | 8.24 |
| A40 | 0.59 | 0.605 | 14.52 | 9.68 |
| RTX A6000 | 0.69 | 0.705 | 16.92 | 11.28 |
| RTX 4090 | 0.89 | 0.905 | 21.72 | 14.48 |

The [RTX 3070 measurements](M6b2.md#wall-clock-estimates-on-the-8-gib-rtx-3070) imply about 22.45 sequential hours including both gates, plus setup. Use elapsed Pod time for cost. Adding concurrent workers’ durations double counts overlap. Recalculate from the two gates and the first 512 notes of the first 20k fit.

Enforce $0.95/hour including disks. Count prior actual charges across cycles, restarts and storage in `--spent`. Reserve $15 for a separately approved second cycle and $3 for retrieval and stopped storage. The A40 costs up to $14.52 for the 24-hour first window, or $16.92 for the approved A6000 fallback. Keep the combined cost below $40.

**Stopping releases compute and keeps charging for storage.** The 60 GB ordinary volume costs $12/month stopped, about $0.40/day. Retrieve promptly, ideally the same day. Watch the remaining budget if recovery takes longer. The plugin has no per-experiment spending cap and the workflow never discards unverified work. The ordinary disk is tied to the host and a GPU may be unavailable on restart. See [Runpod pricing](https://docs.runpod.io/pods/pricing) and [Pod lifecycle](https://docs.runpod.io/pods/manage-pods).

## Exact outbound manifest

Run from the repository root. Only `prepare` builds the ignored local staging directory. Nothing here starts compute.

```bash
m6pod=(uv run --offline --group ml python -m scripts.runpod.control)
"${m6pod[@]}" prepare
```

Set `BUNDLE` to the printed manifest directory name. The 20k archive has 23 files and `manifest.json`. The SHA-256 of the manifest selects the Pod directory. The explicit allowlist is in `scripts/runpod/common.py`.

| Files | Contents |
| --- | --- |
| `pyproject.toml`, `uv.lock` | Project metadata and locked package sources |
| `bench/out/train-5000.jsonl`, `bench/out/train-20000.jsonl`, `bench/out/validation-500.jsonl` | Two frozen synthetic training files and only the 500 selected validation rows, with original row bytes |
| `prompts.json` | Action IDs, already rendered action lists and normalization map |
| `src/giwrvu/ml/{adapters,inference,language,pause,restart,snapshots,stage_a,sweep,training}.py` | Nine repository modules, including the Gemma placement option |
| `src/giwrvu/{catalog,extract/benchmark,extract/reader,reports/benchmark}.py` | Four generated minimal definitions for context names, errors, readings and normalization |
| `scripts/runpod/{common.py,worker.py,runner.py,setup.sh}` | Validation-only queue and setup |
| `manifest.json` | Checksums, byte count, cycle, validation fingerprint and bootstrap hashes |

Two small scripts travel separately. `guard.py` is the container command in the authenticated creation request. `channel.py` is the SSH command for the allowlisted transfer and status operations. Both hashes are in the manifest. No repository checkout, SSH identity, API token, credentials, settings, database, local model, local `private/` content, user documents, catalog CSVs, test data, Git metadata or general directory synchronization. The 50k payload later replaces both training files with `train-50000.jsonl` and keeps the validation sample.

| Input | SHA-256 |
| --- | --- |
| 5k | `24647fdf6547177b405cc19e5cc135c936fe01bc5154ccb62176a92474937cf6` |
| 20k | `7c9ee4b42c83b009f1884a1895a11ecce99faaa34d4a3251b29699639094b50c` |
| B2 validation, 500 rows | `ee9b5ab1bc73881294f1e6c1bcd92d99414352ab490c4de6a90846a647c20f0a` |

The packer checks the frozen original inputs, the scoring fingerprint and both original gate signatures. The receiver checks each file before writing, the supervisor rechecks before setup, and the workers recheck before training. A mismatch blocks training.

## After explicit approval

1. Fetch fresh stock, prices, prior spend and the current official image. Use the live `GPU`, `DC` and hourly GPU `PRICE`. Generate the request immediately before use. The example uses the first cycle and no previous charges.

```bash
"${m6pod[@]}" plan --bundle "$BUNDLE" --gpu "$GPU" --dc "$DC" --price "$PRICE" --hours 24 --spent 0
```

2. Submit the resulting local JSON once through the official `create-pod` tool. Retry a lost response with the same idempotency key after checking existing Pods. The request overrides the official image entry point, uses 40 GB container storage and 60 GB persistent storage at `/workspace` and exposes only SSH. No Jupyter, web service, global networking or network volume. The provider hard stop includes boot and transfer time.
3. Read the provisioned Pod with the plugin. Capture its ID, public IP, mapped SSH port and UTC `stopAt` as `POD`, `HOST`, `PORT` and `DEADLINE`. Use authenticated `exec-pod` to get just the host fingerprint via `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub -E sha256`. Store the SHA256 field in `FINGERPRINT`. SSH checks it before authentication. No agent forwarding. The registered public key is injected by Runpod. The private key stays local. The guard sends an authenticated read-only GET for its own ID using the same Pod-scoped token as self-stop. It checks the identity and deadline and writes only these two fields to `/tmp/m6b2.verified`. Read that file with `exec-pod` and compare it to `get-pod` before sending the payload. The guard also checks the launch deadline against the verified time.
4. Send the verified payload within ten minutes of container startup. The Pod waits for an explicit start message every boot. An idle boot stops automatically. The local sender launches a detached collector. A missing collector acknowledgement at startup cancels the queue after 90 seconds.

```bash
target=(--bundle "$BUNDLE" --pod "$POD" --host "$HOST" --port "$PORT" --fingerprint "$FINGERPRINT")
"${m6pod[@]}" send "${target[@]}" --deadline "$DEADLINE" --jobs 3
"${m6pod[@]}" status "${target[@]}"
```

The official image is `runpod/pytorch:3.1.0-cu1320-torch2150-ubuntu2404`. The template listing identifies PyTorch 2.15.0, while its readme mentions 2.13.0. The bundled setup installs pinned uv 0.12.1 and managed Python 3.12.13 with `uv sync --locked --only-group ml --no-install-project`. A local isolated installation reproduced torch 2.15.0+cu132. Before fitting, verify an actual single CUDA 13.2 GPU and a bf16 forward and backward pass. Record device, driver, CUDA and package versions for each job. The report groups timings by GPU.

Use the existing publisher checks and pinned revisions. All four model repositories allowed anonymous access at inspection. Model weights total about 26.35 GB and download on the Pod. If access changes, pause before deployment and tell the maintainer. Use a Runpod secret only after that review. The current downloader explicitly requests anonymous access. Training runs offline with tracking disabled. The uv tools, Python, environment, model files, kernels, checkpoints, logs and results are under `/workspace`.

## Copy before stop

A stopped ordinary volume stays on the original host. An available GPU elsewhere in the data center cannot reopen it. The [Runpod migration guide](https://docs.runpod.io/pods/troubleshooting/pod-migration) explains console-only CPU recovery and automatic migration. The authenticated plugin can retry the original host. Avoid relying on that retry for normal collection.

The local collector polls about every 20 seconds. During validation it copies each published adapter configuration and SafeTensors file over pinned SSH. It checks hashes, parameter names, shape, rank and finite tensor values. Once the queue closes, the collector checks the full results against the original inputs, verifies local scores and writes a receipt. Only then does it acknowledge the matching result hashes to the guard.

The guard waits for that acknowledgement for up to ten minutes, ending at least one minute before the hard deadline. If the laptop is offline, the Pod still stops. Check the local receipt before any volume deletion. An outage lasting through the grace period can still require recovery. If a normal restart fails for lack of capacity, surface the CPU-only, migration and replacement options immediately. Avoid open-ended restart polling.

To reconnect an interrupted downloader while the Pod is running, reuse the same target and deadline. Check the local collector log under `bench/out/m6b2/runpod/<cycle>/<bundle>.collector.log` before reconnecting.

```bash
"${m6pod[@]}" collect "${target[@]}" --deadline "$DEADLINE"
```

The separate approved replacement uses `prepare --short-only` and `--cycle short` on all subsequent commands. It only fits Qwen3.5-4B short on the frozen 20k training file. Its two-hour ceiling includes installation, scoring and collection on a Montréal A40 at up to $0.605/hour. The operator must explicitly approve any use of a replacement as a substitute for an unavailable original before deleting that original.

## Watch the checkpoint counts

The local, read-only viewer uses the same pinned SSH channel. Use the current Pod creation time for `STARTED` in UTC and its all-in running rate for `HOURLY`. In the example below, `target` is the array above. Each boot needs fresh connection details.

```bash
tmux new-session -d -s m6b2-progress -c "$PWD" .venv/bin/python -m scripts.runpod.progress "${target[@]}" --deadline "$DEADLINE" --started "$STARTED" --hourly "$HOURLY"
```

Open `bench/out/m6b2/runpod/progress.md` in the editor for the text bars, or open `bench/out/m6b2/runpod/progress.html` in a browser. The files refresh approximately every minute until the Pod stops or the deadline passes. The percentages use saved training counts. Scores and validation answers never go into the display. A disconnection leaves the last timestamp and counts visible. The running-cost estimate covers this boot only.

## Pause, resume and recover

The supervisor runs independently of SSH. Use the following while the Pod is running to request a pause.

```bash
"${m6pod[@]}" pause "${target[@]}"
```

Training preserves the existing 512-note checkpoint cadence and saves at a requested boundary. Validation saves answers by mode and ID. Three minutes before the deadline, the guard requests a pause. One minute before it, any remaining queue processes are stopped. On success, errors, an idle boot, pause or timeout, the guard asks Runpod to stop its own Pod using the [injected Pod-scoped key](https://docs.runpod.io/pods/templates/environment-variables). The provider `stopAt` also protects against a failed startup or lost session. Verify the stopped state through the plugin.

For a retained disk with no free host GPU, the console can offer a CPU-only boot. A normal training entry point checks for a provider deadline, which can be absent on a manual CPU-only boot. The optional `scripts.runpod.recovery.request(pod_id)` helper builds a retrieval-only command patch locally. It leaves disk, mount and image settings unchanged. It has no training path and stops the Pod within ten minutes. A patch and manual boot require the maintainer’s direction. The original stopped Pod has not been patched.

For an unfinished queue, recheck actual spend, the same GPU and disk pricing. Choose `HOURS` within the remaining budget. Generate a fresh, time-limited `pod-action` start request.

```bash
"${m6pod[@]}" resume-plan --bundle "$BUNDLE" --pod "$POD" --gpu "$GPU" --dc "$DC" --price "$PRICE" --hours "$HOURS" --spent "$SPENT"
```

After the plugin starts it, refresh the host fingerprint, port, address and deadline, rebuild `target` and repeat `send` with the original bundle. Completed jobs skip fitting. A failed comparison requires review before any retry. Never start without a new deadline.

While a queue runs, the following optional copy collects only fully published jobs. It rechecks the weights, signatures and strict scores and saves a `partial.json` receipt. Leave the Pod and its disk intact.

```bash
"${m6pod[@]}" pull "${target[@]}" --finished-only
```

For retrieval alone, generate the 15-minute start request below and submit it with `pod-action`. Refresh `target`. Run `pull` immediately. Do not send a training message. The guard stops idle boots after ten minutes, or issue a stop through the plugin as soon as retrieval completes.

```bash
"${m6pod[@]}" retrieval-plan --bundle "$BUNDLE" --pod "$POD" --price "$PRICE" --spent "$SPENT"
"${m6pod[@]}" pull "${target[@]}"
```

Only the report, finished records, adapter configurations and SafeTensors are fetched. Recheck hashes, configuration, input signatures, actual answer counts, strict scores and tensor contents locally. The verification receipt and report go under `bench/out/m6b2/runpod/<cycle>/results/` and adapters under the ignored local models directory. A partial receipt preserves finished results. A hard interruption before publication needs a queue resume. Keep the original Pod until all required outputs verify. Only then release its disk through the authenticated plugin after confirming the exact Pod and receipt. There is no automatic deletion.

## Separate 50k cycle

Only after separate approval, use `"${m6pod[@]}" prepare --approved-50k-winner "$WINNER"` where `WINNER` is one of the five 20k run IDs. Use its newly printed bundle, `--cycle 50k` on subsequent commands, at most 16 hours and the cumulative actual `--spent`. The selection keeps the winner's prompt and method. No held-out test command is part of this workflow.
