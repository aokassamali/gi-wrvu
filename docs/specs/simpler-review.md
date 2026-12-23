# A simpler Review

Approved on 22 December 2026. All four milestones are built. See the [milestone notes](../notes/M12.md).

## Goal

Every fact on a case has one place to change it, and every action has the same way back. No coding rule, total, stored record or question changes.

## Before these changes

- Ways back on Review: **Undo** (last confirmation only), **Reopen**, **Reset to suggestion**, **Resume**, and **Change** on an answer. Settings adds another **Undo**, which forgets a saved choice.
- Units can be changed twice in the same panel (− / + and a number box). Screening and the kind of procedure can each appear on the card and again in Edit. A code is added in a different box from a procedure name.
- Four extra buttons elsewhere on the card also open Edit.
- A new user sees the tour offer, the "How to review a day" panel, a Help link and a second Help at the foot of the page.

## The rules

1. **One Undo.** It sits in one place at the top of Review and names what it takes back ("Same lesion. Undo"). It covers the last answer, edit, confirmation, group confirmation or Later. Pressing it again steps back further, until GI Log closes. It also takes back anything that same click saved for the future.
2. **One Edit.** What she told GI Log is a row on the card: select the row to choose again. What GI Log coded is changed under **Edit**. Nothing appears in both.
3. **Two main buttons.** The foot of a card has the total, **Edit**, **More** and **Confirm**.

## What changes

| Now | Then |
| --- | --- |
| Undo for confirmations only | Undo for every action on Review |
| Reopen on a confirmed case | **Edit**, which says the case leaves the total until confirmed again |
| Resume on a case set aside | Gone. Answer, edit or confirm it like any other case |
| Reset to suggestion in Edit | **Start this case over**, in More |
| − / + and a Units box | − / + with the number between them, which can also be typed |
| Add a procedure, and Enter a code | One box that takes a name, a short form or a code |
| Kind and screening choices repeated in Edit | In Edit only when the card has no row for them |
| A modifier box on every line | Modifiers beside the code, with a **Modifier** button on the line |
| "This edit differs from the rule suggestion" after her own edit | No row. The code line already says **Entered during review** |
| Later and Give feedback on this case on the card | In More |
| "How to review a day" panel and the Help at the foot | Gone. The tour and Help cover them |
| Undo beside a saved choice in Settings | **Ask me again** |

## Modifiers

Most arrive on their own, from her words, an answer or a setting. She should rarely need to touch them.

- **On the card** a modifier stays beside its code and links to its Guide entry, as now.
- **In Edit** every line has one **Modifier** button beside − / + and Remove. It opens under that line and nowhere else.
- It lists the modifiers already on the line, each with where it came from and **Remove**. Where an answer added it, it names the answer and links to that row.
- Below are the modifiers the Guide explains, by number and plain name: 59, XS, 52, 53 and 22. **Another modifier** opens a box for any two characters. Names come from `catalog/learn.csv`. PT and 33 follow the screening answer and 26 follows the code, so they are not offered.
- A sentence says what happens to the total, taken from the engine after the change: "Total unchanged", the new total, or the hospital value question that now needs an answer.
- An unlisted code has no Modifier button. The line says that unlisted codes take none.

## Out of scope

Settings layout, Month, Visits and Credentials. Coding rules, questions and their wording. The database, unless Undo cannot be done without it.

## Milestones and checks

1. **One Undo.** Tests: undo each kind of action and compare the case, its lines, answers, saved choices and the month total with the state before. Undo three in a row. A deleted case is skipped. A case changed elsewhere is refused with a clear message. The correction history keeps both steps.
2. **One Edit, with modifiers.** Tests: every modifier in the list and a typed one can be added and removed, with the right sentence about the total under full and modifier-adjusted credit. Every change possible today is still possible, listed one by one. For each sample case, no field can be changed in two places. It works without JavaScript and by keyboard.
3. **The card and page.** Tests: at most four actions at the foot of a card, one Help on the page, no sideways scrolling at 390 and 1280.
4. **Help and tour.** The how-to pages, tour, Guide, setup text, INSTALL and SUPPORT use the new names. A test checks that every button named in a how-to page exists. Merge pages that now describe the same action.

After each milestone the full suite and ruff pass. At the end, repeat the update from v0.11.3 with cases in the log.
