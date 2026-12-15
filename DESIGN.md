# GI coding and wRVU tracker: design doc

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
| v1 | Case log: add cases by typing or pasting, rule-based code suggestions, review and confirm in the browser, month view with pay math | v0, action catalog |
| v2 | Local model reads free text; clinic visits and consults; hospital report import and comparison | Her MacBook (January), first hospital report |
| v3 | Credentials ledger, calendar reminders, education hours, capture inbox, import of her historical log | Expiration dates, receipts |

## How a case flows

A case passes through seven steps, and only step 2 can involve the model.

1. **Capture.** She types or pastes the day's cases, one per line, with site and date. No names or record numbers.
2. **Extract.** The text becomes actions from a fixed catalog, for example "biliary stent placement, count 2, ducts: right and left hepatic". A rule matcher runs first; the local model handles what it misses. Anything unrecognized is kept as "unmapped" and shown to her.
3. **Code.** Each action maps to a candidate code and units through the reviewed action-to-code table.
4. **Check.** Code applies the inclusion rules, the bundling-pair file, unit limits and required modifiers. Every change carries a reason she can read.
5. **Value.** Code looks up work RVUs and applies the multiple-procedure rules according to her contract settings.
6. **Review.** She sees one card per case and confirms or edits. Edits are saved as corrections and become test cases.
7. **Report.** Confirmed cases roll into the month view and, later, the comparison against the hospital's report.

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
| `cases` | case\_id, service\_date, site\_id, family, raw\_text, indication, screening, dx\_code, details (JSON), status | Date precision is a setting: day, month or year |
| `case_lines` | case\_id, code, modifiers, units, wrvu\_full, wrvu\_credited, reasons (JSON), origin | Origin is suggested or edited |
| `corrections` | case\_id, before, after, created\_at | Her edits, reused as test cases |
| `call_weeks` | week\_start |  |
| `hospital_lines` | import\_id, service\_date, site, billed\_code, modifiers, units, wrvu | Identifier columns are dropped on import |
| `credentials` | id, name, issuer, expires\_on, cycle, window\_days, url |  |
| `payments` | credential\_id, paid\_on, amount, covers\_from, covers\_to, receipt\_path |  |
| `education` | date, title, hours, category, certificate\_path |  |
| `settings` | key, value | Contract and privacy settings |

## Coding engine

The engine is a closed action catalog plus twelve rules in code, each with its own test.

The catalog has one list of actions per family: ERCP, EUS, EGD, esophagoscopy, colonoscopy, sigmoidoscopy and visits. Each action carries attributes such as count, duct, site, technique and exam extent.

### Rules

1. **Diagnostic is included.** A therapeutic code in a family drops that family's diagnostic code.
2. **Inclusion by descriptor.** ERCP stent placement, stent exchange and duct dilation include a sphincterotomy in the same duct.
3. **Repeats count once.** The same technique repeated in one region is one code and one unit (several biopsies, several snare removals).
4. **Per-unit codes.** ERCP stent placement and exchange count per stent, and duct dilation counts per duct. Stricture dilation is one unit however many strictures.
5. **Separate lesions.** Different techniques on different lesions give two codes, the second with modifier 59 or XS, only when her text shows the lesions are separate.
6. **Any-method codes.** Control of bleeding is reported once whatever tools were used, and bleeding caused by the procedure itself is not reported.
7. **Add-on codes.** Cholangioscopy needs a primary ERCP code beside it.
8. **EUS extent.** The EUS code depends on whether the exam was limited or complete. The app asks when the text does not say.
9. **Imaging.** Fluoroscopy is part of every scope procedure. The separate ERCP image-interpretation code is added with modifier 26 only when the "I interpreted the images" box is ticked, and the code follows the ducts imaged: biliary, pancreatic or both.
10. **Bundling pairs.** Every pair of codes on a case is checked against the quarterly file. Indicator 0 means never together; indicator 1 means allowed with a justified modifier.
11. **Unit limits.** Units above the daily limit are flagged.
12. **No dedicated code.** The case is flagged "unlisted". She picks the unlisted code and a comparison code; the engine never force-fits.

### Draft answers for her ten examples

