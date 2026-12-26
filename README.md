# GI Log

**Get procedure codes and work RVUs from GI case notes, on your own Mac.**

GI Log reads short case notes. If a note is not clear, GI Log asks you a question. It adds your work RVUs (wRVUs) and compares the total with your contract target. Your log stays on your Mac, unless you agree to share cases. GI Log does not ask for patient names, record numbers or birth dates.

### [▶ Try GI Log in your browser](https://aokassamali.github.io/gi-wrvu/)

All the cases in the demo are made up. You do not install anything. For the best results, use a computer.

**[Get GI Log for Mac](docs/INSTALL.md)** · free, Apple silicon or Intel

![The contract Summary in GI Log. It shows 420 confirmed practice cases and 512 wRVUs, which is 22.32 more than the target. A chart shows the progress. Bars show each month by case type. Gray bars below three months show the numbers from the hospital reports.](docs/images/demo-summary.png)

- **Review:** Check the codes for each case. Answer questions such as "same lesion or different lesions?"
- **Summary:** See your pace. Filter the chart and the cases by type. Compare your monthly totals with the hospital reports.
- **My contract:** Enter your rate, target and dates. If your contract gives a fixed credit for each call week, enter that also.

GI Log is a tracking tool. It does not give billing advice. Ask your coding team to make sure that the codes are correct.

## How it works and how to build it

GI Log records work relative value units (wRVUs) and compares them with pay.
You can also do these tasks from the command line:

- Find rows in the Medicare fee schedule.
- Check practitioner pair edits and unit limits.
- Calculate the wRVUs for a case that already has codes.

### GI Log for Mac

To install GI Log, use the [installation and first-run guide](docs/INSTALL.md).
The installation is one command. It operates on Intel and Apple silicon.
The guide includes a practice log. It also tells you how to move to a new Mac.

The [support guide](docs/SUPPORT.md) tells you about local Medicare files,
backups, recovery and diagnostics that protect privacy.
GI Log keeps the log in the user's Library. The log is not in the app or in its
releases, which an update can replace.

**Do not put patient information in free text.** The identifier check does not
always find it.

