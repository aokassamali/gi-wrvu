# A private update to the AI double-check

Proposal for review. The daily check can signal that enough new labels have arrived. It cannot start training, publish weights or change the installed reader. The maintainer would make the following decisions before the first run.

## When and where to run

**Recommendation** — Plan for roughly two overnight runs a year, each started by the maintainer after reviewing eligibility. Skip a run if either group is too small. Train only on the local RTX 3070 in WSL. Never use Runpod or any other remote trainer for the physician's confirmed cases. Keep inputs, checkpoints, logs and results on local storage outside sync and version control. Disable external experiment tracking.

## Which examples to use

**Recommendation** — Freeze a snapshot through a completed local receipt day. Verify the current confirmed version of each case, repeat the identifier checks and keep one gold label per case. Resolve conflicting versions before inclusion. Use written actions as the target. Exclude unchecked acceptances, defaults, unwritten additions, feedback attachments and any examples influenced by a holdout phrase.

Reserve the stable holdout cases for scoring only. Keep them and the golden regression set out of training, rule development, synthetic generation and tuning. Check for overlapping versions and duplicate text before splitting. Use a separate development split from eligible training cases for any tuning. Leave the sealed benchmark untouched.

**Starting model and mix** — Continue training the published Qwen3.5-4B v2.1 adapter on its pinned base. Verify the original trainable weights against the publication record before starting. Keep the base frozen. Start with equal numbers of eligible gold and synthetic examples, shuffled with a fixed seed. The synthetic examples preserve breadth. Choose the mix and stopping point on development data before scoring. Record the exact inputs, versions, settings and seed privately so the run can be reproduced.

## How to share the GPU

**Recommendation** — Give another local program that uses the GPU priority. Require both programs to use the same file, `~/.local/state/gi-log/gpu.lock`, in the same WSL distribution. Agree on a short renewal interval and test the handoff with synthetic inputs first.

1. Take an exclusive file lock briefly for each read and update. Keep the file in place. Store the owner, process ID, process start time, WSL boot ID, expiry and any priority request. Only the recorded owner may renew or release its claim. Renew every 15 seconds with a one-minute expiry.
2. Clear a claim or request left over from a previous boot or an exited process. Check start time to detect a reused process ID. If a lease expires while its owner is still alive, request a release and wait. Never start a second GPU job on the strength of a timeout alone.
3. The priority program records its request and waits for ownership. Training checks for requests between steps and before claiming an idle GPU. On a request, use the existing [pause handling](../../src/giwrvu/ml/pause.py) just like a single interrupt. Finish the optimizer step, save the checkpoint, exit the worker to free GPU memory, then release ownership. A second interrupt is a forced stop.
4. The priority program claims the GPU first and clears its request. After it exits, the training launcher can reclaim the file and rerun the same command. Reuse the [run signature check](../../src/giwrvu/ml/sweep.py) and [training checkpoints](../../src/giwrvu/ml/adapters.py) to restore weights, optimizer, scheduler, random state and position. Refuse a mismatched resume. After a restart, let the maintainer resume manually.

## What earns a replacement

**Recommendation** — Compare the candidate and the currently installed reader on exactly the same unseen gold holdouts with the same prompts and decoding. Count a win only for an exact match to the written action set. Report paired gains and losses separately for audits, disagreements and edits. Require more correct readings in at least one group and no decline in any group. A tie keeps the current reader.

Also require no decline on the fixed golden set. Compare exact action and code matches and check that absolute wRVU error does not increase with the same rules and fees. Reject incomplete scoring, incompatible output or a failed check. Review aggregate results before approving a replacement. Keep the holdout closed to tuning even after a failed run. Record the snapshot cutoff in `last_retrain` after a completed run so the next review uses fresh labels.

## How to deliver and recover

**Recommendation** — Keep every retrained model private. Never upload it to Hugging Face or include it in a public release. Use a separate location in the pinned private feedback repository for encrypted model files, outside the inbox. Confirm storage limits and test transfer with synthetic weights before choosing a chunk size. Keep the current reader if private transfer is unavailable.

- Pair the Mac once. Keep a new model decryption key in its Keychain. Pin the maintainer's model signing public key in the app. Keep the signing key offline and separate from the feedback receiving key, which stays on the receiver.
- Encrypt the approved adapter for that Mac using an established authenticated encryption library. Sign a manifest covering model version, base and tokenizer revisions, compatible app versions, ordered file sizes and digests, and the final adapter digest. Upload only encrypted files and signed metadata. Exclude training state, examples and reports.
- On explicit approval, fetch with repository-scoped credentials from Keychain. Check the private repository identity, signature, freshness, compatibility and size limits before downloading to a temporary directory. Verify each digest, decrypt locally, verify the assembled digest and load only the expected weight format. Refuse unexpected files or executable content.
- Run a local synthetic reading and validate its output. Switch the active model pointer atomically only after every check passes. Keep the last working reader for rollback if startup or inference fails. An interrupted download or invalid package leaves it active. Rehearse failed verification and rollback before enabling private updates.
