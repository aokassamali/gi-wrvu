# Supporting GI Log on a Mac

Start with the [installation walkthrough](INSTALL.md). On a support call, ask for the version and commit in **Settings** and what the four checks under **This Mac** say. Keep the log off screen. Use **Try demo** to reproduce a problem. The demo has its own database and no access to the real log's backup or export controls.

## Before the first real entry

1. Check hospital policy and **System Settings → Privacy & Security → FileVault**. Keep data, backups and temporary copies out of iCloud Drive, Dropbox and shared folders. Use the physician’s own Mac account. Keep enough free space for an additional release, a database copy, growing backups and the 2.55 GiB optional model.
2. Use the tagged installer in [INSTALL](INSTALL.md). It uses the official uv archive if needed, Python 3.12, a locked application environment and the appropriate [llama.cpp b13132 archive](https://github.com/ggml-org/llama.cpp/releases/tag/b13132). The server archive and model have distinct SHA-256 pins. The applet is compiled and signed locally with an ad hoc signature, then verified.
3. If macOS blocks a file, stop and record which component was blocked. The installer checks quarantine on the reader and does not override Gatekeeper. A paid signing identity is unnecessary for the local build. This does not guarantee that Finder or device management will allow it. For a downloadable app bundle, use [Developer ID and notarization](https://developer.apple.com/macos/distribution/). See [Apple’s security guidance](https://support.apple.com/en-us/102445). Never switch off system protection to finish an install.
4. Open **GI Log** from Applications or Spotlight. If the system Applications folder was read-only, look in the user's Applications folder. Verify that the browser address starts with `http://127.0.0.1:`. The port can change each time. Open it from the Dock again to find a lost tab.
5. Practice in the demo. Leave it and complete the setup pages. Use the [local reader instructions](LOCAL_READER.md) and **Test second reader**. Check the time, timeout and file match. Recheck on the January Mac. The matcher works while the second reader is disabled or unavailable.
6. Load the licensed Medicare files below, then review **Settings → Contract** and **Coding defaults** together. Have her enter private figures herself. Saving contract settings before loading data can leave the example release selected. Check the release again after loading.
7. Choose **Back up now**. Before real use, restore that copy and verify the settings. Create a practice problem report, check the two JSON files and quit from the Dock. Reopen offline, then confirm the data and the daily backup are present.

## Medicare files

The application ships without the Medicare tables. Use the [CMS relative value files](https://www.cms.gov/medicare/payment/fee-schedules/physician/pfs-relative-value-files) and the [Medicare NCCI pages](https://www.cms.gov/medicare/coding-billing/national-correct-coding-initiative-ncci-edits) on her Mac. Review and accept the applicable license there. Use the **practitioner** downloads.

Open **Settings → Open reference folder**. Place these six files in that folder. In Safari make sure the ZIP files stay intact.

- Save the fee schedule as `RVU27A.zip`.
- Keep the CMS filenames for all four Q1 2027 practitioner PTP archives and the practitioner services MUE ZIP. An alternative is to put the five files under `ncci/2027Q1/` within that folder as `ptp-1.zip` through `ptp-4.zip` and `mue.zip`.

Choose **Load local Medicare files**, wait for the page to return and check **Reference data → Loaded**. Check that **Fee schedule release** is **RVU27A** and save. If imports fail, check the quarter and filenames, restore the pre-load backup if needed and repeat. The app never sends log data to CMS. On the new Mac the database already contains the imported tables.

## Where to look

In Finder press **Command–Shift–G** and paste `~/Library/Application Support/GI Log/`. All paths below are relative to this private folder.

| Item | Purpose |
| --- | --- |
| `data/giwrvu.sqlite3` | Log, settings, personal phrases, reviewed answers and Medicare tables |
| `data/files/` and optional `data/settings.toml` | Attachments and any local settings overrides |
| `demo/demo.sqlite3` | Practice only |
| `backups/` | Daily, manual, pre-restore and pre-update snapshots |
| `exports/` | Local staging for moving and problem ZIPs. Finder reveals the selected destination. |
| `models/` | Optional verified reader and unfinished downloads. Each managed version has a hash folder. |
| `refdata/` | Locally obtained reference archives |
| `logs/events.jsonl` | Restricted technical events. The previous log rotates at 128 KiB. |
| `releases/`, `current`, `launch` | Separate installs, selected version and launch script |

## Read a problem ZIP

Only ask for the file named **GI-Log-problem-…zip**. The app never sends it. A backup or move ZIP can contain private data and should never be shared for support. The comment accepts simple support words and can be blank.

- Open `report.json` first. Check app version and commit, macOS and chip, database, reference data, FileVault and backup. Flag levels are totals. Reader states, speed and timeout help distinguish a missing reader from a slow one.
- Open `events.json` for the last 100 allowed events from the current log in UTC. Read from the last successful operation to the first error. A trace identifies Python modules and line numbers in that commit. It omits source, exception messages, arguments and local paths. Reproduce with the matching tag and synthetic entries.
- Ask her to check the local model hash and test speed if a reader is unavailable. A timeout leaves the first reading in force. In **Settings → Second reader**, use **Download second reader** for a missing file or **Resume download** after an interruption. For an offline install, follow the [manual file instructions](LOCAL_READER.md#installed-mac-app). Keep her notes and files on her Mac.

## Recover and roll back

The first opening each day saves a consistent local snapshot. GI Log keeps 14 daily copies and keeps manual and safety copies separately. The ZIPs are ordinary archives and rely on disk encryption and local permissions. A same-disk backup cannot protect against a lost Mac. Follow hospital policy for any separate encrypted copy.

- **Wrong data** — Finish editing. In Settings choose **Back up now**, then **Restore from a backup** and check the date carefully. Restore verifies the file list, hashes and database before replacing the log. A safety copy of the previous log stays in Backups. Only import a move ZIP you made yourself. Hashes check integrity, not who created it.
- **Failed update** — The old release stays available. If migration or the new home page fails, the launcher restores the pre-update database and previous release. An interrupted switch is checked at the next start. Allow time for the window to reopen. Choose **Later** at the next offer.
- **A working update introduced a problem** — Finish edits and save a manual backup. In Settings choose **Return to the previous version → Restore previous app and log**. Entries since the update will be in the safety backup only. Verify the version and data before resuming. Disable automatic updates to avoid reinstalling the same release.
- **No window** — Quit and reopen once. Check free space and the restricted events log. Preserve the whole local support folder on the Mac. Do not delete the app data, import an unrelated backup or run a second copy of the server.

The updater checks GitHub once at startup with a short timeout. It sends no case content, user ID or settings. Downloads and checks necessarily expose ordinary connection metadata such as the IP address. Release updates may fetch the source archive, locked packages, runtime and a changed reader. All inference, reports and database work stay local.
