# GI coding and wRVU tracker

This local project is for reviewing GI procedure codes and tracking work relative
value units (wRVUs) against pay. It stores no patient data and does not provide
billing advice. Milestone M0 provides settings, synthetic examples and tests.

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

## Settings

The loader uses `private/data/settings.toml` when present. Otherwise it reads
[the example](sample/settings.example.toml), which contains placeholder values.
To customize settings, copy the example to that local path and edit the copy.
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
