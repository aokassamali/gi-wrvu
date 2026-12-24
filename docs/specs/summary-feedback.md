# Summary: filter, shorter table, call week calendar and a visual hospital check

Status: approved, being built. Goes out in the next app release and refreshes the browser demo.

## Goal

Four changes after a first user tried the demo:

1. See what is in the chart, and look at chosen case types only.
2. Reach Hospital check and Call weeks without scrolling past every case.
3. Mark call weeks on a calendar. Adding one must never hide the total.
4. See how the hospital's figures compare without reading a table.

## Out of scope

- Uploading or dropping in a hospital report. We need to see a real one first. The existing CSV comparison stays.
- Call credit for single nights or weekends. We do not know the hospital's rule yet.
- Changes to recorded credit, codes, pay formulas or the print page's content.

## Milestone 1. Chart filter, flex sig and the table

**Case types**
- Flex sig gets its own name and color. Today it is counted under Other.
- Other keeps anything without a type. Pointing at or focusing the bar lists what it holds: the number of cases, then up to three by date and the opening words of the note, then "and N more".
- Choose the flex sig color with the palette check next to the existing colors. The others do not change.

**Dropdown**
- One button at the top right of the chart, reading "All case types". It opens a list with a checkbox for All case types and one for each type in the period, including Visits and Call weeks when present.
- Ticking a type unticks All and shows only that type. Ticking more adds them. Ticking All, unticking the last type or ticking every type goes back to All.
- The button shows up to two names, then "3 case types".
- The chart and the Cases table both follow the choice. The bars rescale. The cards at the top and Pace to target always cover everything.
- The choice stays when the period, units, sort, status, page or rows change, and after Edit, Delete and Undo. A type that is not in the new period is dropped.
- The list closes on Escape and on a click outside. It works with the keyboard, a screen reader and without JavaScript.

**Table**
- Add a Type column. On a narrow screen it sits on the case line.
- 10 rows by default. Rows offers 10, 25, 50 and 100, and the choice is remembered on this Mac.
- One page at a time: ‹ Page 2 of 5 ›. The number of pages follows the rows, status and case types. Changing any of them, or the sort, goes to page 1.
- An open case stays in view: after an edit moves it, show the page it is on.
- Replaces Show more. Old addresses with `limit` still open.

**Order on Summary:** cards, Pace to target, chart, Hospital check and Call weeks side by side, Cases, then Pay and More detail.

**Check:** filtered bars add up to the filtered cases for every period; the unfiltered parts still add up to the total; page counts for 0, 1, 10, 11 and 101 cases at each row size; an edited case stays on screen.

## Milestone 2. Call weeks

**The total never disappears**
- When a call week has no value, keep the known total and dollars. Say "1 call week is not counted yet" with a button to set the value. This applies to Summary, Pay, More detail, Print and the hospital comparison.

**What a call week is worth**
- Add "wRVUs for each call week" to Call weeks and to My contract. When filled in, it is used as typed.
- When blank, keep today's rule from `DESIGN.md`: 75% of the weekly average, from the hospital's figure, the previous year's log or the benchmark, in that order. Show which one was used.

**Calendar**
- Three months at a time with arrows. Each week is one button. Clicking marks it, and clicking again clears it. It saves at once.
- A marked week is a solid box in the app's navy (#1f4f82, the same as a selected button) with white numbers and a small check mark inside its right edge, so it does not depend on color. Screen readers hear "On call".
- The seven days fill the width of the card. Leave no empty column beside them.
- "My call week starts on" sets the first day of each row. The default is Monday. Changing it never moves a saved week.
- A saved week is always drawn on its own seven days. Clicking a row that partly overlaps one names that week and offers Remove.
- Future weeks can be marked. They count from their start date.
- Below the calendar: weeks marked, credit so far, and how many are coming up.
- On Summary, the Call weeks card shows the count and credit for the period and opens the calendar.

**Check:** adding a week with no value set leaves every total unchanged; a typed value of 0 counts as 0; weeks across a month end and a year end; changing the start day leaves saved weeks alone; overlapping weeks are refused.

## Milestone 3. Hospital check

**Page**
- A sentence at the top: "The hospital has 12.50 fewer wRVUs than your log", the dollars at her rate, and the months it covers. Only months with a report count, on both sides.
- One row per month: a bar for her log, a bar for the hospital, and the difference in words. A month without a report shows two boxes, Hospital cases and Hospital wRVUs, and Save. Visits and Source are under "More fields".
- "Worth checking first": cases still to review, lines with no value, call weeks not counted. It says these can overlap and do not prove the cause.
- The full table with both credit modes and the CSV comparison stay under "More detail".

**On Summary**
- When the bars are by month, a thin gray bar under each one shows the hospital's total. It appears only for months with a report, and only with all case types selected, because the hospital's figure is one total.
- Weekly bars never show it, because the report covers a whole month. The Hospital check card still gives the difference.
- The card reads "No hospital report yet" with an Add button until there is one.

**Check:** the sentence, rows, card and today's table give the same numbers; missing months are left out on both sides; higher, lower and equal; no rate; no base salary.

## Milestone 4. Demo, tour and help

- The demo starts with a call week value, two marked weeks and three months of made-up hospital figures, one of them different from the log.
- Update the tour, Help answers, guide, `DESIGN.md` and the README picture.
- Browser checks at 1280 and 390 pixels, including the dropdown, pages, calendar and hospital form.

## Files

`src/giwrvu/reports/summary.py`, `month.py` and `hospital.py`; `src/giwrvu/contract.py`; `src/giwrvu/web/summary.py`, `month.py` and `tour.py`; the `summary_*`, `month`, `hospital_month` and `contract` templates; `tracker.css` and `tracker.js`; `scripts/build_web_demo.py` and `web_demo_check.mjs`; tests beside each.

## Open questions

- Which day does the call week start, and is it always a full week?
- How many wRVUs is a call week worth?
- What does the hospital's report look like, and when does it arrive?

None of these blocks the build. The first two are settings, and the third decides the upload later.
