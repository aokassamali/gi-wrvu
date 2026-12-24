# Simpler Review card, Summary and Settings

Approved 23 December 2026. Replaces the matching parts of the Interface section in DESIGN.md.

**Goal.** Show less at once. Every action is a real button in plain sight. Rare things sit behind one clearly named button.

**Out of scope.** Coding rules, fee schedule loading, sharing, the AI reader, Excel import, any change to credit already recorded for past months.

**Rules for every page**
- Actions are bordered buttons. Blue underlined text is only for links inside a sentence in Help and the Guide.
- One dark button per card or page: the main action.
- Works at 390 px wide without sideways scrolling, with the keyboard, and with a screen reader.
- Plain words. No new medical wording, codes or mappings.

## Part 1. Review card

**Closed cards**
- The whole row is the click target and has an arrow. Click it, or press Enter, to open. Click the top of an open card to close it. One card is open at a time.
- The row shows the words of the case, a label and, when known, the wRVUs. Labels: "1 question", "Loading…", "Ready", "Take a look", "Set aside", "Confirmed".

**Confirming**
- Confirm marks the case confirmed and closes its card in place. It does not disappear. The next case that needs attention opens, as today.
- Confirmed cases stay listed as closed rows under "Confirmed", not inside a second fold.
- Opening a confirmed case does not change any total. It shows the same card with Edit, Delete and More, and the main button reads "Confirmed" with a tick. Pressing it closes the card.

**Buttons on an open card:** Edit, Delete, More, then the main button. While questions are unanswered, the text "Answer 2 to confirm" stands in place of the main button.

**Questions**
- One at a time in a highlighted box: "Question 1 of 2", the question, the existing one-line reason, and the answers as buttons.
- Answered questions are listed under the box with a Change button.

**Edit** opens one form in the card: date, site, what you did, each procedure with its count, modifier by name and a remove button, Add a procedure, Start over, Cancel and Save.
- Nothing changes until Save. Cancel restores the card exactly. Save is one step for Undo.
- A new date uses the code-pair and unit rules for that date, and moves the case to that month. The fee schedule stays the one chosen in the contract, exactly as when a case is added on that date.
- Changing the words reads the case again and replaces its procedures and answers. Say so beside the field before saving. The identifier check runs on the new words, as in Add cases.
- The case keeps its number, private note and complexity.
- Saving a change to a confirmed case takes it out of the total until it is confirmed again. Say so. Save with no change leaves it confirmed.

**Delete** asks inside the card: "Delete this case? This can't be undone." with Delete case and Keep it. The existing facts about backups and copies already sent stay, in one short line.

**More** has four buttons: Set aside for later, Private note, Harder than usual, Copy codes. "Report reminders" appears as a fifth only when the case has any. Give feedback at the top of the page carries the open case when it has a reference. How the case was read moves to the bottom of the Edit form.

**Check:** `tests/test_review_card.py`, `tests/test_review_edit.py`, `tests/test_review_undo.py`, `tests/test_case_delete.py`, `tests/test_tour.py`.

## Part 2. Summary

Replaces Month in the menu. Old Month links keep working.

**Period**
- Month, Quarter, 6 months, Year. Each runs from the first day of that period in the contract year to today. Arrows step back to earlier periods, which show in full.
- The heading gives the dates ("Jan 1 – Nov 17, 2026") and "Year to date", or "Full quarter" for a past one.
- Quarters and halves count from the contract start month in Settings.
- When the contract length is set, a fifth button, Contract, runs from the contract start date to today and shows "Year 1 of 2".

**Four numbers:** wRVUs, Value at your rate, Confirmed cases, Still to review. The value is wRVUs times the contract rate including the incentive, as in the pay formula. It is not take-home pay. Without a rate, that card says "Add your rate" and opens the contract page.

**Pace to target**
- New optional contract settings: contract start date, length in years, and yearly wRVU target. The target field says "Use the number in your contract, or the average your hospital compares you with." The app never supplies a number.
- The target is not reduced for a late start, leave or vacation. A short note says so: "The target is spread evenly over weekdays, so time off and slow weeks show as behind for a while."
- For Contract, the target is the sum of each contract year's daily targets from the start date to the end date.
- The yearly target. When it is blank, use the break-even line and say "wRVUs that cover your salary". With neither, show one line that opens the contract page.
- One daily target everywhere: the yearly target divided by the weekdays in that contract year. The target for any span is that number times its weekdays. The same dates must always give the same gap, whichever button was pressed. The break-even figures on the Pay page use the same rule.
- Shown in words ("72 behind target", with an icon as well as color), a progress bar with a mark for today's expected total, the weekly average, and the weekly amount needed to finish on target.
- A line graph of the running total next to a dashed target line. Both start at zero on the first day of the period and end today. The scale fits the data. The end of each line is labelled with its number. No shading and no negative axis.
- Year also shows the projected total and the projected pay above salary.

**What makes up the total**
- Separate bar chart: weeks for Month and Quarter, months for 6 months and Year. Stacked by type with a legend. A switch changes wRVUs to $, which shows one solid bar. No outlines and no target marks.
- Fixed colors by type, never by rank: Colonoscopy #12A594, EGD #5B6FE0, ERCP #F0835A, EUS #A565C4, Visits #C9930F, Call weeks #D65A8A, anything else gray #8A8F98. Leave out types with no credit in the period.
- Each bar shows its total. Pointing at it or focusing it gives the breakdown in text.

**Cases table**
- Date, Case, wRVUs, Status and an Edit button. Headings sort, and a second click reverses. Buttons filter All, Confirmed, To review.
- Edit opens the same form as Review, under the row. Delete is there too.
- wRVUs are never typed in. Long lists show 50 rows and a Show more button.

**Dates without a day**
- Logs can hold dates saved to the month only. These cases still count in every total for a period that covers their month.
- For the running total, a month-only case counts on the last day of its month, or today when that is earlier.
- Weekly bars need the day. If anything counted in the period has no day, the bars go by month and one line says so.
- When dates are being saved to the month or year, that line has a button, "Save full dates from now on". It changes the existing date setting for new cases only. The app never fills in a day it does not have.

**Before the contract starts**
- The Contract button shows "Starts on" and the date, with no target or pace, until that day. The other buttons work as usual.

**Four buttons** at the bottom, each opening its own page for the chosen period: Pay, Hospital check, Call weeks, More detail. They hold everything the Month page has today. Nothing is lost. Print keeps its content.

**Numbers**
- Bars, cards, pace and table come from the same totals as today's Month report, including split hospital dates, visits, call weeks and credit mode. The parts add up to the total.
- Recorded credit for past months does not change.

**Check:** `tests/test_month.py`, `tests/test_hospital_credit.py`, plus new tests that the parts add up, that two periods with the same dates give the same gap, and that leap years, a contract year not starting in January and an empty log work.

## Part 3. Settings and the rest

- The top line keeps the version and Check for updates.
- Six rows, each opening its own short page with a Back button: My contract, Coding choices, Sharing, Backups, Medicare files and AI reader, Advanced. Each row says its current state in a few words.
- New installs save the full date of each case by default. Setup and Settings still offer day, month or year.
- An existing log keeps the date setting it has now, even when that came from the old default and was never saved. Only the user changes it, in Settings, setup or with the Summary button. Dates already saved never change.
- Old Settings links still land in the right place.
- Every other page follows the button rule above.
- Help, the guide, the tour and INSTALL match the new screens.

**Check:** `tests/test_help.py`, `tests/test_tour.py`, `tests/test_help_controls.py`, every old Settings link in the templates and guides opens the page that holds its content.
