# GI coding and wRVU tracker

This local project is for reviewing GI procedure codes and tracking work relative
value units (wRVUs) against pay. It stores no patient data and does not provide
billing advice. M1 supports local Medicare fee schedule lookups.

## Install and test

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run
these commands from the repository root. The project uses Python 3.12.

```sh
uv sync --locked
uv run pytest
uv run ruff check
```

The tests work on a clean clone. Tests marked `refdata` skip automatically
when `private/refdata/` has no Medicare data files. GitHub Actions runs the
checks on every push.

## Load and look up a fee schedule

```sh
uv run python scripts/fetch_refdata.py --release RVU27A
uv run giwrvu lookup 99213
uv run giwrvu lookup 74328 --modifier 26 --release RVU27A
```

The script downloads the CMS ZIP, unpacks it and imports the release into
local SQLite. If CMS asks you to review a licence, follow the printed steps,
save the ZIP as `private/refdata/RVU27A.zip` and rerun the command. It reuses
the saved ZIP. Loading the same release again replaces its rows.

Lookup uses the exact modifier you supply. Omit it for the blank modifier.
The release defaults to RVU27A unless you select a release in local settings
or pass `--release`. See the [M1 checks](docs/notes/M1.md) for more examples.

## Settings

The loader uses `private/data/settings.toml` when present. Otherwise it reads
[the example](sample/settings.example.toml), which contains placeholder values.
To customize settings, copy the example to that local path and change
`fee_schedule_release` from `SAMPLE` to the release you loaded.
Git ignores the entire `private/` directory.

To check that the settings load without displaying any values, run

```sh
uv run python -c "from giwrvu.settings import load_settings; load_settings(); print('Settings loaded')"
```

## Data sources

All files in `sample/` are synthetic. The public Medicare references are the
[CMS Physician Fee Schedule](https://www.cms.gov/medicare/payment/fee-schedules/physician),
its [relative value files](https://www.cms.gov/medicare/payment/fee-schedules/physician/pfs-relative-value-files)
and the [CMS National Correct Coding Initiative (NCCI)](https://www.cms.gov/medicare/coding-billing/national-correct-coding-initiative-ncci-edits).
