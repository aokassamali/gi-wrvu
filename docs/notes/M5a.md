# M5a · Draft cases and read-only review

## What changed

- SQLite stores sites, cases, case lines and corrections. Each draft keeps the source text, classified spans, review flags, release and credits. Dropped lines keep their reasons.
- Intake checks the whole submission for long numbers and full dates before saving. You can correct the text or acknowledge each finding individually.
- Add cases accepts one case per line. File drops are read in the browser. For CSV exports it prefers the text column and filters likely identifier columns.
- Review groups cases by level and links the original words to proposed and dropped lines. Confirm, edit, resolve, notes and review later are disabled.
- The separate demo runs all ten golden texts through the matcher, coding engine and work calculator. Month and Credentials are placeholders for M7 and M10.

## Run and test

From the repository root, start the demo and open [Review](http://127.0.0.1:8000/review). Stop the server with Ctrl+C. The seed command is repeatable and refuses the default database.

```sh
uv sync --locked
uv run giwrvu demo-seed --db private/demo-m5a.sqlite3
uv run giwrvu serve --db private/demo-m5a.sqlite3
```

To use the normal local database instead, run `uv run giwrvu serve`. This opens the app on the loopback interface only. Visit [Add cases](http://127.0.0.1:8000/add). Use synthetic examples for testing. The identifier warning cannot detect every kind of personal information.

```sh
uv run pytest tests/test_intake.py tests/test_web.py tests/test_demo.py
uv run pytest tests/test_golden.py -m refdata -v
uv run pytest
uv run ruff check
uv run ruff format --check
```

FastAPI handles local routes, Uvicorn runs the server, Jinja escapes the HTML and python-multipart reads form submissions. HTMX 2.0.8 and its license are bundled locally so the warning form works without a CDN. HTTPX2 is used only by the test client.

## Billing concept

A screening exam and a diagnostic exam can be reported differently because the reason for the exam matters.
An incomplete exam requires review of how far the exam went and whether it was reduced or discontinued.
An included line is shown so the reviewer can trace the decision. It adds no separate credit.
Draft credits stay separate from confirmed totals. A missing value is shown as unavailable.

## Check by hand

- Compare the ten cards with the [layout target](../mockups/review.html). Hover or focus a phrase and its code. Check that a struck-through line explains why it was dropped.
- In Add cases, try two lines with a made-up long number and a full date. Accept just one finding. Both lines should remain unsaved. Correct the text or accept both and check the redirect.
- The local reference run showed ten drafts, 19 active lines and 14 dropped lines. Eight cases needed attention and two needed a check. The current engine flags every catalog entry for review. The expandable clear row is exercised using a synthetic reviewed case.
- Both golden paths passed 10/10. All 313 tests and both Ruff checks passed. A clean clone passed 282 tests with 31 reference tests skipped. Chromium checks covered desktop and phone widths, file import, both warning paths, escaping and highlights.

## Design choices and open questions

- The design leaves initial site setup open. A new log gets one generic local site with the setting and place of service unset. Which sites to configure remains a maintainer decision.
- Review opens the most recent submission’s site and stored date. It combines entries at that precision and provides a selector for other groups. Accepted dates and long numbers stay visible as context and cannot change units.
- Demo settings use the golden defaults and day precision. The demo uses the local RVU27A and available practitioner tables for January 2027. Without the fee file it uses all three synthetic tables for January 2099. Those fake codes cannot price golden codes, so the fallback displays unavailable values.
- No open question blocks M5a. Changes to case status and corrections are deferred to M5b.
