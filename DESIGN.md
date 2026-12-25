# GI Log design doc
 
Dec 15, 2026 · @Asad
 
## Summary
 
A local app turns a GI physician's end-of-day case notes into procedure codes and work RVUs (wRVUs), tracks them against her pay and the hospital's numbers, and reminds her of credential deadlines. It runs entirely on her MacBook.
 
- **Primary goal:** correct codes and an accurate monthly wRVU total she can check against the hospital's report.
- **Secondary goal:** a credentials ledger with due dates, payment history, receipts and continuing-education hours.
- **Never done by the app:** submitting claims, paying dues, logging into portals, or storing patient identifiers.
- **Rule for the model:** it maps her words to a fixed list of actions. Codes, bundling checks and wRVUs are computed in code from Medicare's published files.
- **Human check:** she confirms every suggested code before it counts, and the hospital's coding team reviews the code table once.
- **Build approach:** designed here, implemented with Codex in small milestones, in a public repository that contains no data.
 
## Scope by version
 
Each version is usable on its own, and v0 and v1 need nothing from her hospital.
 
| Version | What works | Depends on |
| --- | --- | --- |
| v0 | Reference engine: Medicare files loaded; a coded case returns checked codes and wRVUs from the command line | Public Medicare files |
| v1 | Case log: add cases by typing or pasting, rule-based code suggestions, review and confirm in the browser, Summary with pay math | v0, action catalog |
| v2 | Local model reads free text; clinic visits and consults; hospital report import and comparison | Her MacBook (January), first hospital report |
| v3 | Credentials ledger, calendar reminders, education hours, capture inbox, import of her historical log | Expiration dates, receipts |
 
## How a case flows
 
A case passes through seven steps, and only step 2 can involve the model.
 
1. **Capture.** She types or pastes the day's cases, one per line, with site and date. No names or record numbers.
2. **Extract.** The text becomes actions from a fixed catalog, for example "biliary stent placement, count 2, ducts: right and left hepatic". The rule matcher is primary. The optional AI double-check runs locally in the background after a draft is saved. Anything unrecognized is kept as "unmapped" and shown to her.
3. **Code.** Each action maps to a candidate code and units through the reviewed action-to-code table.
4. **Check.** Code applies the inclusion rules, the bundling-pair file, unit limits and required modifiers. Every change carries a reason she can read.
5. **Value.** Code looks up work RVUs and applies the multiple-procedure rules according to her contract settings.
6. **Review.** She sees one card per case and confirms or edits. Edits are saved as corrections and become test cases.
7. **Report.** Confirmed cases count in Summary and the comparison with the hospital's report.
 
## Billing concepts
 
Each milestone teaches one idea, in the order the build needs it.
 
