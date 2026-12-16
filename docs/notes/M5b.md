# M5b · Review actions

## What changed

- Each card accepts choices, edits and notes. The engine reruns the matcher, coding rules, practitioner checks and work calculation for the changed case.
- Confirm checks every case, line and span. Confirm all clear shows its count and only takes clear drafts for the displayed site and date.
- Review later stores a short reason and moves the case to the last group. Draft totals include parked cases. Reopen returns a confirmed case to draft.
- SQLite keeps the original words, saved choices, release, credit mode and before/after corrections. Existing M5a cases upgrade on startup.
- Notes save on blur after the intake identifier check. They never enter the coding engine. No new dependencies were added.

## Run and test

From the repository root, start a separate demo and open [Add cases](http://127.0.0.1:8000/add). Stop the server with Ctrl+C.

```sh
uv sync --locked
uv run giwrvu demo-seed --db private/demo-m5b.sqlite3
uv run giwrvu serve --db private/demo-m5b.sqlite3
```

```sh
uv run pytest tests/test_review.py tests/test_web.py
uv run pytest tests/test_golden.py -m refdata -v
uv run pytest
uv run ruff check
uv run ruff format --check
```

The full walkthrough uses the locally loaded RVU27A release and practitioner files. With sample tables alone, the golden codes have no work values and can stay blocked. The synthetic tests use the sample catalog and fake fee rows.

## Billing concept

The reason for a colonoscopy affects how it is reported. The reviewer chooses no screening, Medicare screening or other-payer screening.
When a screening exam becomes therapeutic, the engine applies PT for Medicare or 33 for another payer.
For Medicare screening without therapy, the catalog supplies the risk choices.
The reviewer records how far an incomplete exam got. Reduced uses 52 and discontinued uses 53. Medicare incomplete screening or diagnostic colonoscopy takes 53.
Modifier 52 causes no automatic credit change. If the required pricing row is missing, the work value remains unavailable.
An unlisted line can store a comparison code. That code supplies no work credit for the unlisted line.

## Flag controls

A **Needs you** item blocks confirmation until resolved. A **Check** item can be accepted by confirming individually. **Looks right** acknowledges the applicable flags on the displayed line or case. It cannot waive mandatory choices, invalid combinations or an unpriced hand entry. The count on a disabled Confirm includes each separate unmapped span.

| Needs flag | What the reviewer can do |
| --- | --- |
| `needs:procedure_type` | Choose the procedure type. The matcher reads the original text again in that context. |
| `needs:unmapped` | Pick a procedure by label or phrase. Search starts with the current type and general aliases. Include all procedure types widens it. Not a procedure keeps the span as context. |
| `needs:nothing_removed` | Drop line or Keep line on the sweep. |
| `needs:incomplete_exam` | Select the affected line when there is more than one, choose reduced or discontinued and fill in Extent reached. Indicate a Medicare diagnostic exam when applicable. |
| `needs:screening_risk` | Select the applicable Medicare risk in Screening and apply it. |
| `needs:count` | Enter a positive count for the affected action. |
| `needs:variant` | Choose the missing catalog attribute, such as extent, scope, site, ducts, technique or payer. |
| `needs:choice` | Select a catalog variant. A generic prompt without options uses Looks right. |
| `needs:sedation_confirmation` | Choose who provided it. Enter minutes if she provided it. Team provided it adds no sedation line. |
| `needs:partial_interval` | Check the units, edit them if needed and use Looks right. There is no automatic rule for choosing a partial interval. |
| `needs:unlisted` | Enter a valued comparison code or explicitly leave the line without a value. A change of unlisted code requires a fresh decision. |
| `needs:manual_value` | For an unlisted line, use the comparison decision. Otherwise correct the code or pricing modifier, remove the line or park the case. There is no manual credit field in M5b. |
| `needs:no_code` | There is no automatic substitute. Omit the unresolved action and use Add action or Enter code if appropriate, or park the case. |
| `needs:no_lines` | Resolve missing inputs or add a catalog action or valid code. Empty cases cannot be confirmed. |
| `needs:primary` | Add the missing primary action or remove the dependent line. |
| `needs:never_together` | Review the pair and change or remove a conflicting line. No modifier override is available. |
| `needs:unit_limit_exceeded` | Edit units or remove excess lines. The engine checks the aggregate again. |
| `needs:open`, `needs:unsourced` | Review the catalog suggestion, then edit it or use Looks right. This acknowledgement applies only to this case. |

| Check flag | What the reviewer can do |
| --- | --- |
| `check:history_mention` | It was done today, add it restores the actions on that span. Otherwise confirm with it left in history. |
| `check:not_coded` | Confirm to accept the highlighted context. No separate control is needed. |
| `check:debris_found` | Keep line or Drop line. |
| `check:count_and_duct` | Fill in just the missing count or duct, or both if neither was present. |
| `check:assumed_same_duct`, `check:assumed_same_lesion`, `check:assumed_same_site` | Enter missing details on either side of the inclusion to rerun it, or accept the assumption with Looks right. |
| `check:variant`, `check:assumed_default` | Choose another catalog option if offered, or use Looks right. |
| `check:payer` | Use Screening on a colonoscopy or a payer variant when available. Otherwise use Looks right. |
| `check:implied_procedure`, `check:typo`, `check:model`, `check:negated_or_attempted` | Check the source phrase and edit or remove the suggestion, or use Looks right. The model remains off. |
| `check:edited`, `check:unreviewed` | Compare the line with the original words. Edit codes or Looks right. |
| `check:catalog_modifier`, `check:modifier_51`, `check:separate_service`, `check:allowed_with_modifier` | Check the circumstances and add or remove a modifier under Edit codes, or use Looks right. |
| `check:possible_exchange`, `check:removal_plus_placement` | Check the affected lines. Use Edit codes to correct them or Looks right to accept them. There is no automatic exchange decision. |
| `check:fees_unavailable`, `check:ncci_unavailable` | Looks right acknowledges the missing data. No card control can supply a missing reference file. Park the case if needed. |

## Check by hand

1. In a fresh demo, set the date to 2027-01-13 and paste the following three synthetic lines in Add cases. Save the drafts.

   ```text
   Colonoscopy
   Colonoscopy oddword
   Colonoscopy
   ```

2. Confirm should be disabled on the middle example. Choose **Not a procedure** on the extra word. The case moves to Check and the word stays visible.
3. On just one of the other two cases choose **Looks right** on its line. The current catalog marks suggestions for review. Check that **Confirm all clear (1)** moves only that clear case into the confirmed total.
4. Open the confirmed row and choose **Reopen**. Watch its credit return to draft. Use **Edit codes → Add action**, search for `snare` and choose the matching colon action. Check that the code, credit, inclusion explanation and edit flag update.
5. Try J and K to navigate, Enter to confirm, E to edit and L to park a case with a reason. Typing in a field leaves the shortcuts inactive. Resume the parked case.
6. In a note, try a made-up eight-digit number and leave the field. Check that the warning appears before saving. Correct the text or explicitly accept each finding. Reload to check the note.

Chromium checks passed on a fresh demo and a copy upgraded from M5a. The original ten cards fit at widths from 320 to 1280 pixels. The full suite passed 349 tests, including 10/10 for both golden paths. A clean clone without private files passed 318 tests and skipped 31 reference tests. Ruff passed.

## Decisions and open questions

- Review uses the saved day, or the first of a stored month for quarterly checks. A year alone cannot identify a quarter. Recalculation then shows the unavailable-check flag.
- The catalog supplies no separate other-payer screening code without therapy. That choice records the payer and keeps the catalog exam line. Missing work values stay visible as unavailable.
- The application keeps the original date precision and local-only storage. The identifier warning cannot catch every kind of personal information.
- No open question blocks M5b. Hospital-assigned credit entry and monthly reporting remain outside this milestone.
