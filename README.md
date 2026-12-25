# GI Log

**Turn GI case notes into procedure codes and work RVUs, on your own Mac.**

GI Log reads short case notes, asks when something is unclear, and tracks your work RVUs (wRVUs) against your contract target. Your log stays on your Mac unless you choose to share cases, and GI Log never asks for patient names, record numbers or birth dates.

### [▶ Try GI Log in your browser](https://aokassamali.github.io/gi-wrvu/)

Made-up cases, nothing to install. Works best on a computer.

**[Get GI Log for Mac](docs/INSTALL.md)** · free, Apple silicon or Intel

![GI Log's contract Summary shows 420 confirmed practice cases and 512 wRVUs, 22.32 ahead of target, with a chart of progress and a monthly breakdown by case type. Gray bars under three months show what the hospital reported.](docs/images/demo-summary.png)

- **Review:** check the codes for each case and answer questions such as "same lesion or different lesions?"
- **Summary:** see your pace, filter the chart and cases by type, and compare your monthly totals with hospital reports.
- **My contract:** enter your own rate, target, dates and, if you have one, a fixed credit for each call week.

GI Log is a tracking tool, not billing advice. Check codes with your coding team.

## How it works and how to build it

GI Log tracks work relative value units (wRVUs) against pay. You can look up
Medicare fee schedule rows, check practitioner pair edits and unit limits,
and calculate wRVUs for an already-coded case.

### GI Log for Mac

Use the [one-line installation and first-run guide](docs/INSTALL.md) on Intel
or Apple silicon. It includes a practice log and instructions for moving to
a new Mac. The [support guide](docs/SUPPORT.md) covers local Medicare files,
backup, recovery and privacy-safe diagnostics. Installations keep the log in
the user's Library, outside the app and its replaceable releases.

Keep patient information out of free text. The identifier check can miss it.
Sharing confirmed cases starts off. The [feedback guide](docs/SUPPORT.md#encrypted-feedback)
explains saved messages, optional technical reports and encrypted delivery to Asad.
On Linux, try the installed Mac screens with `uv run --locked giwrvu preview-mac`.
Open [the disposable preview](http://127.0.0.1:8011/). It uses synthetic data,
never sends anything and removes its temporary log on Ctrl+C.

### Reader evaluation

The matcher read the most physician notes correctly. Qwen3.5-4B led on
synthetic notes and caught three disagreements the matcher missed. The
[evaluation](docs/EVAL.md) explains why the matcher remains primary.

| Frozen reader | Physician notes · 95% Wilson interval | Synthetic, with type | No alias overlap, with type | Golden readings |
| --- | ---: | ---: | ---: | ---: |
| **Matcher** | **32/37 (86.49%) · 72.02%–94.09%** | 2,478/5,000 (49.56%) | 686/2,483 (27.63%) | 8/10 |
| Qwen3.5-4B | 29/37 (78.38%) · 62.80%–88.61% | **4,572/5,000 (91.44%)** | **2,271/2,483 (91.46%)** | 7/10 |
| Qwen3.5-0.8B | 21/37 (56.76%) · 40.91%–71.33% | 4,148/5,000 (82.96%) | 1,903/2,483 (76.64%) | 7/10 |

These frozen results measure action extraction before coding and saved defaults.
Both physician worksheets now serve as development data.

The app works with the matcher alone. The [public model repository](https://huggingface.co/asadkass/gi-wrvu-readers)
contains the two synthetic training adapters, the merged 4-bit reader and the
model card. The Mac installer downloads only the 4-bit reader and verifies its
SHA-256. Inference stays on the computer. See the [Linux and Mac instructions](docs/LOCAL_READER.md).
The [M6c walkthrough](docs/notes/M6c.md) shows review choices, spot audits,
the Accuracy page and the confirmed-label export.

### Install and test from source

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

### Review demo

The [browser demo](https://aokassamali.github.io/gi-wrvu/) opens Review with ten
made-up drafts. Choose **Start tour** to follow a case through to Summary, or
open **Summary → Contract** to explore earlier confirmed cases. Try **All case types**
above the bars. Below them, **Hospital check** compares three months of reports
and **Call weeks** opens a calendar with two weeks marked.
Use made-up entries only. Reloading the tab resets the demo. See the
[browser demo build and checks](docs/notes/M13.md) to run it locally.

On the Mac, choose **Try demo** during setup or under **More → Settings → Advanced → Checks, setup and demo**.
The separate practice log starts with the same ten drafts and no sample contract. Choose **Help → Start tour**
for a guided practice session. Both demos label the flat 1.00 wRVU per unit **Practice values**.

From source, run `uv run --locked giwrvu preview-mac` and open
[the preview](http://127.0.0.1:8011/). Choose **Later → Try demo** to see the
ten cases with two already confirmed in this temporary preview. Stop it with Ctrl+C.

Open one case at a time. Answer the yellow
questions, check suggestions under **Take a look** and confirm ready cases
together. Use **Undo** at the top of Review to go back one step at a time.
Only confirmed work counts. See [Add and review](docs/INSTALL.md#add-and-review).

For a separate demo database that keeps your changes between sessions, run
these commands and open [Review on port 8000](http://127.0.0.1:8000/review).

```sh
uv run giwrvu demo-seed --db private/demo-m5-1.sqlite3
uv run giwrvu flags --db private/demo-m5-1.sqlite3
uv run giwrvu serve --db private/demo-m5-1.sqlite3
```

This version uses local Medicare files when available and practice values
otherwise. Open **More → Guide** for help and use **Ask me again** under
**More → Settings → Advanced** to bring a question back for future cases.

### Load and look up a fee schedule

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

### Check pairs and units

```sh
uv run python scripts/fetch_refdata.py --ncci
uv run giwrvu check 45385 45380
uv run giwrvu check 45385 45380:XS --date 2027-01-01
```

The fetcher selects the quarter for your configured release. For 2027Q1 it can
use all four practitioner PTP text files and the practitioner MUE CSV directly
in `private/refdata/`. Keep the original CMS filenames. The ZIPs also work,
and you can mix ZIPs and extracted files. If CMS requires licence review,
follow the [M2 download steps](docs/notes/M2.md) and rerun the command.

Use `CODE[:MOD][xUNITS]` for each line. For example, `Z0002:XSx2` is a
synthetic line with two units. The date defaults to the first day of the
configured quarter. An explicit date selects its own quarter, which must be
loaded. M2 checks modifier presence on column two and flags excess units per
line. Clinical justification and totals across repeated lines require review.

### Calculate work RVUs

After loading the fee schedule, enter the coded lines using the same syntax as `check`.

```sh
uv run giwrvu value 45385 45380:XS --mode full --release RVU27A
uv run giwrvu value 43274x2 43264 74328:26 --mode modifier_adjusted --release RVU27A
```

Each line shows the release, full credit, credited value and any adjustments.
The command uses `credit_mode` and `fee_schedule_release` from local settings
unless you override them. Without local settings it defaults to `full` and
`RVU27A`. Missing prices flag the line for manual review and leave the affected
totals incomplete. See the [worked M3 example](docs/notes/M3.md) for the arithmetic.

### Settings for a source checkout

The loader uses `private/data/settings.toml` when present. Otherwise it reads
[the example](sample/settings.example.toml), which contains placeholder values.
To customize settings, copy the example to that local path and change
`fee_schedule_release` from `SAMPLE` to the release you loaded.
Git ignores the entire `private/` directory.

To check that the settings load without displaying any values, run

```sh
uv run python -c "from giwrvu.settings import load_settings; load_settings(); print('Settings loaded')"
```

### Data sources

All files in `sample/` are synthetic. The public Medicare references are the
[CMS Physician Fee Schedule](https://www.cms.gov/medicare/payment/fee-schedules/physician),
its [relative value files](https://www.cms.gov/medicare/payment/fee-schedules/physician/pfs-relative-value-files)
and the [CMS National Correct Coding Initiative (NCCI)](https://www.cms.gov/medicare/coding-billing/national-correct-coding-initiative-ncci-edits).
