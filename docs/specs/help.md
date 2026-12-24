# Help inside GI Log

Approved 22 December 2026.

## Goal

A physician who has never used GI Log can learn it alone in about five minutes, and later find out how to do any task without leaving the app. Everything works offline.

## What exists today

- A seven-step setup, a ten-case practice demo, and a short introduction to Review.
- A Guide with 21 billing entries, a table of messages and the keyboard shortcuts.
- Missing: practice with someone showing the way, instructions for tasks, and any way to search or ask.
- Also missing: a saved case cannot be deleted, and its date, site or text cannot be corrected. A help page cannot explain a fix that does not exist, so this is milestone 1.

## Out of scope

- An AI chat. The model on the Mac only lists procedures from a note, so chat would need a second large download, would be slow on the 2019 Intel Mac, and could make up billing advice.
- New billing content. The existing Guide entries stay word for word. New pages explain the app, never which code to bill.
- Videos and any new dependency.

## Release order

Everything goes out in one release: feedback box, modifier 52, sharing warning, usage log, this spec, automatic Medicare files and fixed past months. A part that has not passed its check when the release is ready is left out and follows as an update, so one problem does not hold back the rest.

## Milestone 1. Delete a case

- **Delete case** sits under More on a draft or set-aside case. Choose **Edit** first on a confirmed case.
- A second screen shows her words and asks again. Deleting is permanent and has no Undo.
- It removes the case, its lines, readings, answers, note and sharing receipt together, or nothing at all. Freed database space is overwritten, because the usual reason is a patient detail pasted by mistake.
- It says plainly what remains: backups made earlier still contain the case, a copy already shared with Asad is not recalled, and phrases she saved stay under My saved phrases.
- A wrong date, site or text is fixed by deleting the case and adding it again.

**Files:** `src/giwrvu/review.py`, `src/giwrvu/web/app.py`, `src/giwrvu/web/templates/review_case.html`, a confirmation template, tests.

**Check:** tests show that a deleted case leaves no row in any table and no trace of its text in the database file, that month totals do not change, that confirmed cases are refused, and that a failure halfway changes nothing.

## Milestone 2. How-to pages

- **Help** is a link on every page, beside Give feedback. It opens one page: the Ask box, the tour, tasks by group, then the existing Guide. Old `/guide` links keep working.
- Each task has a title phrased the way she would say it, two to six short steps, and a button that opens the right screen. Button names in the steps match the app exactly.
- The text lives in one file, `src/giwrvu/web/howto.csv`: id, group, title, steps, link, link label, search words. Asad can edit it without touching code.

| Group | Tasks |
| --- | --- |
| Add | Add a day of cases · Add from a file · Try a case without saving · What to leave out |
| Review | What Question, Take a look and Ready mean · See which words gave a code · Change an answer · Fix a wrong code · Add a missed procedure · Change a count · Add or remove a modifier · Report an unfinished exam · Mark a case as more complex · Set a case aside · Confirm cases or edit a confirmed case · How Undo works · Delete a case · Teach it a phrase, or remove one · Keep a private note · Copy the codes |
| Month | Read the month page · Full and modifier-adjusted credit · Compare with the hospital · Add call weeks · Print a summary |
| Visits and credentials | Log a visit or consult · Add a credential and its reminder · Record a payment · Log education hours |
| This Mac | Enter contract terms · Coding defaults · Back up and restore · Move to a new Mac · Update the app · Load the Medicare files · AI double-check · Turn sharing on or off · Save feedback · Report a problem through Give feedback |

**Check:** a test opens every link in the file and fails if a page or section is missing, or if a button named in the steps is not in the app's templates. Asad reads every page before release.

## Milestone 3. Ask how to

The box asks “What do you want to do?” Empty input prompts her to enter a question. Every other search shows **Closest pages** with three different how-to titles, best first. All three start closed and open in place. A matching Guide entry appears separately below them and keeps “Your coding team has the final say.”

**Not what you need?** always follows the results. **Use this question in feedback** opens an unsent feedback draft filled with her words. She can edit it and must choose **Save feedback** before anything leaves the Mac. The identifier check runs before saving. The demo cannot send. Search uses a local form submission, keeps the question out of storage, logs and page addresses and needs no model or extra package.

**Ranking.** Use up to two task matches from the word and phrase search first. Fill the remaining places with the closest different tasks from the samples. Each task's title and search words in `howto.csv` supply two samples. The other examples are in `src/giwrvu/web/howto_samples.csv`. Each row has a question and one or more acceptable page IDs separated by `|`.

Compare words, neighbouring word pairs and three- to five-letter pieces within words. Count each feature once per sample and give rarer features more weight. Use cosine similarity and keep each page's best sample score. Ties follow task order, including when no words overlap.

**Check.** Hold out each of the 193 example questions in turn and recompute the sample weights without it. Count a hit if any listed task appears in the first three. Print both scores. Require at least 96% for words plus samples and 79% for samples alone. Prefer samples alone if the word search gains at most two questions. Check three distinct tasks for arbitrary input, a normal lookup under 100 ms, the empty prompt, the draft, identifier checks and privacy.

## Milestone 4. Guided tour

- Runs in the practice demo, so nothing touches the real log. A panel at the top gives one instruction at a time and moves on when she has done it.
- Steps:
  1. Add a made-up case from ready-filled text.
  2. Read the three kinds of card.
  3. Answer the "same lesion?" question on golden case g07 and see what the answer changed.
  4. Use Edit and + to change a count, then More → Start this case over.
  5. Confirm the case, then Undo.
  6. Confirm the ready cases together.
  7. Open Month and see where the credit went.
  8. Find Help and Give feedback, then leave the demo.
- **Back**, **Skip this step** and **End tour** are always there. Progress is remembered. **Start over** resets the practice log only.
- Offered at the end of setup, on the Help page, and once on Review for an existing install. "No thanks" hides that offer for good.
- Works by keyboard, with JavaScript off, and at 390 pixels wide.

**Files:** `src/giwrvu/web/tour.py`, a tour template, `src/giwrvu/desktop/web.py`, `src/giwrvu/demo.py`, tests.

**Check:** a test completes all eight steps, tries every step's Back and Skip, and shows that Start over leaves the real database byte for byte the same. Then the tour is done once by hand in a browser at 390 and 1280 pixels.
