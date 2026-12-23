# Simpler Review 1 · One Undo

Review keeps the last 50 steps in memory until the app closes. Undo or Z opens the case again.
One step holds the case rows, lines and readings before and after the click, including other drafts that a saved answer refreshed.
Undo restores them in one transaction and reverses each saved choice that still matches. Corrections keep both changes.
You can work directly on a case set aside. **Start this case over** is in **More** and can itself be undone.
No database migration or new dependency was needed.

## Run and test

Run `uv run --locked giwrvu preview-mac`. Open [the disposable preview](http://127.0.0.1:8011/) and choose **Later** and **Try demo**.

```bash
uv run pytest -q tests/test_review_undo.py tests/test_m11d.py tests/test_case_delete.py tests/test_tour.py tests/test_medicare.py
printf '%s\n' tests/test_*.py | xargs -n 11 -P 7 uv run pytest -q
uv run ruff check
```

## What counts toward the month

The work part of an RVU is the basis for pay. Only confirmed cases count toward the monthly total.
Reopening takes a case out of that total until it is confirmed again.
Undoing a reopening restores the confirmed lines with their original Medicare release and credit mode.

## Check by hand

- In the practice tour, change a count, open **More**, start over and confirm. Check the credit before and after Undo.
- On a long Review page, scroll and try Z several times. With a screen reader, listen for one announcement per step, including while a double-check is pending. With scripts off, use the Undo button.
- In two windows, edit the same draft and try the older Undo. Check that the newer change remains.

## Limits and open questions

Deleting a case is permanent. Undo skips deleted members of a group. If another change made a step stale, Undo refuses it and removes older steps for that case. A late AI result stays. A private note and the complexity form keep their own saves.
The stack and its messages stay out of storage, logs and exports. The existing usage event for undoing a confirmation is unchanged.

I treated a saved choice changed later in Settings as independent. Undo keeps the newer choice and restores the case. Is that the intended behavior?
The remaining Help and setup wording belongs to milestone 4.