| Concept | Plain meaning | Milestone |
| --- | --- | --- |
| Procedure code (CPT) | Five-digit code for what was done. This is what carries RVUs. | M0 |
| Diagnosis code (ICD-10) | Code for why it was done. Carries no RVUs. | M0 |
| Modifier | Two-character suffix that changes how a code is paid: 26 (physician's part only), 59 or XS (separate lesion or structure), 51 (additional procedure), 53 (discontinued), PT or 33 (screening that became therapeutic) | M0, M5 |
| RVU components | Every code has three values: work, practice expense and malpractice. The work value (wRVU) is the basis of her pay. | M1 |
| Status code | Whether a code has values at all. Unlisted codes are priced case by case and carry none. | M1 |
| Bundling pair | Two codes that cannot be billed together, unless the pair allows a modifier and the note justifies it | M2 |
| Unit limit | The most units of one code that make sense in a day | M2 |
| Endoscopic family and base code | Related scope procedures share a base. A second procedure in the family is paid only for what it adds above the base. | M3 |
| Most extensive service | A therapeutic scope includes the diagnostic one, and the same technique repeated in one region is one unit | M4 |
| Screening vs diagnostic | The same colonoscopy is reported differently depending on why it was ordered | M5 |
| Visit levels | Clinic visits and consults are coded by complexity or time; 2027 adds a visit-complexity modifier that raises the work value | M8 |
| Billed vs performed | What the billers submitted can differ from what she coded, in either direction | M9 |
 
## Data sources
 
Every number comes from a public Medicare file fetched by script; nothing licensed or personal is stored in the repository.
 
| Source | Used for | Where it lives |
| --- | --- | --- |
| Medicare Physician Fee Schedule relative value file, 2027 (zip RVU27A, data file PPRRVU27) | Work RVU, status, multiple-procedure indicator and endoscopic base code for each code and modifier | Downloaded by script |
| Correct-coding (NCCI) procedure-to-procedure edits, practitioner version, quarterly | Bundling pairs with their modifier indicator | Downloaded by script |
| Correct-coding medically unlikely edits | Unit limits per code | Downloaded by script |
| Correct-coding policy manual, chapter 6, 2027 | Plain-language rules, encoded as tests | Reference only |
| ASGE 2026 coding sheets (ERCP, EUS, EGD, esophagoscopy, colonoscopy) and the 2027 tri-society update | Code lists and reporting reminders for the action catalog | Reference only, private |
| Her de-identified log (1,055 case texts) | Vocabulary and coverage testing | Private, local |
| Her ten worded examples | Golden test cases | Private; synthetic rewrites in the repository |
 
The fee schedule file has one record per code and modifier. The fields the app uses are: code, modifier (blank, 26, TC or 53), status code, work RVU, facility and non-facility practice expense RVU, malpractice RVU, global period, multiple-procedure indicator (2 = standard rule, 3 = endoscopic family rule) and endoscopic base code.
 
Medicare reissues the file in January, April, July and October (releases A to D). Every stored value keeps its release name so past months can be recomputed under any release.
 
## Data model
 
One SQLite file holds everything, and no table has a field for a patient name, record number or birth date.
 
| Table | Key fields | Notes |
| --- | --- | --- |
| `fee_schedule` | release, code, modifier, status, work\_rvu, pe\_fac, pe\_nonfac, mp, global, mult\_proc, endo\_base | One row per code and modifier per release |
| `ptp_edits` | quarter, col1, col2, modifier\_indicator, effective, deleted | Bundling pairs |
| `unit_limits` | quarter, code, max\_units |  |
| `actions` | action\_id, family, label, attribute schema | The closed catalog the extractor must choose from |
| `action_codes` | action\_id, conditions, code, units\_rule, includes, note, source, reviewed\_at | The reviewed action-to-code table |
| `sites` | site\_id, name, setting | Setting is facility or non-facility |
| `cases` | case\_id, service\_date, site\_id, family, raw\_text, indication, screening, dx\_code, details (JSON), status | New logs save the day by default. She can choose month or year. |
| `case_lines` | case\_id, code, modifiers, units, wrvu\_full, wrvu\_adjusted, wrvu\_credited, agreed\_wrvu, reasons (JSON), origin | The line keeps its own hospital value per unit |
| `hospital_values` | code, modifier, work\_rvu | Optional rules for future matches |
| `feedback_receipts` | case\_id, reference, sent\_version, sent\_at | A successful case upload records its version and UTC time |
| `corrections` | case\_id, before, after, created\_at | Her edits, reused as test cases |
| `case_readings` | case_id, first_reading, second_reading, matcher_version, model_version, final_actions, removed, outcome, tier, holdout, audit, audit_skipped, alias_from_holdout | Both original readings and the reviewed result stay in local SQLite |
| `personal_aliases` | context, phrase, action_id, from_holdout | Local phrases she explicitly chose to remember |
| `call_weeks` | week\_start |  |
| `hospital_lines` | import\_id, service\_date, site, billed\_code, modifiers, units, wrvu | Identifier columns are dropped on import |
| `credentials` | id, name, issuer, expires\_on, cycle, window\_days, url |  |
| `payments` | credential\_id, paid\_on, amount, covers\_from, covers\_to, receipt\_path |  |
| `education` | date, title, hours, category, certificate\_path |  |
| `settings` | key, value | Contract and privacy settings |
 
Four further fields support the review rules: `sites.pos_code` (place of service), `cases.sedation_minutes`, `cases.extent_reached` (for a reduced or discontinued exam) and `case_lines.comparator_code` (for unlisted codes).
 
Three more support the monthly review: `cases.duration_minutes`, `cases.complex` and `cases.complex_reason`. Visits are stored in a `visits` table, one row per visit, and the hospital's own monthly figures in `hospital_months`.
 
## Coding engine
 
The engine is a closed action catalog plus twelve rules in code, each with its own test.
 
The catalog has one list of actions per family: ERCP, EUS, EGD, esophagoscopy, colonoscopy, sigmoidoscopy and visits. Each action carries attributes such as count, duct, site, technique and exam extent.
 
The 18 December catalog adds four actions. `esophageal_manometry` is the pressure study, `transmural_stent_exchange` is exchange through an existing EUS-made connection, `pegj_reposition` covers repositioning the jejunal arm, and `eus_choledochogastrostomy` is the EUS-guided bile-duct-to-stomach drainage entry. The catalog supplies the variants, labels, flags and code choices. A blank code still needs review.

### Rules
 
1. **Diagnostic is included.** A therapeutic code in a family drops that family's diagnostic code.
2. **Inclusion by descriptor.** ERCP stent placement, stent exchange and duct dilation include a sphincterotomy in the same duct.
3. **Repeats count once.** The same technique repeated in one region is one code and one unit (several biopsies, several snare removals).
4. **Per-unit codes.** ERCP stent placement and exchange count per stent, and duct dilation counts per duct. Stricture dilation is one unit however many strictures.
5. **Separate lesions.** Different techniques on different lesions give two codes, only when her text shows the lesions are separate. The separate-service modifier goes on the column-two code of the Medicare pair, which is the placement every payer accepts.
6. **Any-method codes.** Control of bleeding is reported once whatever tools were used, and bleeding caused by the procedure itself is not reported.
7. **Add-on codes.** Cholangioscopy needs a primary ERCP code beside it.
8. **EUS extent.** The EUS code depends on whether the exam was limited or complete. The app asks when the text does not say.
9. **Imaging.** Fluoroscopy is part of every scope procedure. The separate ERCP image-interpretation code is added with modifier 26 only when the "I interpreted the images" box is ticked, and the code follows the ducts imaged: biliary, pancreatic or both.
10. **Bundling pairs.** Every pair of codes on a case is checked against the quarterly file. Indicator 0 means never together; indicator 1 means allowed with a justified modifier.
11. **Unit limits.** Units above the daily limit are flagged.
12. **No dedicated code.** The case is flagged "unlisted". She picks the unlisted code and a comparison code; the engine never force-fits.
 
### Further rules
 
13. **Unlisted codes.** An unlisted code carries no modifiers, appears once per site per session, and stores a comparison code and a one-line description of the procedure.
14. **Temporary codes first.** Where a Category III code describes the service, it is used before any unlisted code.
15. **Reduced or discontinued exam.** For a colonoscopy that does not reach the cecum, the extent decides: past the splenic flexure it is the colonoscopy code with modifier 53; short of the splenic flexure it is reported with the matching flexible sigmoidoscopy code and no modifier. This follows her hospital's coding tips. For any other procedure she chooses modifier 52 (reduced) or 53 (discontinued). In every case she records how far the exam got. Modifier 52 requires a hospital value for adjusted credit.
16. **Removal plus placement.** A stent removed and another placed in the same duct is flagged as a possible exchange.
17. **Sweep with nothing removed.** Stone removal is reported only when stones, sludge or debris came out. A bare "sweep" is flagged for her to confirm.
18. **Sedation.** Sedation codes are added only when she ticks "sedation by me" and enters the minutes. Cases with an anesthesia team get none.
19. **Submucosal dissection.** The dissection codes include closure, biopsy of the same lesion, edge ablation and bleeding control, and are never reported with mucosal resection of the same lesion.
 
### Her defaults
 
These are settings she can change. A saved default is applied without a flag and shown as a quiet note on the line, with one exception for counts.

- **Assume one unless my note says more** starts off. If she saves it, a missing count on a count and duct check uses the existing one-unit suggestion and shows “Counted as 1 · Change” under Take a look. An explicit count always wins. A required or invalid count flagged as needs still blocks.
 
- **EUS extent:** complete, unless her text says limited.
- **Separate-service modifier:** by situation, following her hospital's coding tips: 59 when the same code is repeated (a second stent), XS when a different code was done on a separate lesion or structure. The setting can also force 59 or XS everywhere.
- **Modifier 51:** off or on. When on, it is added to secondary procedure lines, never to add-on, imaging or unlisted lines. The exact placement is for the coding team to confirm.
- **ERCP image interpretation** is on for performed ERCPs, with the code chosen by the ducts imaged.
 
The physician confirmed two more defaults on 18 December 2026. Both start on and can be switched off independently in Settings.

- **Add a balloon sweep to every completed ERCP.** The engine supplies `ercp_stone_removal` when neither a sweep nor a stone phrase was recorded.
- **Add a sphincterotomy to a first ERCP.** The engine supplies `ercp_sphincterotomy` unless there was stent exchange or removal, an earlier ERCP, sphincterotomy or stent mentioned in history, or the words “stent in place”.

She reports both steps in her procedure report. Apply these defaults only during coding, before the existing inclusion and bundling rules. A stent placement can include a same-duct sphincterotomy. Neither default applies to a failed or aborted ERCP. Respect explicit omissions and plans. Show “Added by your default” and “Whether a sweep with only sludge supports this code is with the coding team.” on each default line. The reader and the benchmark report only what the words say.

All three ERCP defaults require at least one ERCP action in the displayed Done list. Check the list before adding any defaults. History, plans and steps under Not done cannot qualify the case.

When today's words identify only the pancreatic duct and contain no biliary wording, hold the automatic sweep and sphincterotomy. Keep explicit actions and the image setting. When a default would otherwise apply, show `check:default_held` and ask “Pancreatic only. Sweep and sphincterotomy were not added. Add them?” Leave both out until she says Yes. Her answer applies to this case alone. The pancreatic-only convention is provisional pending physician confirmation.

### Reading her text
 
The physician clarified the following nine rules on 18 December 2026. Review and the physician sheet show **Done**, **Not done**, **Planned** and **History** in that order. Only a performed action can hide its own plain exam.

1. **Procedure type.** Start from her selection, the log sheet or a named procedure. When all are absent, compare the number of characters explained by each type's aliases. A tie or no evidence needs a type. Keep the base exam when there is no performed intervention. Flag an inferred type, and accept a supplied one quietly. A diagnosis without a performed action gets `check:diagnosis_only` and the question “This note gives only a diagnosis. Was it an exam only, or was something done?” Skip that question for a not-done step, an incomplete exam, or normal findings such as normal, normal exam, unremarkable or no abnormality.
2. **Combined visits.** Procedure words change the active context. EGD with EUS and EGD with ERCP each make one entry. The plain EGD adds nothing, but an explicitly named EGD action stays. Within EUS the word EGD alone does not switch context. For words outside an EUS match, borrow only exact EGD patterns that appear in no other context, including general aliases. The longest borrowed pattern wins, including indications. Borrowed patterns play no part in inferring a procedure type. At intake EUS with ERCP makes two entries. Preserve the words and offsets for each.
3. **Phrases.** Split at line breaks, bars, full stops, commas, semicolons, plus signs and the connectors with, w/, w and and. Keep decimal points within numbers. Ignore connecting words, the date mask and standalone log columns No, Yes, N or Y. Treat a bare number as a count. After a removal, a named instrument following “with” or “w/” is a tool. Keep it with the removal. In ERCP, “stent migrated” is a finding and adds no placement.
4. **Matching.** Choose the longest alias across the active context and general vocabulary. The active context wins a tie. Match tokens of up to three letters exactly. Longer context words allow small spelling errors. General words need at least nine letters for this. Two edits require a shared initial. A same-segment lift or injection belongs to the EMR without a question. Dilation or dilated next to duct, CBD, PD or biliary is a finding without a dilation verb or balloon size. In ERCP a bare Balloon means sweep. A neighboring dilation word or balloon size indicates dilation. For an otherwise unspecified LAMS or AXIOS, cyst, collection or necrosis selects `eus_cyst_drainage`, gastric bypass selects `edge_access`, and outlet obstruction, stricture or stenosis selects `upper_stent`. Keep the variant question if the diagnosis does not decide.
5. **Not done and attempts.** A marker affects its own action only, within the sentence and bar segment. Ignore quoted negation and negative findings. Recognize no, not, without, unable to, deferred, not performed, not attempted, not suitable for, not a good window for and not followed within four intervening words by to. A non-base step in Not done produces no line or credit. Plain negative wording needs no flag. For attempted, failed, unsuccessful, aborted or could not complete ask `check:attempted`, “You tried this and stopped. Count it as a discontinued procedure?” Default to No. “Whether an attempted step can be reported is with the coding team.” Keep the base exam done unless the exam itself was aborted or cancelled, or cannulation failed. Wording about inability to go past, reach, pass or advance puts the ERCP exam under Not done. For other procedure types keep the exam performed and raise `check:attempted`. Retain the incomplete-exam choices in rule 15. Apply rule 17 only to evidence about that sweep, without carrying negation across a bar.
6. **Leftover text.** First remove known findings, anatomy and plain context. Check extra words beside a matched action. Unmatched words without a named action need a choice. Keep a whole unused phrase in an otherwise coded case as context under `check:not_coded`.
7. **Earlier procedures.** Whole-word hx, hx of, h/o, history of, prior and previous introduce history through the next line end, bar, semicolon or full stop. A comma stays within the segment. “Here for”, “presents for” and “now” end the history span and return to today's actions. For sp, s/p or status post, apply the following tests in order. A time phrase in scope (previously, in the past, last year, years ago or before) makes it history. So does surveillance, follow-up, f/u or recheck anywhere in the case. Otherwise, repeating an action outside the span makes the entire span current, once per action. Another non-base action elsewhere makes it history. In the remaining cases read it as done today. Quote the current phrase with `check:sp_read_as_done` and offer Right every time. Earlier actions get `check:history_mention` and “Was this done today instead?” Keep surgeries and anatomy as indications. Never also list a performed action in History.
8. **Measurements.** Match catalog phrases containing a size first. A leftover measurement in mm, cm or Fr, including a range or pair, stays on the nearest action in that phrase or on the case. It cannot change the count.
9. **Plans.** Plan for, will need, consider, referred for, repeat in a number of weeks or months, planned, can discuss and an arrow to a final step introduce plans within the sentence or segment. List the named actions under Planned with `check:planned_mention` and give them no code. A plan naming no catalog action adds nothing.

### Answers for her ten examples
 
She confirmed examples 1 to 7 and 10 on 15 Dec 2026. Examples 8 and 9 each have one point held for the coding team, listed under the table. Work values are read from the fee schedule file at build time.
 
| # | Case in short | Draft codes | Rule shown |
| --- | --- | --- | --- |
| 1 | EGD, forceps biopsies of stomach and duodenum | 43239 | Rule 3 |
| 2 | EGD, through-the-scope esophageal dilation | 43249 | Technique picks the code |
| 3 | EGD, ulcer treated with injection, cautery and clip | 43255 | Rule 6 |
| 4 | EUS, needle biopsy of pancreatic mass | 43242 or 43238 | Rule 8 |
| 5 | EUS showing bile duct stones | 43259 or 43237 | Rule 8 |
| 6 | Colonoscopy, forceps removal in transverse colon and cold snare in cecum | 45385, 45380-59 | Rule 5 |
| 7 | Colonoscopy, hot snare in sigmoid; mucosal resection in rectum with avulsion, ablation and clips | 45390-59, 45385 | Rule 5; ablation and closure of the resected lesion are not separate |
| 8 | ERCP, biliary sphincterotomy, sludge sweep, pancreatic stent, cholangioscopy with brushings, biliary metal stent | 43274 x 2, 43264, +43273, 74330-26 | Rules 2, 4, 7, 9; brushings are included |
| 9 | ERCP, needle-knife sphincterotomy, debris sweep, right and left hepatic plastic stents | 43274 x 2, 43264, 74328-26 | Rules 2, 4, 9 |
| 10 | EGD with feeding tube placed through the abdominal wall | 43246 | Single code |
 
Two points are held for the coding team, and the app follows the code-set rule until they decide:
 
- **Example 8:** she would also report 43262. The code set says 43262 is not reported with a stent placed in the same duct, and both were in the bile duct.
- **Example 9:** she would use 74330 for every ERCP. The code definitions assign 74328 to the bile duct, 74329 to the pancreatic duct and 74330 to both.
 
She can override either on the case card. An override is saved, flagged as differing from the rule, and listed for the coding review.
 
## wRVU and pay math
 
Every case line stores two values, full credit and modifier-adjusted credit, and a contract setting decides which one counts.
 
### Credit for one case
 
Full credit is each code's work value times its units, where w is the work RVU and u the units:
 
```latex
W_{\text{full}} = \sum_i w_i \, u_i
```
 
Modifier-adjusted credit applies Medicare's two payment rules. Within an endoscopic family (codes that share a base code), the highest-valued code counts in full and each other code counts only for what it adds above the base:
 
```latex
W_{\text{family}} = w_{\max} + \sum_{i \neq \max} \max\left(0,\; w_i - w_{\text{base}}\right)
```
 
Across families, the standard rule ranks the groups by value: the highest counts at 100% and each additional one at 50%. The family rule is applied first.
 
These are payment rules. Whether her employer also applies them to wRVU credit is the setting `credit_mode` (full or modifier\_adjusted), to be confirmed with the hospital.
 
### Special cases
 
- **Modifier 26:** the fee schedule has its own row for the code with 26; that row's work value is used.
- **Modifier 53:** the file has values for discontinued colonoscopy only. Other discontinued procedures are flagged for a manual value.
- **Modifiers 52, 62, 80, 82 and AS.** Full credit and its reasons stay the same. For adjusted credit, flag a missing hospital value and ask for the final wRVUs per unit before confirmation. Multiply the answer by units without any further reduction. She can save a rule for that code and modifier and remove it in Settings. Two or more of these modifiers, or one with 26, TC or 53, require a separate answer for that line. Each line keeps its own value even if the rule changes. Older automatic amounts do not count as hospital answers. Choose **Edit** on an older confirmed case to enter one.
- **Unlisted codes:** no value in the file. The case stores a comparison code and the value the hospital assigns.
- **Release:** the setting `fee_schedule_release` picks which year's values count. It defaults to the current release.
 
### Summary and pay
 
The total for a period is confirmed case credit plus visit credit plus known call-week credit. **wRVUs for each call week** on Call weeks and My contract saves the same optional value (`call_week_wrvu`). A number, including zero, applies as entered to all weeks. Reports use current settings for past weeks too. Changing the value leaves the saved dates, case lines and visits alone.

With the field blank, call credit is 75% of the prior weekly average A.
 
```latex
W_{\text{call}} = 0.75 \times A_{\text{weekly, prior year}}
```
 
A comes from the first of these that is available: the weekly figure the hospital gives her, entered as a setting; her own log, when it has confirmed work in every month of the previous contract year, as that year's case and visit credit (without call-week credit) divided by 52; otherwise the weekly equivalent of the benchmark median, entered as a setting. Call weeks shows which source it used for each contract year. A call week is seven days from its start date, counts in the month and contract year of that date, and is added on top of any work logged during the week. These conventions are the app's defaults until the hospital confirms its own.

Credit starts on the first day of the week. Upcoming weeks stay out of totals, pace and projections. Where a week has started but has no value, show the known wRVUs and dollars and count the unpriced weeks separately for the selected period, year to date and each trend month. Hospital comparisons count only weeks in reported months. Show one notice per page, below the four cards on Summary. Use “Set its value” for one week and “Set their value” for several. Print keeps the explanation alone. Each affected trend month shows a short count in plain text.
 
Performance pay uses the contract rate r per wRVU, the scorecard incentive s (0 to 0.05) and base salary B, all read from settings:
 
```latex
P = r \cdot W \cdot (1 + s) \qquad \text{payout} = \max(0,\; P - B) \qquad W^{*} = \frac{B}{r\,(1+s)}
```
 
**Pace.** Summary uses her optional yearly wRVU target. With no target, it uses the wRVUs that cover her salary if she has entered both rate and salary. Value at her rate includes the incentive and is before deductions. Pay always shows salary break-even when available.

For either line, divide the annual amount by the number of Monday to Friday weekdays in the contract year. Multiply by the weekdays in the selected dates, adding each contract year's contribution separately. Keep the annual amount unchanged for a late start or time off. Weekly averages and the weekly amount needed use five weekdays per week. Project the year's total and pay above salary at the average pace per weekday so far.
 
**Credit date.** The setting `credit_date_basis` decides which month a case counts in: date of service (the default), claim submitted, claim posted or payment posted. The last three dates come from the hospital report, not from her entry.
 
**Unlisted work.** Each month lists the cases coded with an unlisted code, with their comparison codes and the comparison work values. Unlisted codes carry no value in the fee schedule, so this list is her material for agreeing credit with her employer.
 
**Monthly review.** When a month falls short, the question is why. More detail breaks the total down by procedure type (cases, wRVUs, wRVUs per case, share of the total) against the average of the three months before, and lists what earned nothing: unlisted lines, lines with no value, and cases still unconfirmed. A print view puts the totals, the breakdown, the unlisted list and the complex cases on one page to bring to the hospital.
 
**Complex cases.** A case can carry its duration in minutes and a mark that it was more complex than usual, with a short reason. Neither changes the coding. More detail shows wRVUs per hour by procedure type and lists the marked cases, which is her material for showing that some work takes longer than its code suggests.
 
**Hospital figures.** The hospital reports totals, not codes. She enters its monthly case count and wRVU total, and Hospital check shows the gap in cases, wRVUs and pay. A line-by-line comparison is possible only if she can obtain a report by case and code.

Compare only months with reports on both sides. Use the contract's credit mode and the same dated lines, visits and call weeks as Summary. Count a split case once across the reported months. Add the monthly amounts before rounding. The table subtracts the hospital total from the log. A positive gap means the hospital reported fewer wRVUs. The dollar gap uses the rate before incentive and needs no base salary.
 
## Interface
 
GI Log opens in a browser on her own laptop. The daily bar has Add cases, Review and Summary. Old Month links still open the monthly report. More opens Visits, Credentials, Guide, Settings and Accuracy. Add cases keeps a small optional procedure type control. It starts on “Work it out” and remembers the last saved site and choice. The preview does not change them.

**Practice values.** In the standalone demo database only, the app can give each demo code a flat 1.00 work RVU and label it “Practice values”. This exception covers the demo's real code numbers. Keep the synthetic fee table in the repository fictitious. Never load practice values into her log.

The Mac practice log starts with ten drafts and no contract. The browser demo adds confirmed history and a sample contract with 8 wRVUs per call week. Each tab dates the cases first, then marks the Mondays three and seven weeks before the current Monday. Use the same Summary report for the last three complete months, including call credit. The newest two hospital reports match the log. The oldest has two fewer cases and 3.00 fewer wRVUs. Keep dated weeks and reports out of the archive.
 
| Screen | What she does there | What it shows |
| --- | --- | --- |
| Add cases | Pastes text, drops a text file, or types cases one per line; picks site and date | A warning before saving if the text contains a long number or a full date |
| Review | Confirms or edits each case; one key approves | One card per case: her words, the suggested codes, the reason for each change, wRVUs, and flags such as "unlisted" or "extent not stated" |
| Accuracy | Checks confirmed readings by month | Agreement, disagreements, audit results, skipped checks and separate holdout results by review outcome |
| Settings | Opens one of six pages or checks for updates | Version and Check for updates above six rows, each with its current state |
| Summary | Chooses a period and checks credit | wRVUs, value at her rate, confirmed cases, cases still to review, pace, a breakdown and the cases table |
| Credentials | Records a payment, attaches a receipt | What is due and when, what each payment covered, education hours against each requirement |
 
**Settings.** My contract, Coding choices, Sharing, Backups, Medicare files and AI reader, and Advanced each open a separate page. Back returns to the matching row. Keep old bookmarks working, opening any fold that contains the destination. Keep the active task open and in view across page changes and in-place updates.

Use bordered buttons for actions throughout the app. Reserve underlined links for sentences in Help and the Guide. Give each card or page one dark main action. Support keyboard and screen reader use at widths down to 390px without horizontal scrolling.

**Summary.** Month, Quarter, 6 months and Year run from their first day through today. Arrows show previous periods in full. The contract year start month anchors quarters, halves and years. An optional start date and length in years add Contract, from the actual start through today or the end of the term. Before it starts, show the start date. Keep the date separate from the month that defines the contract year.

Show the four totals first, then Pace to target and the bar chart. Put Hospital check and Call weeks side by side above Cases. Put Pay and More detail below Cases. Each of these four reports opens separately for the chosen period. Print keeps the existing breakdown and optional pay figures.

**Call weeks.** The Summary card shows how many weeks are marked in the selected period. With none, show only “0 weeks marked”. When all marked weeks are unpriced, say “not counted yet” in place of the amount. When only some are unpriced, show the known credit and how many are missing. The calendar arrows surround the three displayed months’ date range and move independently of the Summary period. Choose a row to mark its seven dates or clear an exact match. The first weekday defaults to Monday. With JavaScript, selecting another day saves it immediately. Without JavaScript, use Save day. Changing the weekday leaves saved dates in place. Show all seven marked days even across rows or months. For a partial overlap, show the saved dates and offer Remove. Refuse overlapping additions. Keep older month-only entries visible and removable. Below the calendar, show one line with weeks so far, their credit and upcoming weeks across the calendar. Always show the first count and omit other zero amounts. Show the value source underneath in smaller text.

The running total and dashed target start at zero. Stack credit by type in Monday to Sunday weeks clipped to the period for Month and Quarter, and by month for longer periods. Dollars use a single bar. Include dates saved to the month whenever the period covers that month. Place them at month end or the last included day, whichever comes first. Use monthly bars when any credit lacks a day. Offer to save full dates for new entries without changing previous dates. A year alone cannot identify a month.

**All case types** lists the types present in the period. The stack order is Colonoscopy, EGD, ERCP, EUS, Flex sig, Visits, Call weeks and Other. Flex sig uses brown (`#8E4A2B`) and Call weeks the same navy as the calendar (`#1F4F82`). Other includes cases without a recognized type. Hovering over a bar or focusing it gives the breakdown, the number of Other cases and up to three dates and short note excerpts. Count a case once in each bar where it contributes.

Choosing types rescales the bars and filters Cases. The totals and pace still cover the full period. Choosing All, every type or no types restores the full view. Keep the choice across navigation and edits, dropping types absent from a new period.

**Hospital check.** The Summary card gives the difference and number of reported months, or offers Add for the first report. With all types selected and bars by month, show a thin gray hospital bar for each reported month. Use one scale for both bars. Leave more space between months than between the two bars for a month. In dollars, both comparison bars use the rate before incentive. The value card still includes the incentive. Hover and keyboard focus give the hospital total and the difference.

Lead with the comparison sentence at 22 px, or 19 px on a 390 px screen. List months newest first. For a missing report, put **Add** beside the month and open the form below. Start with the newest missing report open. For a saved report, put **Edit** to the right of the difference. Show the partial-month note only for saved reports. Show negative corrections as signed numbers with zero bar width.

**More fields** holds visits and source. Keep a full border around each open button. Align the measure names in the **More detail** table. Keep errors and typed values in the affected row. Link to pending cases, lines without a value and unpriced call weeks when present. Keep both credit modes, contract year to date and the line comparison under More detail. The old Month page shares this section. Print keeps its table and optional dollar column.

Use the same saved credit and hospital dates throughout. A split case counts once per period, with only the lines credited in it. Sort by the underlying date and display the month name, day if known, and year. Use commas in large counts and keep graph labels the size of their caption.

Cases has sortable Date, Case, Type, wRVUs and Status columns. On narrow screens show Type beside the case text. Show one page of 10 rows by default. Remember the choice of 10, 25, 50 or 100 locally. Changing sort, status, case types or row count returns to page one. Review's Edit, Delete and Undo update the whole Summary in place. Follow an edited case to its new page if it still matches the filters.

Review uses a single 760px column. Keep the remaining count, confirmed month total, **Help** and any date and site selector in view. A closed row shows an arrow, her words, a question count or status and the wRVUs when known. Click anywhere on the row or press Enter to open it. Only one case opens at a time. Its top closes it. Use bordered controls, one dark main button and a keyboard and screen reader accessible layout down to 390px.

Show one highlighted question at a time with its number, reason and answer buttons. List answered questions below it with **Change**. On **Take a look** cards, put the rows that need attention directly under her words. Keep **Edit**, **Delete**, **More** and **Confirm** in reach. While questions remain, show how many to answer in place of **Confirm**. Confirmation closes the card, leaves it listed under **Confirmed** and opens the next case needing attention.

**Edit** opens one form for the date, site, words, procedures, counts and named modifiers. She can remove a line, **Add a procedure** by name, short form or code, or **Start over** with the original suggestions. Put **How GI Log read it** and the fee schedule at the bottom. **Cancel** discards the form. **Save** applies the whole edit as one step. Keep the case number, private note, duration and complexity. A corrected date moves the case to the new month and sets the year for the reader and the quarter for pair and unit checks. Use the contract’s fee schedule just as in Add cases. Warn beside the words that replacing them runs the identifier check and reads the case again, replacing procedures and answers. Ignore late readings of the previous words.

**More** offers **Set aside for later**, **Private note**, **Harder than usual** and **Copy codes**. Include **Report reminders** only when there are reminders. One section opens at a time. Answering, saving a change or confirming takes a case out of **Set aside**.

**Undo** at the top of Review names the last step. Keep up to 50 steps in memory until GI Log closes. An answer, edit, confirmation, group confirmation, **Set aside for later** or **Start over** can be undone. Restore the case and any unchanged choices saved by the same step together. Skip deleted cases. Refuse a case changed elsewhere and drop its older steps. Keep late AI results for unchanged words. Private notes, duration and complexity save separately. Deleting a case is permanent.

The app also teaches as it goes, because coding is not taught in training and she wants to understand her own credit. Three things serve that:
 
- **Questions name their subject.** Every question quotes the words it is about, and a question that compares two things quotes both.
- **For your report.** Each question carries one line on what the procedure report should state so the code is supported. A case collects these into a short checklist.
- **Guide.** A page of short entries explains the basics, each modifier and the rules by procedure type, with one example each. A modifier on a code line links to its entry.

### Help and practice

**Help** beside **Give feedback** opens the question box, the practice tour, tasks by group and the existing Guide. Keep the old Guide links and entries intact. The editable task list lives in `src/giwrvu/web/howto.csv`. It covers filtering the chart and Cases by type, sorting and paging through Cases, marking calendar rows and adding or editing monthly hospital figures. The last tour step points out the type list and both report cards on Summary before continuing to Help. Billing explanations come from the Guide.

**Ask how to** uses a local form submission and an in-memory index of task titles, search words and made-up questions. Each non-empty question shows three different tasks under **Closest pages**, best first and closed until opened. Show a matching Guide entry below them when available. Keep the question out of addresses, storage and logs. Under every set of results, **Use this question in feedback** opens an unsent feedback draft. Only **Save feedback** authorizes that message after the identifier check.

Offer the eight-step tour at the end of Setup, on Help and on Review for an existing installation. **No thanks** dismisses the Review offer. Start in a separate practice log with made-up cases and practice values. Keep the current step in the demo folder. She can go back, skip or leave early. The tour shows the confirmed total in Summary. **Continue tour** returns to the saved step. **Start over** creates a fresh practice log. Return her to the screen she came from. The preview supports the same steps. Neither mode records usage or sends anything.

Show one invitation above the Review cards. Ask existing sharers about future usage first, then ask usage sharers about future technical reports, then offer to review the Medicare licence, then offer the tour. **Not now** hides the licence reminder for seven local days for those terms. It leaves the decision open in Settings. Missing-file warnings stay visible. A successful load shows the updated quarter on the next page and keeps it under **Settings → Medicare files and AI reader**.
 
### Review, compare and flags
 
Nothing counts toward a total until she has confirmed it, and anything the app is unsure about is marked on the card.
 
**Compare view.** Show her words above the result. Highlight the words for the current question and link each code to its words on hover, focus or tap. In Edit, a procedure added by hand starts with “Written in the note?” set to No. Yes offers “Remember this phrase”. Keep review outcomes, tiers, holdouts and personal phrases as defined below.

**Two readers.** After the identifier check, compare the displayed Done sets for each saved entry using the same plain-exam suppression. A combined visit split into two entries gets two comparisons. Records keep Done, Not done, Planned and History before defaults. The first reading stays in force. A missing, invalid or timed-out second reading leaves the ordinary review flow intact. A pending reading cannot be bulk confirmed. A disagreement raises `needs:readers_disagree` and blocks confirmation until she chooses the first reading, the second reading, or neither and opens the editor. She can still park the case. The engine reapplies defaults, coding and valuation to her choice.

**Spot audits.** A separate hash of the case ID selects one in twenty of all agreements, including flagged cases and cases edited before the second reading arrives. Yes records her confirmation of the reading. Edit opens the editor. Not now records `audit_skipped` and excludes the entry from completed audits. It confirms the case as accepted only if no required choices remain.
 
**Review decisions.** Apply saved answers before asking. “Yes, every time” clears that same check on future cases. **Ask me again** in **Settings → Advanced** brings the question back for future cases. Ask “Is this exactly what your note says you did?” on a spot audit. Use the same outstanding questions to decide what she sees and what the server allows.
 
| Level | Shown when | What she does |
| --- | --- | --- |
| Question | All needs, missing count without the saved choice, screening or payer when work differs or cannot be compared, assumed same duct/site/lesion, debris found, held default, attempted, negated or attempted, possible exchange, removal plus placement unless the current choice is lower credit, and spot audit | Answer before confirming. A spot check includes Not now. |
| Take a look | Diagnosis only, sp_read_as_done, cautious defaults, and remaining checks including unfamiliar flags | Confirm individually. Offer Change for choices and Looks right where available. |
| Ready | No outstanding question or other check | Confirm singly or together |
 
For diagnosis alone show “Only a diagnosis here. Add anything you did.” Keep unmatched text requiring a decision visible. When screening or payer choices have equal work values, keep the current suggestion with Change. Keep a removal question if the current suggestion adds codes or cannot be shown to give lower credit than exchange. This review policy never changes the coding default.

**Review queue.** Sort in the order above, then Set aside. List closed confirmed rows under a heading without another fold. Show missing code-pair checks or fees once at the top for affected dates. Block bulk confirmation for missing checks. Recheck the ready count before confirming the group.
 
**Her own notes.** Each case has a private notes field for her comments on technique, devices or anything to remember. Notes never affect coding and get the same identifier check as case text.
 
**Editing a confirmed case.** Opening a confirmed card, choosing **Edit**, cancelling and saving unchanged all leave the total alone. **✓ Confirmed** closes the card. Explain that saving an actual change takes the case out of the total until she confirms it again. **Undo** restores the previous confirmation. The correction history keeps each step and its undo.

**Deleting a case.** On any card, **Delete** asks “Delete this case? This can't be undone.” beside her words. Offer **Delete case** and **Keep it** with one short reminder about existing copies. The form checks the current revision and rejects later edits. A single transaction removes the case, its answers, note, lines, corrections, readings and sharing receipt. It clears local case attachments while keeping feedback messages. SQLite overwrites freed space and clears the write-ahead log. While a Medicare load holds a temporary copy of the log, deletion leaves the case intact and asks her to try again in a minute. A pending Undo skips the deleted case. Earlier backups, copies already sent to Asad and entries under **My saved phrases** remain.
 
**Pending work stays visible.** Summary counts the cases still to review. More detail lists drafts and cases set aside separately with their provisional wRVUs.
 
**Stored as.** `cases.status` is draft, review\_later or confirmed, and `cases.note` holds her private note. Each case line stores the character span of the phrase it came from, its flag level and its flag reasons.
 
### Credentials, payments and education
 
The Credentials screen answers three questions: what is due next, what she has paid and not yet been reimbursed for, and whether her education hours are on track. The app holds no renewal rules of its own. She enters each credential's expiry date, cycle and requirements, because those belong to the issuer and change.
 
**Credentials.** Each has a name, issuer, kind (license, registration, certification, membership, profile attestation or permit), expiry date, cycle in months, a lead time in days, a link to the renewal page and whether the hospital reimburses it. Status is worked out from today's date: fine, due soon (inside the lead time) or overdue. The app stores no license or registration numbers and no passwords.
 
**Payments.** A payment records the date, amount, the period it covers and an optional receipt file. Saving one offers to move the credential's expiry date to the end of that period. For a reimbursable credential the payment also tracks when it was submitted for reimbursement and when and how much was paid back, and the screen totals what is still owed to her.
 
**Education.** Each entry has a date, title, hours, a category she names and an optional certificate file. A credential can carry one or more hour requirements, each with a number of hours, an optional category and a period. Progress is the hours logged in that period that match the category.
 
**Calendar.** One calendar file holds an all-day event on each expiry date, with reminders at the lead time and one week before. Event identifiers stay the same between exports, so importing a newer file updates the events already in her calendar. On her Mac the file is the fallback. The app writes the same events straight into a calendar she picks in the Calendar app, using the Mac's own scripting, and updates them whenever a credential changes. Her calendar account then carries them to her phone. The app touches only the events it created.
 
**Files.** Receipts and certificates are copied into the app's private data folder, never the repository, and are included in the backup.
 
**Stored as.** `credentials` gains kind, reimbursable and notes. `payments` gains submitted\_on, reimbursed\_on and reimbursed\_amount. A new `education_requirements` table holds credential, hours, category, period start and period end.
 
 
## Model and runtime

### Review of real notes

The physician reviewed 160 notes on 17 December 2026. Four causes of error stood out. The reader treated sp as history, interpreted some diagnoses as interventions, carried negation into unrelated steps or hid an exam, and lacked some device wording and actions. Her answers on 18 December led to benchmark v2, with separate diagnosis banks, exam-only notes, sp and surveillance styles, log columns and diagnosis-dependent device pairs. Benchmark v1 remains available for comparison.

Exact match compares the displayed Done sets with the same plain-exam suppression for all readers. Report the matcher's as-coded view separately. Count history, not-done and planned steps appearing in Done, and extra procedures on exam-only notes. Bare and exam_only_bare require a procedure type. Both physician worksheets now inform development. Use them for regression checks.
 
The app works with the model switched off.
 
- **Stack:** Python 3.12, SQLite, FastAPI with server-rendered pages (Jinja and HTMX), pytest, uv. No JavaScript build step.
- **Extraction order** starts with the rule matcher. The optional AI double-check may suggest actions for review.
- **The model's one job** is to return four JSON lists of action IDs. A grammar limits IDs to the procedure type, with temperature zero. Only the engine assigns codes and values.
- **Model access** uses one Q4_K_M GGUF on Linux, Intel and Apple silicon. The app owns an authenticated llama.cpp process on loopback with logging disabled. The Mac app checks the release hash before use and can measure the local timeout on five synthetic entries. See the [reader guide](docs/LOCAL_READER.md).
- **Reader choice** was settled at M6b-8. Keep the matcher primary and retain the unchanged Qwen3.5-4B v2.1 20k adapter for M6c.
- **Development:** Windows PC under WSL2, with Codex in VS Code.
- **Deployment in M11a.** GI Log starts from Applications and quits with the app. Settings shows the FileVault check. The first open each day saves a local backup and keeps the last 14. The backup ZIP relies on disk protection. The January move uses one private archive without the model. Login service and separate encrypted nightly backups remain future work.
- **Capture inbox (later):** a plain-text note or email she writes at work, with no identifiers, pulled into the Add cases screen. The database and model stay on the laptop.
 
### Reader benchmark and fine-tuned model
 
**M6b-8 decision.** The M6b-7 freeze is released. The matcher remains the primary reader. Keep Qwen3.5-4B, v2.1 trained on 20,000 synthetic notes, unchanged for use as the AI double-check in M6c. Retire Qwen3.5-0.8B from default paths and retain its historical results. No further training or sealed scoring is part of this decision.

[The frozen comparison](docs/notes/M6b7.md) put the matcher first on the physician's 37 fresh notes and last on the synthetic benchmark. The ranking of the matcher against each model reversed. With type, the 4B model led the 0.8B model on both sets.

| Frozen reader | Physician notes | Sealed synthetic notes with type |
| --- | ---: | ---: |
| Matcher | 32/37 | 2,478/5,000 |
| Qwen3.5-4B | 29/37 | 4,572/5,000 |
| Qwen3.5-0.8B | 21/37 | 4,148/5,000 |

The 37 notes are now development data. The sealed synthetic set stays closed. From here on, the only independent check is new entries the physician confirms in the app. Compare her confirmation with the original reading before using the entry to refine the matcher.
 
**Benchmark.** Notes are generated from the catalog: a set of procedures is drawn, then written out in one of several styles (her shorthand, comma lists, full sentences, report-style lines) with optional history mentions, steps that were attempted and not done, sizes and typos. The right answer is known because the procedures were chosen first, and no patient text is involved. Test phrasing comes from a held-out phrase bank that is never added to the matcher's phrase list and never used for training.
 
**Scoring.** A reader takes text and returns a set of catalog actions. It is scored on exact match of the set, precision and recall per action, how often it codes a history or not-done mention, and how often it abstains. Scores are broken down by style and by whether the phrase shares wording with the phrase list. The ten confirmed cases and her real log are scored alongside.
 
**Readers compared.** The rule matcher; a small open model used as it comes; the same model fine-tuned on generated training notes; and a small classifier. Training notes use a separate phrase bank, split from the test bank by phrase.
 
**Role in the app.** The AI double-check can suggest procedures for text with no match. A disagreement with the matcher goes to the physician for review. Only the coding engine picks codes.
 
**Learning from use.** Each new case records the original catalog hash including personal phrases and the model file hash when a second answer is available. A procedure type she supplies after an abstention enables a like-for-like comparison. The original abstention stays in corrections. Keep actions included in another line, record removed actions separately and mark each final action as `read`, `default` or `manual`. A manual addition starts as unwritten. Marking it written offers to remember selected words for that procedure type. Deleting a phrase affects subsequent cases. Her local dictionary never changes the repository catalog.

**Label quality.** Accepted cases are silver. Edited, answered_disagreement, audit_confirmed and audit_corrected are gold. A stable hash of case ID reserves one in five cases as holdouts. Never use those examples to develop rules, build a shared dictionary or train. A personal phrase she explicitly saves from a holdout still works on her laptop. Mark both that source and entries using the phrase with `alias_from_holdout` so they can be kept out of development. Export only confirmed cases with stored readings. Recheck identifiers even if she previously accepted a warning. List refused case IDs and count omitted drafts and parked cases. Omit case dates, contract data, notes about the case and financial amounts.

**Accuracy.** Score confirmed cases against written actions, removing defaults and unwritten manual additions before suppressing plain exams. Keep holdout counts and exact-match rates separate for audited, disagreement, edited and accepted (not checked) cases. Show agreement, who was right on disagreements and completed and skipped audits by stored month, retaining year precision where necessary. After 20 completed audits, estimate each reader's accuracy across paired cases. Weight accuracy on completed audits by the proportion of agreements and accuracy on disagreements by the proportion of disagreements. Never pool the four holdout groups into one observed rate.
 
### Support from a distance
 
Sharing starts off. She can opt in to sharing confirmed cases and future usage, then decide separately about automatic technical reports. Saving feedback authorizes just that message and its selected attachments. Encrypt on the Mac to Asad’s pinned public key before upload.
 
- **Rehearsal.** Every release is installed first on a spare Mac from a clean user account, and the test suite runs on a Mac build machine on every change.
- **Self-check.** A command and a Settings button check the database, migrations, reference data, model file, backup and disk encryption, and say in plain words what is wrong.
- **Technical reports.** The 90-day usage log counts page crashes, browser errors, failed background work, failed starts and unexpected server exits. Store only the screen or task, time, version, repeat count, built-in Python or SQLite error class (otherwise Error) and up to eight GI Log modules and line numbers. Browser reports use only screen, known script and line before the local logger adds time, version and count. For update checks, case sharing and feedback delivery, exclude connection failures and timeouts from technical reports. Keep existing failed operation counts and their error categories. Keep up to 50 distinct errors per UTC day. Ask usage sharers once about future errors, including users who agreed to the earlier log. Only after Yes, try within minutes, at most once per ten minutes. Include waiting reports in **Show what will be sent**. A failed start can be reported on the next open.
- **Give feedback.** She can send up to 2,000 characters with the screen name, app version, message time and a random ID. Each line break counts as one character. The server normalizes line breaks before checking and saving the message. Record numbers, long numbers and full dates block saving. She must clear each possible name for the exact text she submits. On Review, **Give feedback** at the top offers to attach the open case when it has a reference. This starts unchecked and includes only the case text, original readings and random reference. Any identifier warning blocks attachment. An attachment never counts as a confirmed example.
- **Save feedback.** Check identifiers before storing a message in `feedback_messages`. Keep unsaved drafts out of storage and logs. An error page offers an optional message with **Include technical details** checked. Only the selected error travels with it. Save first and try in the background right away, including with sharing off. Keep the history in Settings and allow deletion of waiting messages. After three days of failures, show a notice only under Sharing and record eligible technical errors without the message.
- **Delivery.** One background worker checks waiting cases, usage and saved feedback on open and every four hours. It never makes a page or Quit wait for the network. The token lives in the Mac Keychain. GI Log checks the pinned private repository before creating each encrypted file. The receiver decrypts locally under `private/feedback/`. Only the public recipient is part of the release.
- **Updates.** Opening the installed app checks for a newer stable GitHub release. She chooses Update now or Later before editing. Automatic installation is opt-in. The updater stages a fresh environment and verifies release assets, backs up the database, migrates and reopens with automatic recovery if startup fails. Update checks and downloads include no case data or personal settings.
- **Confirmed-case sharing.** She can inspect the queue, opt in and pause. On opt-in, on open and at each scheduled pass, scan the confirmed export again. Hold back any identifier warning. Encrypt eligible readings, review outcomes, saved phrase markers, holdouts and version information. Omit service dates, sites, private comments and finances. Save a receipt only on successful creation. Retry unsent versions automatically. A restored log needs new consent. The local CSV export remains a separate choice.
- **Usage on the Mac.** Keep 90 days in `logs/usage.sqlite3`, separate from backups and the local troubleshooting log. Remove older entries at most once a day. Record UTC time, app version and a fixed event type. Record full page opens (including Recalculate past months), review steps, question types, AI outcomes and agreement, spot checks and operation results with a fixed error category. Each reopened case counts as one edit after the change is saved. Record automatic and manual Medicare load attempts. A daily check that finds no new files records nothing. Time AI checks and the interval from first opening a card to confirmation in seconds. Mark confirmation times capped at 30 minutes. Count cases confirmed without opening separately and omit timing for them. Case events use the existing random reference. Deletion removes it from unsent entries. No free text, procedure types, codes, actions, procedure counts, service dates, sites, settings or searches enter the log. Demo and preview record nothing.
- **Usage sharing.** New consent covers cases and future usage together. Ask existing case sharers once and return them to the same screen after either answer. Until she agrees, keep usage local and continue sharing cases. Show eligible entries in plain language alongside cases. Send only entries recorded during the current agreement, with cases or by themselves. A usage-only delivery leaves the case reminder unchanged. Count new entries on receipt. List errors by place, version and count, newest first. Include only new occurrences in the Windows notification. Report other usage in aggregates, with a minimum of five distinct cases with timed first confirmations for the median.
- **Sharing reminder.** While sharing is on and eligible confirmed cases are waiting, Review shows one line linking to Sharing after 14 days without a successful case upload. Count from the later of the current opt-in and the last success recorded in the receipts. Retries, messages and technical reports do not reset the clock. The demo and preview omit the reminder.
 
 
## Privacy rules
 
Keep all patient identifiers out of GI Log. Case sharing is off until she chooses it.
 
1. **No identifier fields.** No table has a name, record number or birth date column.
2. **Imports drop identifiers.** Any imported column that looks like an ID or account number is discarded before the data is stored.
3. **Free text is checked.** Possible names, record numbers, long digit runs and full dates trigger a warning before saving. Detection is a precaution and can miss identifiers.
4. **Local by default.** The database and model stay on the computer. Keep the data folder out of cloud sync. Network use is limited to GitHub release checks and updates, the pinned model download, Medicare licence, listing and file requests over HTTPS to cms.gov, and encrypted deliveries to the private repository. CMS requests carry no cookies, personal identifiers, settings or case information. Only future usage can leave the Mac, with case sharing on and consent to share activity. Automatic errors require a separate Yes and include only future technical events. They contain no exception messages, values, typed text, paths or case references. **Save feedback** permits that message and its chosen attachments, including optional technical details, even with sharing off. Never collect unsaved text. There is no other telemetry.
5. **Date precision is a setting.** A new install saves full dates and selects day in setup. Setup and **Settings → Coding choices** offer day, month or year. Summary can switch future entries to full dates. A choice never rewrites saved dates. Dates stay on this Mac and in its backups and are never in shared cases.
   An update, restore or move keeps the incoming log’s date setting, even for an empty log with setup unfinished. Keep a saved choice. If absent, save the earlier setting from the log’s settings file or the old month default before using the new default. Rollback restores the earlier log and its setting.
6. **Synthetic test data.** The repository has only synthetic examples. A developer checkout uses a git-ignored `private/` folder. The installed app keeps its data under `~/Library/Application Support/GI Log/` and uses a separate database for practice.
 
What she may keep on a personal laptop is decided by her hospital's policy. The defaults assume no patient data.
 
## Repository
 
The repository is public and holds code, a download script and synthetic sample data only.
 
```
gi-wrvu/
  README.md
  DESIGN.md
  pyproject.toml
  src/giwrvu/
    refdata/       # fetch and load fee schedule, bundling pairs, unit limits
    engine/        # rules and wRVU math
    extract/       # rule matcher and model client
    web/           # FastAPI app and templates
    credentials/
    reports/
  catalog/         # action catalog and action-to-code table (code numbers only)
  sample/          # synthetic cases and a tiny made-up fee table for demos and tests
  tests/
  scripts/fetch_refdata.py
  private/         # git-ignored: real log, settings, receipts, downloaded files
```
 
Four things stay out of the repository:
 
- **Medicare files.** The installed app shows the current CMS licence as plain text. Only the user's acceptance of that text enables automatic practitioner pair downloads. A changed licence requires a fresh decision. Manual import remains available. The service date determines the quarter for pair and unit checks. If CMS replaces the current unit table early, keep using local checks. Show an availability warning only if the log has a case in that quarter and lacks its checks. A load verifies all carried rows before switching the tables together.
- **Saved credit.** A change of fee release refreshes all drafts, including cases set aside. A change of credit mode alone refreshes affected drafts. Saving changes to a confirmed case uses current contract settings, including the selected fee schedule. Confirmed lines and saved visits keep their release until she applies a revision, recalculates or saves an edit. Monthly totals, hospital comparisons, Review and previews all use the line’s own hospital answer for adjusted credit where one is required. See [Medicare files](docs/SUPPORT.md#medicare-files).
- **Coding sheets and descriptor text.** The code descriptions belong to the AMA; the README links to the sources.
- **Her data.** The log, contract values, credentials and receipts.
- **Personal details.** No names, employer or site names in code, tests or this document.
 
## Evaluation
 
Two test sets measure the engine: a small golden set with confirmed answers and a large coverage set without answers.
 
| Set | Size | Has answers | Measures |
| --- | --- | --- | --- |
| Golden | 10 now, target 100 | Yes, confirmed by her | Whether the suggested actions, codes and wRVUs are right |
| Coverage | 1,055 de-identified case texts | No | How much of her real wording the catalog understands |
 
Metrics, reported for the rule matcher and the model side by side:
 
- **Action match:** share of golden cases where the extracted action set is exactly right.
- **Code match:** share of golden cases where the final code set, modifiers and units are exactly right.
- **wRVU error:** absolute difference per case between computed and confirmed credit.
- **Unmapped rate:** share of coverage cases with at least one unrecognized action.
 
Three practices keep the numbers honest:
 
- **Rule tests:** each of the twelve engine rules has a unit test drawn from a sentence in the policy manual or a coding sheet reminder.
- **Growing golden set:** every correction she makes on the Review screen becomes a golden case.
- **Review badge:** each action-to-code entry is marked reviewed or not, and unreviewed entries show a badge on the case card.
 
The real golden set runs locally; synthetic rewrites of it run in CI.
 
## Milestones
 
The first Codex batch is M0 to M2; each milestone is one small session with a test that proves it is done. After M5 the build order is M7, M8, M9 and then M6: the month view and the hospital comparison serve her main purpose, and the rule matcher already reads most of her text without the model.
 
| # | Build | Concept learned | Done when |
| --- | --- | --- | --- |
| M0 | Repository skeleton, settings, synthetic sample data, CI | Codes, diagnoses, modifiers | Tests run in CI on the sample data |
| M1 | Fetch and load the fee schedule; a `lookup` command | RVU components, status codes | `lookup` returns the work RVU for a code, modifier and release, and reports "no value" for an unlisted code |
| M2 | Load bundling pairs and unit limits; a `check` command | Bundling, modifier indicator, unit limits | The colonoscopy snare and biopsy pair is reported as "allowed with modifier" |
| M3 | wRVU calculator for a coded case, in both credit modes | Endoscopic families, multiple-procedure rule | Hand-worked examples match to 0.01 |
| M4 | Action catalog, action-to-code table, the twelve rules, rule matcher, coverage report | Most extensive service, units, inclusion | The ten golden examples produce the draft codes; the coverage report runs on the 1,055 texts |
| M5 | Case log and the four-screen interface, Review first | Screening vs diagnostic, discontinued procedures | A pasted day of cases can be reviewed in the browser: her text beside the codes, unsure items flagged, clear cases confirmed in bulk, flagged cases resolved one by one, and a confirmed case reopened |
| M6 | M6a benchmarks the matcher. M6b compares it with trained readers. M6c adds Qwen3.5-4B as an AI double-check alongside the primary matcher | Why model output is constrained | A side-by-side report scores model and rule matcher on the golden set |
| M7 | Month view, pay math, call weeks, the monthly review, complex-case notes, a print summary, quick lookup | Productivity pay | Month totals and break-even match a spreadsheet check |
| M8 | Clinic visits, consults and the 2027 visit-complexity modifier | Visit levels | Visits add to the month total |
| M9 | Hospital monthly figures entered by hand and compared; optional line-by-line import | Billed vs performed | A month with hospital figures shows the gap in cases, wRVUs and pay; a synthetic line report produces a discrepancy list |
| M10 | Credentials ledger, payment history, receipts, calendar file export, education hours |  | Due dates appear in her calendar from the exported file |
| M11 | Mac deployment and support from a distance: login service, backup, encryption check, self-check, problem report, feedback notes, one-click update, tests on a Mac build machine |  | The app starts at login on the MacBook |
| M12 | Historical log import with counts by year and type |  | Counts match her spreadsheet |
 
## Open items
 
Nothing open blocks the build through M6. The open points affect coding sign-off and how far the pay totals can be trusted.
 
| Item | Owner | Needed by |
| --- | --- | --- |
| Whether 43262 is reported with a same-duct stent, and whether 74330 is used for every ERCP | Coding team, or the ASGE member coding question service | M4 sign-off |
| Codes for EUS-guided liver-duct, bile-duct, gallbladder and pancreatic-duct drainage, the EDGE access stage, and portal pressure measurement | Her, or the ASGE service | M4 sign-off |
| Which ampullectomy coding she uses: snare, mucosal resection or unlisted | Her | M4 sign-off |
| Whether a same-session drainage is reported beside an unlisted necrosectomy | Coding team | M4 sign-off |
| Review of the full catalog | Coding team | Before she relies on it |
| Review-screen mockup (done, in docs/mockups) | Claude | M5 |
| Which fee schedule year the contract uses; whether modifiers reduce credit; which date a case counts on | Hospital admin | M7 totals she can trust |
| How unlisted codes are credited | Hospital admin | M7 |
| Benchmark value for the call-week credit and the benchmark line | Hospital admin | M7 |
| Whether the visit-complexity uplift counts toward her wRVUs | Hospital admin | M8 |
| First hospital report with identifiers removed | Her | M9 |
| Exact dates: payer-profile attestation, fluoroscopy permit, DEA registration | Her | M10 |
 