These are drafts for her and the coding team to confirm. Work values are read from the fee schedule file at build time.

| # | Case in short | Draft codes | Rule shown |
| --- | --- | --- | --- |
| 1 | EGD, forceps biopsies of stomach and duodenum | 43239 | Rule 3 |
| 2 | EGD, through-the-scope esophageal dilation | 43249 | Technique picks the code |
| 3 | EGD, ulcer treated with injection, cautery and clip | 43255 | Rule 6 |
| 4 | EUS, needle biopsy of pancreatic mass | 43242 or 43238 | Rule 8 |
| 5 | EUS showing bile duct stones | 43259 or 43237 | Rule 8 |
| 6 | Colonoscopy, forceps removal in transverse colon and cold snare in cecum | 45385, 45380-XS | Rule 5 |
| 7 | Colonoscopy, hot snare in sigmoid; mucosal resection in rectum with avulsion, ablation and clips | 45390, 45385-XS | Rule 5; ablation and closure of the resected lesion are not separate |
| 8 | ERCP, biliary sphincterotomy, sludge sweep, pancreatic stent, cholangioscopy with brushings, biliary metal stent | 43274 x 2, 43264, +43273, 74330-26 | Rules 2, 4, 7, 9; brushings are included |
| 9 | ERCP, needle-knife sphincterotomy, debris sweep, right and left hepatic plastic stents | 43274 x 2, 43264, 74328-26 | Rules 2, 4, 9 |
| 10 | EGD with feeding tube placed through the abdominal wall | 43246 | Single code |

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
- **Unlisted codes:** no value in the file. The case stores a comparison code and the value the hospital assigns.
- **Release:** the setting `fee_schedule_release` picks which year's values count. It defaults to the current release.

### Month and year

The month total is confirmed case credit plus visit credit plus call-week credit. For a call week, the contract credits 75% of her average weekly wRVUs from the previous year, where A is that average:

```latex
W_{\text{call}} = 0.75 \times A_{\text{weekly, prior year}}
```

In her first year, A is the weekly equivalent of the benchmark median, entered as a setting.

Performance pay uses the contract rate r per wRVU, the scorecard incentive s (0 to 0.05) and base salary B, all read from settings:

```latex
P = r \cdot W \cdot (1 + s) \qquad \text{payout} = \max(0,\; P - B) \qquad W^{*} = \frac{B}{r\,(1+s)}
```

The month view shows W against the break-even W\* prorated to date.

## Interface

The interface is a small web app served from her own laptop and opened in the browser, with four screens.

| Screen | What she does there | What it shows |
| --- | --- | --- |
| Add cases | Pastes text, drops a text file, or types cases one per line; picks site and date | A warning before saving if the text contains a long number or a full date |
| Review | Confirms or edits each case; one key approves | One card per case: her words, the suggested codes, the reason for each change, wRVUs, and flags such as "unlisted" or "extent not stated" |
| Month | Reads totals | Counts by procedure type, wRVUs against break-even, trend by month, and discrepancies once hospital reports exist |
| Credentials | Records a payment, attaches a receipt | What is due and when, what each payment covered, education hours against each requirement |

The Review screen matters most, because it is where a wrong code is caught before it reaches a claim. Its mockup is a separate design step before M5.

## Model and runtime

The app works with the model switched off; the model only improves how much free text is understood.

- **Stack:** Python 3.12, SQLite, FastAPI with server-rendered pages (Jinja and HTMX), pytest, uv. No JavaScript build step.
- **Extraction order:** a rule matcher (alias dictionary plus fuzzy matching) runs first. The model handles only the text the matcher leaves unmapped.
- **The model's one job:** turn text into a JSON list of actions from the catalog, with schema-constrained output and temperature 0. It never outputs a code or a value.
- **Model access:** an OpenAI-compatible endpoint, so the server is swappable: llama.cpp on the development PC, an MLX or Ollama server on the MacBook.
- **Model choice:** made at M6 by scoring candidates on the golden set, not before.
- **Development:** Windows PC under WSL2, with Codex in VS Code.
- **Deployment (January):** her MacBook with 24GB memory. The app runs as a login service, checks at startup that disk encryption is on, and writes a nightly encrypted backup to a folder she chooses.
- **Capture inbox (later):** a plain-text note or email she writes at work, with no identifiers, pulled into the Add cases screen. The database and model stay on the laptop.

