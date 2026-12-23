# M12 · Medicare files and past months

## What changed

The installed app shows the CMS licence and checks for quarterly files and revisions in the background.
Automatic and manual imports build the replacement tables in small batches while the log stays usable.
Each switch includes a backup, revised draft and set-aside checks, and a comparison for confirmed cases.
Saved case and visit prices now stay with their release. Settings previews a deliberate recalculation by month.
No dependencies or release changes were needed.

## Run and test

On a Mac with this build installed, run `open -a "GI Log"`. Follow [Medicare files](../SUPPORT.md#medicare-files) in setup or Settings. The demo and preview stay offline.

From the checkout, run the focused tests with `uv run --offline --locked pytest -q tests/test_medicare.py tests/test_desktop_storage.py tests/test_ncci.py`.

With the local Medicare files available, run `uv run --offline --locked python private/prompts/measure_lock.py`. It uses a disposable synthetic log and checks that the app has secure deletion enabled. It fails if a page or save fails or takes more than half a second during either load.

The desktop run took 35.46 seconds including setup. The page probe opens a connection and counts cases. The save probe writes and commits a setting.

| Load | Elapsed | Longest page read | Longest save |
| --- | ---: | ---: | ---: |
| First | 15.81 s | 0.041 s | 0.212 s |
| Reload | 18.30 s | 0.131 s | 0.351 s |

Run `uv run --offline --locked python private/prompts/measure_lock.py --edit` to change a synthetic case during each load. It checks the live log and both safety backups for the edits and for leftover working tables. This run took 40.52 seconds. The longest page read was 0.045 seconds and the longest save was 0.363 seconds.

For the full check, run these commands in Bash. They split all test files into three groups.

```bash
files=(tests/test_*.py)
jobs=()
for group in 0 1 2
do
    selected=()
    for ((i=group; i<${#files[@]}; i+=3))
    do
        selected+=("${files[i]}")
    done
    uv run --offline --locked pytest -q "${selected[@]}" &
    jobs+=("$!")
done
status=0
for job in "${jobs[@]}"; do wait "$job" || status=1; done
uv run --offline --locked ruff check && test "$status" = 0
```

## How the switch works

SQLite's write-ahead log lets an open page keep reading its original tables while someone saves. The importer parses each batch before taking the write lock. It builds the new tables alongside the current ones so the large import can pause between writes.

The app compares confirmations and rechecks drafts on a working copy of the backup. If someone saves a change during preparation, the app refreshes the backup and repeats those checks. One short transaction switches all three tables, the checks and the file details together. A quit or failure before commit leaves the old set in use.

Only the connection discarding unused Medicare tables turns off secure deletion. It never edits the case log. Startup removes leftover work after an interruption. Allow disk space for the replacement tables and the backup copy. SQLite can reuse freed space even when the database file stays larger.

## Billing concept

Medicare publishes quarterly releases. The fee schedule gives a work value for a procedure code and modifier.
Practitioner edits say which pairs need attention and how many units may be reported in a day.
The service date determines which quarter supplies those checks.
The hospital may use a particular fee schedule year for credit, so that selection stays separate.

## Check by hand

- On a clean Mac, review the licence, try declining and importing manually, then try accepting. Check the six CMS links and the message on completion.
- Compare March and April checks. Verify the selected fee release against the hospital's contract.
- On a disposable log, check a revision, the monthly preview and a restore from the matching safety backup. Restore replaces the whole log.
- On the Intel MacBook, save an answer and confirm a case while an import is running. Check the result and the matching backup. Repeat the timing check on that hardware.
- The row-count tolerance is 25% each way. Review an unexpected rejection before retrying.

## Open questions

No implementation questions remain. Confirm the contract year with the hospital and verify the live CMS pages on a Mac.
