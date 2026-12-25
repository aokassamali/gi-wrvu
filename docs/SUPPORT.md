# Supporting GI Log on a Mac

Start with the [installation walkthrough](INSTALL.md). On a support call, ask for the version and commit under **More → Settings → Advanced → Checks, setup and demo** and what the four checks there say. Keep the log off screen. Use **Try demo** to reproduce a problem. The demo has its own database and no access to the real log's backup or export controls.

## Before the first real entry

1. Check hospital policy and **System Settings → Privacy & Security → FileVault**. Keep data, backups and temporary copies out of iCloud Drive, Dropbox and shared folders. Use the physician’s own Mac account. Keep enough free space for an additional release, a database copy, growing backups and the 2.55 GiB optional model.
2. Use the tagged installer in [INSTALL](INSTALL.md). It uses the official uv archive if needed, Python 3.12, a locked application environment and the appropriate [llama.cpp b13132 archive](https://github.com/ggml-org/llama.cpp/releases/tag/b13132). The server archive and model have distinct SHA-256 pins. The applet is compiled and signed locally with an ad hoc signature, then verified.
3. If macOS blocks a file, stop and record which component was blocked. The installer checks quarantine on the reader and does not override Gatekeeper. A paid signing identity is unnecessary for the local build. This does not guarantee that Finder or device management will allow it. For a downloadable app bundle, use [Developer ID and notarization](https://developer.apple.com/macos/distribution/). See [Apple’s security guidance](https://support.apple.com/en-us/102445). Never switch off system protection to finish an install.
4. Open **GI Log** from Applications or Spotlight. If the system Applications folder was read-only, look in the user's Applications folder. Verify that the browser address starts with `http://127.0.0.1:`. The port can change each time. Open it from the Dock again to find a lost tab.
5. Practice in the demo. Leave it and complete the setup pages. Use the [local reader instructions](LOCAL_READER.md) and **Test AI double-check**. Check the time, timeout and file match. Recheck on the January Mac. The matcher works while the AI double-check is disabled or unavailable.
6. Load the licensed Medicare files below, then review **More → Settings → My contract** and **Coding choices** together. Have her enter private figures herself. Saving contract settings before loading data can leave the example release selected. Check the release again after loading.
7. Choose **Back up now**. Before real use, restore that copy and verify the settings. Try a synthetic feedback message with the test inbox, then choose **Quit** beside **More** and confirm. Open GI Log again offline, then confirm the data and the daily backup are present.

## Medicare files

GI Log ships without Medicare tables. At step 5 of setup or under **More → Settings → Medicare files and AI reader**, read the licence from CMS. Choose **Accept** to enable automatic downloads or **Don't accept** to use manual import. The choice, date and text hash stay on this installation. A new licence needs a new decision. Moving a log to another Mac leaves this choice behind.

When several choices are due on Review, existing sharers see the usage question first. Users who share usage get a separate Yes or No choice about future technical reports. The licence reminder comes next. **Not now** hides that reminder for a week, including after a restart, unless the terms change. The licence remains in Settings. The practice tour comes last. Missing-file warnings remain visible throughout.

**Automatic checks.** On open, the installed app checks in the background at most once per local day. It checks the current quarter, starts looking for the next one 30 days before it begins and looks for revisions to loaded quarters still listed by CMS. A failed check or a missing quarter within seven days of its start brings up a manual import button. The next automatic attempt is on a later day. Demo and preview skip these checks.

**When CMS changes quarters early.** CMS may replace the current unit file before the quarter ends. GI Log keeps using checks you already loaded. If you have a case in that quarter and lack the checks, it explains that the files are no longer available from the site. You can still load a complete set you saved earlier. The next quarter loads as usual.

**Manual import.** Choose **Open CMS links and import from Downloads**. Review the licence on CMS, keep the original ZIP names and choose the downloaded files. If links are unavailable, start at the [CMS fee schedules](https://www.cms.gov/medicare/payment/fee-schedules/physician/pfs-relative-value-files) and [NCCI listings](https://www.cms.gov/medicare/coding-billing/national-correct-coding-initiative-ncci-edits). For one quarter choose the fee schedule, all four practitioner PTP parts of the same version and the practitioner services MUE table. Skip hospital and change-only files. Keep ZIPs intact in Safari.

The folder route also works offline. Choose **Open reference folder**. Place the original ZIPs there, or use a release name such as `RVU27B.zip` and put `ptp-1.zip` through `ptp-4.zip` and `mue.zip` under `ncci/2027Q2/` for that quarter. Use the corresponding names for other quarters. You can add older practitioner sets alongside a fee schedule. Choose **Load local Medicare files**. Remove duplicate copies of the same part before retrying.

**Validation.** GI Log checks archive paths, expansion, table names, columns, periods and row counts before replacing tables. Counts must fall between 75% and 125% of the preceding quarter, or the existing quarter for a revision with no prior quarter available. The first set has to pass all structural checks and contain data. You can keep working during the load. GI Log checks that earlier tables carried forward match row for row. It refreshes the safety backup and case checks if the log changes before the switch. A failed load keeps the previous tables. Automatic downloads are temporary. Files you selected remain yours.

**After loading.** The next page shows which quarter was updated. You can read it again under **Settings → Medicare files and AI reader**. Messages about missing files, choosing a release and reviewing changes stay visible while they apply.

Check **My contract → Fee schedule release** against the hospital's choice. Each case uses its service quarter for checks. A new release leaves the existing fee selection in place. Changing the release rechecks all drafts and set-aside cases. Changing just the credit mode rechecks affected drafts and set-aside cases. The Medicare section shows the impact of revisions on confirmed work. Keep all, apply selected changes or apply all. Changed pair or unit checks reopen selected cases for review.

**Past months.** A change to the selected release leaves saved visits and confirmed case amounts alone. Saving a change to a confirmed case uses the current settings. The same applies when revised Medicare checks send a case back to Review. To change saved prices without recoding, use **My contract → Recalculate past months**. Choose a release and credit months, including both months of a split case. Check the old and new totals and the difference before confirming. To undo, use **Backups → Restore from a backup** and choose the corresponding `before-` copy. Restoring replaces the whole log, including any later edits.

**Network use.** GI Log uses the network only for GitHub release checks and updates, the pinned model download, encrypted case sharing, encrypted saved feedback and opted-in technical reports to the private repository, and the Medicare licence, listings and downloads from cms.gov. Usage entries can leave the Mac only while case sharing is on and after consent to share future usage. The app sends CMS no cookies, identifiers, settings or case data.

## Changes on Review

Use **Change** beside an answer. **Edit** opens the case details, procedures and **Add a procedure** in one form. Saving a change takes a confirmed case out of the total until the next **Confirm**. A date correction updates the month and the applicable pair and unit checks. The fee schedule comes from the contract. **More → Set aside for later** sets a case aside. Answering a question, saving an edit or confirming brings it back.

At the top of Review, **Undo** names the last step. It works repeatedly for up to 50 steps until GI Log closes. It can reverse **Edit → Start over → Save**. It skips deleted cases and leaves private notes, duration and complexity alone. If a case has changed elsewhere, check its current values before editing it again. In **More → Settings → Advanced**, **Ask me again** brings a saved question back for future cases.

## Checking Summary

For a missing case, check the period, reset **All case types** above the chart and choose **All** beside Cases. The type list filters both the chart and table. Status affects just the table. Totals and pace keep the full period. Check the page arrows and **Rows**. Changing the sort, status, types or page size returns to page one.

For a missing week, open **Call weeks** above Cases. Check its first day and the credit source below the calendar. Future weeks wait until they start. A blank **wRVUs for each call week** uses 75% of the first available weekly average from the hospital, a complete prior contract year in the log or the benchmark. Without a value the known total stays visible. A fixed amount, even zero, also applies to earlier weeks. **My contract** changes the same setting.

For a difference, open **Hospital check** above Cases and check the listed months. Use **Add** for missing reports and **Edit** to correct one. A partial month can differ from a full report. **Worth checking first** gives possible causes when available. Open **More detail** inside Hospital check for both credit modes and the line comparison. The gray bars on Summary require monthly bars, all case types and a saved report.

## Reviewing hospital credit

Check **More → Settings → My contract → Credit mode**. In **Modifier-adjusted** mode, Review asks for the hospital’s final wRVUs per unit for a line with 52, 62, 80, 82 or AS. If the amount is unknown, set the case aside. Full mode keeps its usual credit.

Use **Save for future** to remember a code and modifier together. To change the rule, change the amount in Review and save it for future cases again. Remove a rule under **My contract → Saved hospital values**. Cases that already have an answer keep it. Combinations of these modifiers with each other or with 26, TC or 53 always need their own answer. An older automatic amount does not count as a hospital answer. If a confirmed line lacks that answer, choose **Edit** on the case to enter one. Recalculating a month uses the saved answer times units, with no further reduction.

## Deleting a case

Open any case in Review and choose **Delete**. Check the words on the card and choose **Delete case** or **Keep it**. If the case changed in another tab, open it again and check the latest version. To correct the date, site or words, use **Edit** and **Save**.

There is no Undo. The app removes the case, its lines, answers, note, readings, edit history and sharing receipt together. It clears the case from local feedback attachments and keeps the messages. If a Medicare load is using a working copy, the case stays intact. Try again in a minute. The first deletion after an upgrade can take longer while SQLite clears old free space. Let it finish. Earlier backups still contain the case, and a copy already sent to Asad cannot be recalled. Phrases saved separately remain under **Settings → Coding choices → My saved phrases**.

## Where to look

In Finder press **Command–Shift–G** and paste `~/Library/Application Support/GI Log/`. All paths below are relative to this private folder.

| Item | Purpose |
| --- | --- |
| `data/giwrvu.sqlite3` | Log, settings, personal phrases, reviewed answers and Medicare tables |
| `data/files/` and optional `data/settings.toml` | Attachments and any local settings overrides |
| `demo/demo.sqlite3` | Practice only |
| `demo/tour.json` and `demo/tour-dismissed` | Practice step and whether to hide the Review invitation |
| `backups/` | Daily, manual, pre-restore and pre-update snapshots |
| `exports/` | Local staging for move archives. Finder reveals the selected destination. |
| `models/` | Optional verified reader and unfinished downloads. Each managed version has a hash folder. |
| `refdata/` | Locally obtained reference archives |
| `logs/events.jsonl` | Restricted technical events. The previous log rotates at 128 KiB. |
| `logs/usage.sqlite3` | The last 90 days of activity, kept separately from backups |
| `sharing-enabled`, `sharing-usage` and `sharing-errors` | Case sharing and the separate choices about future activity and errors |
| `releases/`, `current`, `launch` | Separate installs, selected version and launch script |

## Investigate a problem

Use **Give feedback** for problems and suggestions. On the error screen, the optional message can include the app location where the error happened. Never request a backup or move file for support.

- Read the local inbox with `giwrvu feedback messages` or check automatic reports with `giwrvu feedback usage`. Match the version and location to the release and try to reproduce the issue with synthetic entries.
- Ask her to check the local model hash and test speed if a reader is unavailable. A timeout leaves the first reading in force. In **More → Settings → Medicare files and AI reader → AI double-check**, use **Download AI double-check · 2.55 GiB** for a missing file or **Continue download · 2.55 GiB** after an interruption. For an offline install, follow the [manual file instructions](LOCAL_READER.md#installed-mac-app). Keep her notes and files on her Mac.

## Recover and roll back

The first opening each day saves a consistent local snapshot. GI Log keeps 14 daily copies and keeps manual and safety copies separately. The ZIPs are ordinary archives and rely on disk encryption and local permissions. A same-disk backup cannot protect against a lost Mac. Follow hospital policy for any separate encrypted copy.

- **Wrong data** — Finish editing. Under **More → Settings → Backups** choose **Back up now**, then **Restore from a backup** and check the date carefully. Restore verifies the file list, hashes and database before replacing the log. A safety copy of the previous log stays in Backups. Only import a move ZIP you made yourself. Hashes check integrity, not who created it.
- **Failed update** — The old release stays available. If migration or the new home page fails, the launcher restores the pre-update database and previous release. An interrupted switch is checked at the next start. Allow time for the window to reopen. Choose **Later** at the next offer.
- **A working update introduced a problem** — Finish edits and save a manual backup. Under **More → Settings → Advanced → Updates** choose **Return to the previous version → Restore previous app and log**. Entries since the update will be in the safety backup only. Verify the version and data before resuming. Disable automatic updates to avoid reinstalling the same release.
- **No window** — Quit and reopen once. Check free space and the restricted events log. Preserve the whole local support folder on the Mac. Do not delete the app data, import an unrelated backup or run a second copy of the server.

Opening GI Log checks GitHub for updates with a short timeout, even if the app is already running. After 24 hours without a check, opening a page starts one in the background. A new offer appears on the next page load. Automatic installation applies only at startup. Save work in other tabs before choosing **Update now**. **Later** hides the offer until the next day or until you quit and start GI Log again. To check sooner, choose **Check for updates** beside the version at the top of **More → Settings**.

The updater sends no case content, user ID or settings. Downloads and checks necessarily expose ordinary connection metadata such as the IP address. Release updates may fetch the source archive, locked packages, runtime and a changed reader. Inference and database work stay local. The three encrypted delivery options are described below.

## Encrypted feedback

Case sharing starts off. She can save a message with optional technical details even with case sharing off. Before using any option, check what the hospital permits and keep patient information out. The identifier check can miss names or other details. Keep the app’s folder, the receiving checkout and backups off cloud drives.

### Give feedback

Choose **Give feedback** on any installed screen. Describe a problem or suggestion in up to 2,000 characters. Each line break counts once. GI Log includes the screen name, version, time of the message and a random message ID. It leaves out the address and any filters. On the error page, **Include technical details** starts checked. Untick it to leave out the error type and location. Only the error associated with that form can be included.

Remove any record numbers, long numbers or full dates the app highlights. If ordinary words were mistaken for a name, check the box for each occurrence. Editing the message clears those confirmations. GI Log keeps the text in the form while you correct it and saves nothing until the checks pass.

Open a case in Review and choose **Give feedback** at the top. If the case has a reference, the form offers **Attach this case**. Leave it unchecked to send just the message. Checking it adds that case’s original text, first reading, second reading if available and random reference. Service date, site, private note, duration, codes and financial values stay out. Any identifier warning on the case blocks the attachment, even if you cleared it during intake. You can still send your message alone.

Choose **Save feedback**. This saves the checked message on the Mac and authorizes automatic encrypted delivery of this message and the attachments you chose. Unsaved text stays in the form. GI Log tries right away, when it opens, every four hours, after a token change and when you save another message. **More → Settings → Sharing → My feedback** lists saved messages and lets you delete one that is still waiting. After three days, a persistent failure appears only in **Sharing** and is recorded as a technical error. Demo and preview never save or send feedback.

### Set up once, in order

1. **Protect the receiving key.** The v0.11.2 pair was generated on Asad’s machine with `uv run giwrvu feedback keygen`. Back up **`private/feedback/recipient.key`** from the original checkout on encrypted offline storage under Asad’s control. This is the only file needed to decrypt existing deliveries. Losing it and all backups makes those deliveries unreadable. Do not regenerate, share or put it on the physician’s Mac. The directory should be mode `0700`, the key `0600`. The command refuses to replace an existing key or pin. [Only the public recipient ships](../src/giwrvu/desktop/recipient.pub).
2. **Create the private inbox.** Signed in as `aokassamali`, [create a repository](https://github.com/new) called `gi-wrvu-feedback`. Choose **Private**, initialize with a README so a default branch exists, and leave collaborators, automation and branch restrictions off. Keep the inbox separate from the public app. No keys go into it.
3. **Make a [fine-grained token](https://github.com/settings/personal-access-tokens/new).** Set the resource owner to `aokassamali`, choose **Only select repositories** and select only **gi-wrvu-feedback**. Grant only **Contents → Read and write** and the automatic **Metadata → Read**. Choose an expiry and calendar a renewal. [GitHub includes read in write access](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens). This is the smallest scope for [creating an ordinary file](https://docs.github.com/en/rest/repos/contents#create-or-update-file-contents). The token can read or change encrypted files there. It cannot decrypt them.
4. **On her Mac**, open **More → Settings → Sharing → Set or replace sharing token**. Enter the token once in the hidden macOS dialog. Keep it out of chat, terminal commands, files and reports. GI Log uses the [macOS Keychain backend](https://github.com/jaraco/keyring/blob/v25.7.0/keyring/backends/macOS/__init__.py) with service `GI Log encrypted feedback`. Revoke a lost token on GitHub. Use the same button to replace it. For permanent removal, delete that item in Keychain Access as well.
5. **Check delivery without sharing cases.** Leave sharing off. With permission, save one made-up message in **Give feedback**. Check that GitHub contains only an opaque file under `incoming/` for that delivery. On Asad’s machine, run the pull command below and check the message. A second pull should find nothing new. Keep the message private.
6. **Let her choose.** She can use **Show what will be sent** first and leave the box unchecked. Opting in covers eligible existing and future confirmed cases and future usage. Check the case counts and time in Sharing. **Pause** stops future sends. It cannot erase copies already delivered. Restoring a backup or moving to another Mac switches sharing off. Enter a token on a new Mac only if needed.

### Usage and consent

Someone already sharing cases on v0.11.3 gets a separate choice once. Until she says yes, only cases continue to go. Saying no keeps that arrangement. Either answer returns her to the screen she was using. A new opt-in after a pause starts fresh. GI Log never sends activity from before the current agreement.

Current and new usage sharers get one further Yes or No question about automatic error reports. A No leaves existing sharing unchanged. A Yes covers only errors from that point while sharing remains on. On open and every four hours, a single background sender checks for waiting work. Between those passes it checks for eligible errors every minute, with at most one error upload attempt in ten minutes. A failed start or unexpected server exit waits for the next opening.

The installed app keeps up to 90 days of activity locally even when offline or sharing is off. It clears older entries once a day when in use. Demo and preview record nothing. Each entry has a UTC time and app version. Only these details can be added.

- Opening a full screen records its name, including **Recalculate past months**. Background refreshes and searches stay out.
- Review records cases added, edited, set aside, confirmed or undone, question types shown, answered or changed, and spot checks answered or skipped. Reopening a case counts as one edit once saved. Timing starts when a card first opens, either automatically or when she opens it. Reloading or opening the same card again keeps the original start. Times above 30 minutes are marked and counted as 1,800 seconds. An unopened card confirmed from the list or in a group has no time.
- The AI check records elapsed seconds, whether it finished, timed out or was unavailable, and whether completed readings agreed.
- Sharing, updates, backups and automatic or manual Medicare loads can report success or a failure category. A daily check that finds nothing new records nothing. Exception messages stay out.
- An app error records a fixed screen or task name and a repeat count. It adds a built-in Python or SQLite error class (otherwise Error) and up to eight GI Log modules and line numbers. For a browser error it adds the script and line instead. The app counts repeats at each location and limits distinct errors to 50 per UTC day. No case reference, typed text, paths or values enter a report.

Case activity uses the same random reference as the confirmed case. Deleting the case removes the reference from unsent entries. Usage excludes case text, codes, procedure types, actions, procedure counts, phrases, answers, service dates, sites, settings and search words.

**Show what will be sent** lists waiting usage in plain words. **Case confirmed without opening** means no review time was recorded. GI Log includes waiting usage in the encrypted case delivery or sends it alone if no cases are ready. Only a successful upload marks entries sent. Sending usage alone leaves the case reminder and case totals unchanged.

### Receive on Asad’s machine

Run this in the source checkout with GitHub CLI signed in as the repository owner. Use a private terminal because the summary prints new saved phrases.

```sh
uv run --locked giwrvu feedback pull
```

The command reads the private branch through GitHub CLI, fetches unseen encrypted files and decrypts locally. It keeps a deduplicated SQLite inbox in `private/feedback/feedback.sqlite3` and unopened technical ZIPs in `private/feedback/problem-*.zip`. The database stores each distinct case version once. Counts are for new versions, so a correction received later counts as a new version. “First” and “second” compare the displayed Done sets with the final written actions. Check the holdout flag on cases and saved phrases before using anything for development.

The receiver still accepts earlier case lists. It checks each usage entry, ignores duplicates and prints counts for new usage entries and new error occurrences during `pull`. To see the local summary, run the following command.

```sh
uv run --offline --locked giwrvu feedback usage
```

The summary groups new cases by UTC week. Only the first confirmation of each case counts, even after Undo or reopening. It counts cases confirmed without opening separately. The median needs at least five distinct cases with a timed first confirmation and a reference. With fewer, it says “not enough data yet”. It also shows the most frequent question types, disagreement rate among completed AI checks, timeout count, failures by operation and category, and UTC days since the last recorded screen opening. It lists errors by screen, location, version and count, newest first. It omits case references.

For messages, `pull` prints only the new count. Duplicate message IDs are ignored. In a private terminal, read the local messages with the first command. Use the second only when you need to see the attached cases.

```sh
uv run --locked giwrvu feedback messages
uv run --locked giwrvu feedback messages --case
```

Each entry shows its date, screen, app version, message, the related error if included and whether it has a case attachment. The receiver checks the message format and identifiers again, allowing possible names only in the message she cleared. Attachments stay with their messages and never enter the confirmed case table.

Each delivery uses a fresh [libsodium sealed box](https://doc.libsodium.org/public-key_cryptography/sealed_boxes) via PyNaCl. The private key never goes on the sending Mac. The repository sees encrypted contents, a random filename, upload time, account and file size. Access to the repository matters because anyone with the public key can construct a sealed message. Keep its writers restricted. The receiver never executes incoming files or extracts ZIP contents.

If Review says **No cases shared in 14 days**, choose **Check Sharing**. This appears only with sharing on and eligible confirmed cases waiting. The 14 days start at the most recent opt-in or successful case receipt, whichever came later. A retry or a separate feedback message does not restart the count. The demo and preview never show the reminder.

If **Sharing is paused** appears, confirm the network, repository name, visibility, token scope and expiry. GI Log checks for a private repo before every upload and refuses redirects. **Try again** retries now. Opening the app again also retries unacknowledged confirmed versions. A sender that lost the response may upload a duplicate, which the receiver discards. GI Log also tries again every four hours while open.

### Daily check on the maintainer's Windows PC

Use the existing WSL2 checkout with the receiving key in `private/feedback/`. Keep the key there. The check runs locally and uses the same authenticated GitHub CLI as `feedback pull`. There is no cloud job. You can run it by hand at any time. A simultaneous pull or check waits its turn.

1. In that checkout in WSL, verify the GitHub login and [Windows interoperability](https://learn.microsoft.com/en-us/windows/wsl/filesystems#run-windows-tools-from-linux). Check that Windows notifications are on for Windows PowerShell. Use the existing environment or run `uv sync --locked` to prepare it. Run the following commands. The check needs network access to the private inbox.

   ```sh
   gh auth status
   command -v powershell.exe
   .venv/bin/giwrvu feedback check
   ```

2. Still at the checkout root in WSL, generate the **Add arguments** field for this Windows account. Copy the single line it prints. This supplies the actual [distribution, Linux user and directory](https://learn.microsoft.com/en-us/windows/wsl/basic-commands) and invokes the installed command directly. It needs no interactive shell setup. If you move the checkout, regenerate the line.

   ```sh
   python3 - <<'PY'
   import os, pwd
   from pathlib import Path
   def quote(value):
       return "'" + str(value).replace("'", "''") + "'"
   distro = quote(os.environ["WSL_DISTRO_NAME"])
   user = quote(pwd.getpwuid(os.getuid()).pw_name)
   root = Path.cwd()
   exe = quote(root / ".venv/bin/giwrvu")
   print(f'-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -Command "& wsl.exe --distribution {distro} --user {user} --cd {quote(root)} --exec {exe} feedback check; exit $LASTEXITCODE"')
   PY
   ```

3. In Windows **Task Scheduler → Create Task**, enter these values.

   | Tab | Values |
   | --- | --- |
   | General | Name **GI Log feedback check**. Use the Windows account that owns this WSL installation. Select **Run only when user is logged on** so the notification goes to the desktop. Leave **Run with highest privileges** off. |
   | Triggers → New | **On a schedule**, **Daily**, start today at **09:00** local time, recur every **1** day, **Enabled**. |
   | Actions → New | **Start a program**. Program/script `C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe`. **Add arguments** is the line from step 2. **Start in** is `C:\Windows\System32`. |
   | Conditions | Clear **Start the task only if the computer is on AC power** and **Start the task only if the computer is idle**. |
   | Settings | Check **Allow task to be run on demand** and **Run task as soon as possible after a scheduled start is missed**. For an already running task choose **Do not start a new instance**. |

4. Save, right-click the task and select **Run**. Refresh and check **Last Run Result** for `0x0`. [PowerShell](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_powershell_exe?view=powershell-5.1) runs hidden and exits with the check's result. No console stays open. If the PC was off, the [missed run](https://learn.microsoft.com/en-us/windows/win32/taskschd/tasksettings-startwhenavailable) can run once the PC is back on and the user has signed in. Allow a short delay.
5. With a new practice feedback message waiting, run twice. Expect one GI Log notification with counts. A quiet check needs no notification. If the task fails, run step 1 by hand. Check WSL's access to GitHub CLI and Windows PowerShell and the Windows notification settings. A failed notification returns an error and the check retries pending alerts on the next run.

**What triggers a notification.** The terminal, the Windows notification and the local `private/feedback/check.jsonl` run log report counts only. Use the separate private reading commands above for details. A manual pull also records arrivals and pull outcomes for the next check.

- New messages, newly reported error occurrences or older problem ZIPs. A repeated delivery adds no alert.
- The same unread phrase or wrong reading corrected in three distinct eligible gold cases. The check compares recorded readings with written actions. It uses saved phrases or, for an empty reading without a saved phrase, the whole normalized entry. Holdouts and cases influenced by a holdout phrase stay out of this comparison.
- Fourteen local days since the last delivery, once per quiet period. The clock starts with the first delivery. An older inbox without receipt dates starts counting on the first upgraded pull.
- Failed pulls on two consecutive local dates. A successful pull clears the streak.
- At least 200 new eligible gold cases and 50 new held-out gold cases. Each case counts once from its first gold receipt. This is a reminder to review the [retraining plan](notes/retrain-plan.md). Nothing trains automatically.

To customize these thresholds, use the `[feedback_check]` section of [the example settings](../sample/settings.example.toml) in the receiver's `private/data/settings.toml`. If creating the file, start with the whole example. Leave `last_retrain` empty until the first retrain. Then set it to the last full local receipt date included, in quotes as `"YYYY-MM-DD"`. Only later first receipts count toward the next reminder. Older undated gold cases count only when the cutoff is empty.

## Help and the practice tour

Use **Help** beside **Give feedback**. Describe what happened or ask how to do something. Under **Closest pages**, open any of the three titles to read the steps. The closest match comes first. Even an unfamiliar question gets three suggestions. A matching Guide entry appears below them. You can also browse tasks by group, then read the Guide, keyboard shortcuts and case messages. Your coding team has the final say.

Search runs on this Mac. Questions stay out of page addresses, logs and storage. Under **Not what you need?**, choose **Use this question in feedback** to open a draft. Check the wording and remove patient information before choosing **Save feedback**. The normal identifier check still runs. The demo cannot send.

Choose **Start tour** in Help, at the end of Setup or on Review. **No thanks** hides the Review invitation permanently. Starting a fresh tour replaces any previous practice entries. Look for **Demo** and **Practice values** before adding anything. Always use made-up examples.

1. Choose **Save drafts and review** on the filled-in case. Read the three types of card and choose **I’ve read the cards**.
2. Follow the two prompts on the highlighted case. Compare the credit and the lines after each answer.
3. On the case you added, choose **Edit**. Change the count to 2 and choose **Save**. Choose **Edit → Start over → Save** to restore the original count.
4. Choose **Confirm**, then **Undo** at the top of Review. If GI Log closed after confirmation, choose **Edit** on the practice case and save a change to try again.
5. Choose the button above the ready group, such as **Confirm all 2** for two cases. Check **Summary → Confirmed cases**. Look for **All case types** above the bars and **Hospital check** and **Call weeks** below.
6. Open **Help**, then **Give feedback** and choose **Leave demo**. Check that you return to the screen where you started.

**End tour** lets you leave early. Choose **Continue tour** in Help. **Start over** replaces only the practice log. Neither the demo nor the preview collects usage.

Edit task text in `src/giwrvu/web/howto.csv`. Separate steps with `|` and put button names in square brackets. Restart to load edits. The Help checks open all 43 task links on a temporary installation. Use the installed app for Medicare imports and past-month recalculation.

Ask uses up to two word and phrase matches, then fills the remaining places by comparing the question with task titles, search words and made-up questions in `src/giwrvu/web/howto_samples.csv`. The columns are `question` and `pages`. Separate alternative task IDs with `|`. Run `uv run --offline --locked pytest -q -s tests/test_help.py` to see how often each search finds the expected page when the test leaves out the question being asked.

## Preview the Mac screens on Linux

From the repository root, run `uv run --offline --locked giwrvu preview-mac` and open [the temporary preview](http://127.0.0.1:8011/). Choose **Later** on the simulated update to reach setup. Step seven is the consent screen. Use **Help → Start tour** to try all eight steps, or open **More → Settings** to see the six choices and open **Advanced → Checks, setup and demo**. Use only synthetic entries. The preview uses its own disposable database. Network delivery, Keychain access, model installation and imports are disabled. Backup files stay in the temporary folder, and a file you explicitly download remains wherever your browser saves it. Ctrl+C removes the temporary log and tour progress. The ordinary `giwrvu serve` command keeps the source interface.
