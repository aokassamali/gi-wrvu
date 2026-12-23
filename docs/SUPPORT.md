# Supporting GI Log on a Mac

Start with the [installation walkthrough](INSTALL.md). On a support call, ask for the version and commit under **More → Settings → Help** and what the four checks there say. Keep the log off screen. Use **Try demo** to reproduce a problem. The demo has its own database and no access to the real log's backup or export controls.

## Before the first real entry

1. Check hospital policy and **System Settings → Privacy & Security → FileVault**. Keep data, backups and temporary copies out of iCloud Drive, Dropbox and shared folders. Use the physician’s own Mac account. Keep enough free space for an additional release, a database copy, growing backups and the 2.55 GiB optional model.
2. Use the tagged installer in [INSTALL](INSTALL.md). It uses the official uv archive if needed, Python 3.12, a locked application environment and the appropriate [llama.cpp b13132 archive](https://github.com/ggml-org/llama.cpp/releases/tag/b13132). The server archive and model have distinct SHA-256 pins. The applet is compiled and signed locally with an ad hoc signature, then verified.
3. If macOS blocks a file, stop and record which component was blocked. The installer checks quarantine on the reader and does not override Gatekeeper. A paid signing identity is unnecessary for the local build. This does not guarantee that Finder or device management will allow it. For a downloadable app bundle, use [Developer ID and notarization](https://developer.apple.com/macos/distribution/). See [Apple’s security guidance](https://support.apple.com/en-us/102445). Never switch off system protection to finish an install.
4. Open **GI Log** from Applications or Spotlight. If the system Applications folder was read-only, look in the user's Applications folder. Verify that the browser address starts with `http://127.0.0.1:`. The port can change each time. Open it from the Dock again to find a lost tab.
5. Practice in the demo. Leave it and complete the setup pages. Use the [local reader instructions](LOCAL_READER.md) and **Test AI double-check**. Check the time, timeout and file match. Recheck on the January Mac. The matcher works while the AI double-check is disabled or unavailable.
6. Load the licensed Medicare files below, then review **More → Settings → My setup → Contract** and **Coding defaults** together. Have her enter private figures herself. Saving contract settings before loading data can leave the example release selected. Check the release again after loading.
7. Choose **Back up now**. Before real use, restore that copy and verify the settings. Create a practice problem report, check the two JSON files and quit from the Dock. Reopen offline, then confirm the data and the daily backup are present.

## Medicare files

GI Log ships without Medicare tables. In setup or **More → Settings → This Mac → Medicare files**, read the licence from CMS. Choose **Accept** to enable automatic downloads or **Don't accept** to use manual import. The choice, date and text hash stay on this installation. A new licence needs a new decision. Moving a log to another Mac leaves this choice behind.

**Automatic checks.** On open, the installed app checks in the background at most once per local day. It checks the current quarter, starts looking for the next one 30 days before it begins and looks for revisions to loaded quarters still listed by CMS. A failure or a missing quarter within seven days of its start brings up a manual import button. The next automatic attempt is on a later day. Demo and preview skip these checks.

**Manual import.** Choose **Open CMS links and import from Downloads**. Review the licence on CMS, keep the original ZIP names and choose the downloaded files. If links are unavailable, start at the [CMS fee schedules](https://www.cms.gov/medicare/payment/fee-schedules/physician/pfs-relative-value-files) and [NCCI listings](https://www.cms.gov/medicare/coding-billing/national-correct-coding-initiative-ncci-edits). For one quarter choose the fee schedule, all four practitioner PTP parts of the same version and the practitioner services MUE table. Skip hospital and change-only files. Keep ZIPs intact in Safari.

The folder route also works offline. Choose **Open reference folder**. Place the original ZIPs there, or use a release name such as `RVU27B.zip` and put `ptp-1.zip` through `ptp-4.zip` and `mue.zip` under `ncci/2027Q2/` for that quarter. Use the corresponding names for other quarters. You can add older practitioner sets alongside a fee schedule. Choose **Load local Medicare files**. Remove duplicate copies of the same part before retrying.

**Validation.** GI Log checks archive paths, expansion, table names, columns, periods and row counts before replacing tables. Counts must fall between 75% and 125% of the preceding quarter, or the existing quarter for a revision with no prior quarter available. The first set has to pass all structural checks and contain data. A safety backup precedes the transaction. A failed load keeps the previous tables. Automatic downloads are temporary. Files you selected remain yours.

**After loading.** Check **My setup → Contract → Fee schedule release** against the hospital's choice. Each case uses its service quarter for checks. A new release leaves the existing fee selection in place. Drafts and set-aside cases are rechecked. The Medicare section shows the impact of revisions on confirmed work. Keep all, apply selected changes or apply all. Changed pair or unit checks reopen selected cases for review.

**Past months.** A change to the selected release leaves saved visits and confirmed case amounts alone. Reopening a case uses the current selection. To change saved prices without recoding, use **My setup → Recalculate past months**. Choose a release and credit months, including both months of a split case. Check the old and new totals and the difference before confirming. To undo, use **This Mac → Restore from a backup** and choose the corresponding `before-` copy. Restoring replaces the whole log, including any later edits.

**Network use.** GI Log uses the network only for GitHub release checks and updates, the pinned model download, encrypted case sharing, encrypted feedback and problem reports to the private repository, and the Medicare licence, listings and downloads from cms.gov. The encrypted usage log requires opt-in sharing. The app sends CMS no cookies, identifiers, settings or case data.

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

Only ask for the file named **GI-Log-problem-…zip**. She can send that technical archive once with **More → Settings → Help → Report a problem → Send to Asad** or save it and transfer it herself. A failed one-time send requires another click. It never enables case sharing. A backup or move ZIP can contain private data and should never be shared for support. The comment accepts simple support words and can be blank.

- Open `report.json` first. Check app version and commit, macOS and chip, database, reference data, FileVault and backup. Flag levels are totals. Reader states, speed and timeout help distinguish a missing reader from a slow one.
- Open `events.json` for the last 100 allowed events from the current log in UTC. Read from the last successful operation to the first error. A trace identifies Python modules and line numbers in that commit. It omits source, exception messages, arguments and local paths. Reproduce with the matching tag and synthetic entries.
- Ask her to check the local model hash and test speed if a reader is unavailable. A timeout leaves the first reading in force. In **More → Settings → This Mac → AI double-check**, use **Download AI double-check** for a missing file or **Resume download** after an interruption. For an offline install, follow the [manual file instructions](LOCAL_READER.md#installed-mac-app). Keep her notes and files on her Mac.

## Recover and roll back

The first opening each day saves a consistent local snapshot. GI Log keeps 14 daily copies and keeps manual and safety copies separately. The ZIPs are ordinary archives and rely on disk encryption and local permissions. A same-disk backup cannot protect against a lost Mac. Follow hospital policy for any separate encrypted copy.

- **Wrong data** — Finish editing. Under **More → Settings → This Mac** choose **Back up now**, then **Restore from a backup** and check the date carefully. Restore verifies the file list, hashes and database before replacing the log. A safety copy of the previous log stays in Backups. Only import a move ZIP you made yourself. Hashes check integrity, not who created it.
- **Failed update** — The old release stays available. If migration or the new home page fails, the launcher restores the pre-update database and previous release. An interrupted switch is checked at the next start. Allow time for the window to reopen. Choose **Later** at the next offer.
- **A working update introduced a problem** — Finish edits and save a manual backup. Under **More → Settings → This Mac** choose **Return to the previous version → Restore previous app and log**. Entries since the update will be in the safety backup only. Verify the version and data before resuming. Disable automatic updates to avoid reinstalling the same release.
- **No window** — Quit and reopen once. Check free space and the restricted events log. Preserve the whole local support folder on the Mac. Do not delete the app data, import an unrelated backup or run a second copy of the server.

The updater checks GitHub once at startup with a short timeout. It sends no case content, user ID or settings. Downloads and checks necessarily expose ordinary connection metadata such as the IP address. Release updates may fetch the source archive, locked packages, runtime and a changed reader. Inference and database work stay local. The only feedback uploads are the two encrypted paths below.

## Encrypted feedback

Case sharing starts off. **Send to Asad** only sends the problem ZIP she requests. Before using either path, check what the hospital permits and keep patient information out. The identifier check can miss names or other details. Keep the app’s folder, the receiving checkout and backups off cloud drives.

### Set up once, in order

1. **Protect the receiving key.** The v0.11.2 pair was generated on Asad’s machine with `uv run giwrvu feedback keygen`. Back up **`private/feedback/recipient.key`** from the original checkout on encrypted offline storage under Asad’s control. This is the only file needed to decrypt existing deliveries. Losing it and all backups makes those deliveries unreadable. Do not regenerate, share or put it on the physician’s Mac. The directory should be mode `0700`, the key `0600`. The command refuses to replace an existing key or pin. [Only the public recipient ships](../src/giwrvu/desktop/recipient.pub).
2. **Create the private inbox.** Signed in as `aokassamali`, [create a repository](https://github.com/new) called `gi-wrvu-feedback`. Choose **Private**, initialize with a README so a default branch exists, and leave collaborators, automation and branch restrictions off. Keep the inbox separate from the public app. No keys go into it.
3. **Make a [fine-grained token](https://github.com/settings/personal-access-tokens/new).** Set the resource owner to `aokassamali`, choose **Only select repositories** and select only **gi-wrvu-feedback**. Grant only **Contents → Read and write** and the automatic **Metadata → Read**. Choose an expiry and calendar a renewal. [GitHub includes read in write access](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens). This is the smallest scope for [creating an ordinary file](https://docs.github.com/en/rest/repos/contents#create-or-update-file-contents). The token can read or change encrypted files there. It cannot decrypt them.
4. **On her Mac**, open **More → Settings → This Mac → Sharing → Set or replace sharing token**. Enter the token once in the hidden macOS dialog. Keep it out of chat, terminal commands, files and reports. GI Log uses the [macOS Keychain backend](https://github.com/jaraco/keyring/blob/v25.7.0/keyring/backends/macOS/__init__.py) with service `GI Log encrypted feedback`. Revoke a lost token on GitHub. Use the same button to replace it. For permanent removal, delete that item in Keychain Access as well.
5. **Check delivery without sharing cases.** Leave sharing off. In **More → Settings → Help** send one blank practice problem report. Check that GitHub contains only an opaque file under `incoming/` for that delivery. On Asad’s machine, run the command below and check the ZIP. A second pull should find nothing new. Keep the report private.
6. **Let her choose.** She can use **Show what will be sent** first and leave the box unchecked. If she opts in, the first send includes eligible existing cases. Check the time and counts in Sharing. **Pause** stops future sends. It cannot erase copies already delivered. Restoring a backup or moving to another Mac switches sharing off. Enter a token on a new Mac only if needed.

### Receive on Asad’s machine

Run this in the source checkout with GitHub CLI signed in as the repository owner. Use a private terminal because the summary prints new saved phrases.

```sh
uv run --locked giwrvu feedback pull
```

The command reads the private branch through GitHub CLI, fetches unseen encrypted files and decrypts locally. It keeps a deduplicated SQLite inbox in `private/feedback/feedback.sqlite3` and unopened technical ZIPs in `private/feedback/problem-*.zip`. The database stores each distinct case version once. Counts are for new versions, so a correction received later counts as a new version. “First” and “second” compare the displayed Done sets with the final written actions. Check the holdout flag on cases and saved phrases before using anything for development.

Each delivery uses a fresh [libsodium sealed box](https://doc.libsodium.org/public-key_cryptography/sealed_boxes) via PyNaCl. The private key never goes on the sending Mac. The repository sees encrypted contents, a random filename, upload time, account and file size. Access to the repository matters because anyone with the public key can construct a sealed message. Keep its writers restricted. The receiver never executes incoming files or extracts ZIP contents.

If **Sharing is paused** appears, confirm the network, repository name, visibility, token scope and expiry. GI Log checks for a private repo before every upload and refuses redirects. **Try again** retries now. Opening the app again also retries unacknowledged confirmed versions. A sender that lost the response may upload a duplicate, which the receiver discards. A report is only sent on demand. Use **Save problem ZIP** if a report cannot be delivered.

## Preview the Mac screens on Linux

From the repository root, run `uv run --locked giwrvu preview-mac` and open [the temporary preview](http://127.0.0.1:8011/). Choose **Later** on the simulated update to reach setup. Step seven is the consent screen. Under **More → Settings**, open **This Mac** or **Help**. Use only synthetic entries. The preview uses its own disposable database. Network delivery, Keychain access, model installation and imports are disabled. Backup files stay in the temporary folder, and a file you explicitly download remains wherever your browser saves it. Ctrl+C removes the temporary log. The ordinary `giwrvu serve` command keeps the source interface.
