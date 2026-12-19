# AGENTS.md

Instructions for coding agents working in this repository. Read this file and `DESIGN.md` before doing anything.

## What this project is

A local app that turns a GI physician's case notes into procedure codes and work RVUs (wRVUs), tracks them against pay, and tracks credential deadlines. It runs on one laptop, with a local model, and stores no patient identifiers. `DESIGN.md` is the specification. If this file and `DESIGN.md` disagree, stop and ask.

## Who you are working with

The maintainer is a data analyst who is new to medical billing and to production codebases. He designs with another assistant and uses you to implement. Keep changes small and explain them in plain language.

## Hard rules

1. **One milestone per session.** Build only the milestone named in the prompt. Stop when its "Done when" test passes. Do not start the next one.
2. **Never invent medical content.** No code-to-procedure mappings, bundling rules, modifiers or RVU values from your own knowledge. Values come from the downloaded Medicare files. Mappings come from files in `catalog/`, which the maintainer supplies. If a task seems to need a mapping or value that is not in those sources, stop and ask.
3. **No code descriptions in the repository.** Procedure code numbers are fine. The text descriptions are copyrighted by the AMA: never put them in source, tests, fixtures, comments, docs or commit messages. The description column of the fee schedule may be loaded into the local database only.
4. **`private/` is never committed and never quoted.**
   - `private/refdata/`: downloaded Medicare files and their documentation. You may read these.
   - `private/data/`: the real case log, settings, database and receipts. Do not open, print or summarize these files. The app reads them at runtime; you do not.
   - Never copy anything from `private/` into code, tests, logs or messages.
5. **No patient identifiers, ever.** No table, model or form has a field for a patient name, record number, account number or birth date. Importers drop columns that look like identifiers.
6. **Local only.** The only network access is `scripts/fetch_refdata.py` (cms.gov) and the model endpoint on localhost. No telemetry, analytics or third-party APIs.
7. **Synthetic data in the repo.** Everything under `sample/` and `tests/` is made up. Use obviously fake codes (for example `Z0001`) in synthetic fee tables. Tests that need the real Medicare files are marked `@pytest.mark.refdata` and are skipped when `private/refdata/` is empty, so CI passes without them.
8. **Ask instead of guessing.** If a file layout, download link or requirement is unclear, say what you found and ask.

## Engineering conventions

- **Stack:** Python 3.12, `uv` for environments, SQLite through the standard `sqlite3` module with plain SQL migration files, FastAPI with Jinja templates and HTMX (from M5), `pytest`, `ruff`.
- **Dependencies:** add one only when needed, and say why in the milestone note.
- **Numbers:** use `decimal.Decimal` for RVUs and money. Round half up to two places only at the end of a calculation.
- **Releases:** every fee schedule row and every computed value records which release it came from (for example `RVU27A`).
- **Tests first:** write the test for a behavior before the code. Every engine rule has at least one test. Run `uv run pytest` and `uv run ruff check` before finishing.
- **Reasons:** any function that drops, changes or flags a code returns a short machine-readable reason and a plain-language sentence.
- **Settings:** read from `private/data/settings.toml`; keep a documented example at `sample/settings.example.toml`.
- **Layout:** follow the tree in the "Repository" section of `DESIGN.md`.
- **Long runs:** Share a live visual progress view or a terminal command to watch progress when starting a long job. Keep private text out of the display.\n- **Commits:** small, one logical change each, prefixed with the milestone (`M1: load fee schedule`). Commit locally. Do not push.

## At the end of every milestone

Write `docs/notes/M<n>.md` with:

1. What was built, in five lines or fewer.
2. The exact commands to run it and to run its tests.
3. The billing concept this milestone covers (see "Billing concepts" in `DESIGN.md`), explained in plain language in ten lines or fewer, using only facts from `DESIGN.md` and the Medicare documentation in `private/refdata/`.
4. Anything the maintainer should check by hand.
5. Open questions.

Then stop and summarize the same points in your final message.