When you install GI Log, the setting to share confirmed cases is off.
The [feedback guide](docs/SUPPORT.md#encrypted-feedback) tells you about saved
messages, optional technical reports and encrypted delivery to Asad.

On Linux, you can see a preview of the installed Mac screens:

1. Run `uv run --locked giwrvu preview-mac`.
2. Open [the temporary preview](http://127.0.0.1:8011/).
3. To stop the preview, press Ctrl+C.

The preview uses synthetic data. It does not send anything. When you stop it,
it removes its temporary log.

### Reader evaluation

The matcher read the largest number of physician notes correctly. On the
synthetic notes, Qwen3.5-4B had the best results. In three disagreements,
Qwen3.5-4B was correct and the matcher was not. The [evaluation](docs/EVAL.md)
tells you why the matcher is still the primary reader.

| Frozen reader | Physician notes · 95% Wilson interval | Synthetic, with type | No alias overlap, with type | Golden readings |
| --- | ---: | ---: | ---: | ---: |
| **Matcher** | **32/37 (86.49%) · 72.02%–94.09%** | 2,478/5,000 (49.56%) | 686/2,483 (27.63%) | 8/10 |
| Qwen3.5-4B | 29/37 (78.38%) · 62.80%–88.61% | **4,572/5,000 (91.44%)** | **2,271/2,483 (91.46%)** | 7/10 |
| Qwen3.5-0.8B | 21/37 (56.76%) · 40.91%–71.33% | 4,148/5,000 (82.96%) | 1,903/2,483 (76.64%) | 7/10 |

These results are frozen. They show how well each reader finds the actions in a
note, before GI Log adds codes and saved defaults. The two physician worksheets
are now development data.

The app can operate with only the matcher. The
[public model repository](https://huggingface.co/asadkass/gi-wrvu-readers) contains:

- the two adapters from the synthetic training
- the merged 4-bit reader
- the model card.

The Mac installer downloads only the 4-bit reader. Then it makes sure that the
SHA-256 of the file is correct. The reader operates only on your computer.

For instructions, refer to [the local reader on Linux and Mac](docs/LOCAL_READER.md).
The [M6c walkthrough](docs/notes/M6c.md) shows the review choices, the spot audits,
the Accuracy page and the export of confirmed labels.

### Install and test from source

The project uses Python 3.12.

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/).
2. Go to the root folder of the repository.
3. Run these commands:

```sh
uv sync --locked
uv run pytest
uv run ruff check
```

You can run the tests on a clean clone. If `private/refdata/` has no Medicare
data files, the tests with the `refdata` mark do not run. GitHub Actions runs
the checks on each push.

### Review demo

**In the browser.** The [browser demo](https://aokassamali.github.io/gi-wrvu/) opens
Review with ten made-up drafts. Enter only made-up cases. If you reload the tab,
the demo starts again from the beginning.

- To follow a case from Review to Summary, choose **Start tour**.
- To see earlier confirmed cases, open **Summary → Contract**.
- To filter the chart, use **All case types** above the bars.
- To compare three months of reports, use **Hospital check** below the bars.
- To open a calendar with two marked weeks, use **Call weeks** below the bars.

To run the browser demo on your computer, refer to its
[build and checks](docs/notes/M13.md).

**On the Mac.** Choose **Try demo** during setup. You can also choose it in
**More → Settings → Advanced → Checks, setup and demo**. The practice log is
separate from your log. It starts with the same ten drafts and has no sample
contract. For a guided practice session, choose **Help → Start tour**.

The two demos use a fixed value of 1.00 wRVU for each unit. Their label for this
value is **Practice values**.

**From source.** This temporary preview has the same ten cases. Two of them are
already confirmed.

1. Run `uv run --locked giwrvu preview-mac`.
2. Open [the preview](http://127.0.0.1:8011/).
3. Choose **Later → Try demo**.
4. To stop the preview, press Ctrl+C.

**To review the cases:**

1. Open one case at a time.
2. Answer the yellow questions.
3. Check the suggestions below **Take a look**.
4. Confirm the ready cases together.

To go back one step, choose **Undo** at the top of Review. You can do this again
for each earlier step. GI Log counts only confirmed work. For more instructions,
refer to [Add and review](docs/INSTALL.md#add-and-review).

**To keep your changes between sessions,** use a separate demo database:

1. Run these commands:

   ```sh
   uv run giwrvu demo-seed --db private/demo-m5-1.sqlite3
   uv run giwrvu flags --db private/demo-m5-1.sqlite3
   uv run giwrvu serve --db private/demo-m5-1.sqlite3
   ```

2. Open [Review on port 8000](http://127.0.0.1:8000/review).

If local Medicare files are available, this version uses them. If not, it uses
practice values. For help, open **More → Guide**. To see a question again for
future cases, use **Ask me again** in **More → Settings → Advanced**.

### Load a fee schedule and find a code

```sh
uv run python scripts/fetch_refdata.py --release RVU27A
uv run giwrvu lookup 99213
uv run giwrvu lookup 74328 --modifier 26 --release RVU27A
```

The script downloads the CMS ZIP and unpacks it. Then it imports the release into
the local SQLite database. If you load the same release again, the new rows
replace the old rows.

CMS can ask you to review a licence. If this occurs:

1. Follow the steps that the script prints.
2. Save the ZIP as `private/refdata/RVU27A.zip`.
3. Run the command again. The script uses the saved ZIP.

The `lookup` command uses the exact modifier that you give. For the blank
modifier, do not give one. The default release is RVU27A. To use a different
release, select it in the local settings or use `--release`. For more examples,
refer to the [M1 checks](docs/notes/M1.md).

### Check pairs and units

```sh
uv run python scripts/fetch_refdata.py --ncci
uv run giwrvu check 45385 45380
uv run giwrvu check 45385 45380:XS --date 2027-01-01
```

The script selects the quarter for the release in your settings. For 2027Q1, it
can use these files directly from `private/refdata/`:

- the four practitioner PTP text files
- the practitioner MUE CSV file.

Do not change the CMS file names. You can use the ZIPs, the extracted files or a
mixture of the two. If CMS tells you to review a licence, follow the
[M2 download steps](docs/notes/M2.md). Then run the command again.

Write each line as `CODE[:MOD][xUNITS]`. For example, `Z0002:XSx2` is a synthetic
line with two units.

The default date is the first day of the quarter in your settings. If you give a
date, the command uses the quarter for that date. You must load that quarter first.

The command checks column two for a modifier. It also puts a flag on each line
that has too many units. A person must review the clinical reason and the
totals for repeated lines.

### Calculate work RVUs

Load the fee schedule first. Then enter the coded lines. Use the same format as
for `check`.

```sh
uv run giwrvu value 45385 45380:XS --mode full --release RVU27A
uv run giwrvu value 43274x2 43264 74328:26 --mode modifier_adjusted --release RVU27A
```

Each line shows the release, the full credit, the credited value and all
adjustments.

The command uses `credit_mode` and `fee_schedule_release` from your local settings.
The options in the command replace these settings. If you have no local settings,
the defaults are `full` and `RVU27A`.

If a price is missing, the command puts a flag on the line for manual review. The
related totals are then incomplete. For the arithmetic, refer to the
[M3 example](docs/notes/M3.md).

### Settings for a source checkout

The loader uses `private/data/settings.toml` if this file is available. If not, it
reads [the example](sample/settings.example.toml). The values in the example are
placeholders.

To change the settings:

1. Copy the example to `private/data/settings.toml`.
2. Change `fee_schedule_release` from `SAMPLE` to the release that you loaded.

Git ignores the full `private/` folder.

To make sure that the settings load, run this command. It does not show the values.

```sh
uv run python -c "from giwrvu.settings import load_settings; load_settings(); print('Settings loaded')"
```

### Data sources

All files in `sample/` are synthetic. These are the public Medicare references:

- [CMS Physician Fee Schedule](https://www.cms.gov/medicare/payment/fee-schedules/physician)
- [CMS relative value files](https://www.cms.gov/medicare/payment/fee-schedules/physician/pfs-relative-value-files)
- [CMS National Correct Coding Initiative (NCCI)](https://www.cms.gov/medicare/coding-billing/national-correct-coding-initiative-ncci-edits)