## Privacy rules

The app is built so that patient identifiers have nowhere to go and nothing leaves the laptop.

1. **No identifier fields.** No table has a name, record number or birth date column.
2. **Imports drop identifiers.** Any imported column that looks like an ID or account number is discarded before the data is stored.
3. **Free text is checked.** Text with a long digit run or a full date triggers a warning before saving.
4. **Local only.** Local model, local database, no telemetry, and the data folder must not sit in a cloud-synced location.
5. **Date precision is a setting.** Day, month or year, changeable later without losing data already stored at a coarser level.
6. **Synthetic test data.** Everything in the repository is made up. Her real log, contract values and receipts live in a git-ignored `private/` folder.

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

- **Medicare files.** Each user downloads them with the script and accepts the licence shown at download.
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

The first Codex batch is M0 to M2; each milestone is one small session with a test that proves it is done.

| # | Build | Concept learned | Done when |
| --- | --- | --- | --- |
| M0 | Repository skeleton, settings, synthetic sample data, CI | Codes, diagnoses, modifiers | Tests run in CI on the sample data |
| M1 | Fetch and load the fee schedule; a `lookup` command | RVU components, status codes | `lookup` returns the work RVU for a code, modifier and release, and reports "no value" for an unlisted code |
| M2 | Load bundling pairs and unit limits; a `check` command | Bundling, modifier indicator, unit limits | The colonoscopy snare and biopsy pair is reported as "allowed with modifier" |
| M3 | wRVU calculator for a coded case, in both credit modes | Endoscopic families, multiple-procedure rule | Hand-worked examples match to 0.01 |
| M4 | Action catalog, action-to-code table, the twelve rules, rule matcher, coverage report | Most extensive service, units, inclusion | The ten golden examples produce the draft codes; the coverage report runs on the 1,055 texts |
| M5 | Case log and the four-screen interface, Review first | Screening vs diagnostic, discontinued procedures | A pasted day of cases can be reviewed and confirmed in the browser |
| M6 | Local model extraction behind the same interface | Why model output is constrained | A side-by-side report scores model and rule matcher on the golden set |
| M7 | Month view, pay math, call weeks | Productivity pay | Month totals and break-even match a spreadsheet check |
| M8 | Clinic visits, consults and the 2027 visit-complexity modifier | Visit levels | Visits add to the month total |
| M9 | Hospital report import and comparison | Billed vs performed | A sample report produces a discrepancy list |
| M10 | Credentials ledger, payment history, receipts, calendar file export, education hours |  | Due dates appear in her calendar from the exported file |
| M11 | Mac deployment: login service, backup, encryption check, capture inbox |  | The app starts at login on the MacBook |
| M12 | Historical log import with counts by year and type |  | Counts match her spreadsheet |

## Open items

Nothing open blocks M0 to M3; the first item that needs her is the catalog at M4.

| Item | Owner | Needed by |
| --- | --- | --- |
| Fee schedule data file (PPRRVU27 from the RVU27A zip) | Codex download script | M1 |
| Confirmation of the ten draft answers | Her, then the coding team | M4 sign-off |
| What she bills for procedures with no dedicated code: necrosectomy, EUS-guided anastomoses and drainage, portal pressure measurement, wound-vac therapy, septotomy | Her | M4 |
| Whether she bills her own sedation or anesthesia handles it | Her | M4 |
| Review-screen mockup | Claude | M5 |
| Local model choice | Decided on the golden set | M6 |
| Which fee schedule year the contract uses; whether modifiers reduce credit; whether credit follows date of service or date billed | Hospital admin | M7 totals she can trust |
| How unlisted codes are credited | Hospital admin | M7 |
| Benchmark value for the call-week credit and the benchmark line | Hospital admin | M7 |
| Whether the visit-complexity uplift counts toward her wRVUs | Hospital admin | M8 |
| First hospital report with identifiers removed | Her | M9 |
| Exact dates: payer-profile attestation, fluoroscopy permit, DEA registration | Her | M10 |
