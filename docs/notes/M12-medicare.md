# M12 · Medicare files and past months

## What changed

The installed app checks the CMS licence and looks for quarterly files and revisions in the background.
If CMS replaces a unit file early, only a case missing its quarter’s checks prompts a warning.
Imports verify retained rows and prepare a matching backup and case checks before switching all three tables together.
Confirmed lines keep their release and their own hospital answers. Reopening always uses current settings.
No new dependencies or release changes were needed.

## Run and test

On a Mac with this build installed, run `open -a "GI Log"`. Follow [Medicare files](../SUPPORT.md#medicare-files) in setup or Settings. The demo and preview stay offline.

From the checkout, run the focused tests with `uv run --offline --locked pytest -q tests/test_m12_merge.py tests/test_medicare.py tests/test_desktop_storage.py tests/test_ncci.py tests/test_case_delete.py tests/test_hospital_credit.py tests/test_usage.py`.

The upgrade test uses the first 16 migrations verified against v0.11.3. It covers both older pair table formats, confirmed totals, saved wording and answers, and restoring the pre-upgrade copy. With saved CMS pages available, run `uv run --offline --locked python private/prompts/real_pages.py private/prompts/cms_pages`.

With the local Medicare files available, run `uv run --offline --locked python private/prompts/measure_lock.py`. It uses a disposable synthetic log and checks that the app has secure deletion enabled. It fails if a page or save fails or takes more than half a second during either load.

The merged build took 38.39 seconds including setup. The page probe opens a connection and counts cases. The save probe writes and commits a setting. The previous maximum save took 0.351 seconds.

| Load | Elapsed | Longest page read | Longest save |
| --- | ---: | ---: | ---: |
| First | 16.91 s | 0.043 s | 0.262 s |
| Reload | 20.11 s | 0.047 s | 0.340 s |

Run `uv run --offline --locked python private/prompts/measure_lock.py --edit` to change a synthetic case during each load. It checks the live log and both safety backups for the edits and for leftover working tables. This extra run took 43.56 seconds. Its longest page read was 0.045 seconds. The longest save took 0.133 seconds on first load and 0.348 seconds on reload. The previous build peaked at 0.363 seconds with edits. These are observed waits on this desktop. Repeat both checks on the Intel MacBook.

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

SQLite's write-ahead log lets an open page keep reading its original tables while someone saves. The importer parses each batch before taking the write lock. It builds the new tables alongside the current ones so the large import can pause between writes. The loader asks SQLite to checkpoint when the write-ahead log reaches 256 pages to reduce the work left for a foreground save. The setting applies only to that connection.

The loader copies retained fees, pairs and unit limits from a fixed snapshot, in batches of at most 16,384 rows. Row numbers stay stable even if the live database is reorganized. Before the switch it compares counts and every field in every carried row with the live data. A mismatch stops the load.

The app compares confirmations and rechecks drafts on a working copy of the backup. If someone saves a change during preparation, the app refreshes the backup and repeats those checks. One short transaction switches all three tables, the checks and the file details together. A quit or failure before commit leaves the old set in use.

Only the connection discarding unused Medicare tables turns off secure deletion. It never edits the case log. While the loader has a working copy, deletion leaves the case intact and asks her to try again in a minute. The loader releases that lock after removing its working copies. Startup removes leftover work after an interruption. Earlier backups remain. Allow disk space for the replacement tables and the backup copy.

## Credit and usage

A release change refreshes drafts and cases set aside once. A credit mode change alone refreshes only affected drafts. Monthly totals, hospital comparisons, Review, revision previews and recalculation use the same saved line values. Use **Recalculate past months** to preview a deliberate change of release.

The local usage log records one edit per reopened case after the transaction succeeds. It records automatic and manual load attempts and their outcomes. A check that finds no new files records nothing. The recalculation screen is recognized by both feedback and usage. Sending usage requires case sharing and consent for future usage.

## Billing concept

Medicare publishes quarterly releases. The fee schedule gives a work value for a procedure code and modifier.
Practitioner edits say which pairs need attention and how many units may be reported in a day.
The service date determines which quarter supplies those checks.
The hospital may use a particular fee schedule year for credit, so that selection stays separate.
For 52, 62, 80, 82 and AS, adjusted credit needs a hospital answer. Multiply it by units without another reduction. An old automatic amount cannot supply the answer.

## Check by hand

- On a clean Mac, review the licence, try declining and importing manually, then try accepting. Check the six CMS links and the message on completion.
- Compare March and April checks. Verify the selected fee release against the hospital's contract.
- Try an early quarter change with a case in the outgoing quarter. Check the warning disappears after loading a complete saved set.
- On a disposable log, check a revision, the monthly preview and a restore from the matching safety backup. Restore replaces the whole log.
- On the Intel MacBook, save an answer and confirm a case while an import is running. Check the result and the matching backup. Repeat the timing check on that hardware.
- The row-count tolerance is 25% each way. Review an unexpected rejection before retrying.

## Open questions

No implementation questions remain. Confirm the contract year with the hospital and verify the live CMS pages on a Mac.
