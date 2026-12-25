# GI Log on your Mac

GI Log opens in your browser. Your log is stored on this Mac. Sharing confirmed cases and future usage is optional and starts off. Use it only if your hospital allows it. Leave out patient information.

## Install once

1. Connect to the internet and plug in your Mac. Press **Command–Space**, type **Terminal** and press **Return**.
2. Copy this whole line, paste it into Terminal and press **Return** once.

   ```sh
   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/aokassamali/gi-wrvu/v0.14.0/scripts/install.sh)"
   ```

3. The optional AI double-check downloads during installation. The file is 2.55 GiB and may take several minutes. Wait for **GI Log is ready**. Close Terminal. Open **Applications** in Finder and double-click **GI Log**. If it’s missing, press **Command–Space** and search for **GI Log**. If the Mac blocks it or asks you to change security settings, stop and ask for help.
4. To stop GI Log, save your work in every tab, choose **Quit** beside **More** and confirm. Choose **Cancel** to return to unsaved text. Closing the browser tab alone leaves GI Log running. You can also click GI Log in the Dock and press **Command–Q**.

## First start after updating from v0.11.3

After the update, choose **OK** when GI Log confirms the installed version and backup. Open **Review** and keep working. GI Log shows the following choices one at a time above your cases.

1. If you already share cases, **Share future usage with Asad?** appears first. **Yes, share future usage** includes activity from now on. **No, keep sharing cases only** keeps activity on your Mac. Either choice keeps case sharing on and returns you to the same screen.
2. If you share usage, **Share future technical errors with Asad?** appears once. **Yes** shares only future errors. **No** keeps them local. Your case and usage choices stay the same.
3. **Review the Medicare licence** opens the terms in Settings. **Not now** hides this reminder for a week. You can still decide in Settings. Warnings about missing files stay visible.
4. **Start tour** opens the separate practice log. **No thanks** hides the invitation on Review. You can always start the tour from **Help**.

On Review, choose **Change** beside an answer or **Edit** to correct a case. A confirmed case stays in your total until you **Save** a change. Then choose **Confirm** to count it again. Use **Undo** at the top of Review to go back one step at a time.

An update to Medicare files leaves the release on your confirmed work in place. Check **More → Settings → My contract** before changing it. To preview a different release for saved work, choose **Recalculate past months** below **Save contract**.

## First time

![Try demo and Continue on the welcome screen in an earlier preview](screenshots/m11b-welcome.png)

Choose **Try demo** to open Review with ten made-up cases. **Practice values** means each unit is worth a pretend 1.00 wRVU in this separate log. **Back to my log** returns you to the page you left. You can quit during setup and continue next time. **More → Settings → Advanced → Checks, setup and demo → Open setup** restarts setup.

![What to paste in an earlier preview](screenshots/m11b-paste.png)

- Put each case on its own line. Never paste a chart, patient details, names, record numbers, contact information or full dates. Choose the date separately. Read what you pasted even if no warning appears.
- **AI double-check** is optional. A small AI model on this Mac reads each note again. When it disagrees with the first reading, you are asked which is right. When you see **SHA-256 matches the release**, choose **Continue**. If the connection broke, choose **Continue download · 2.55 GiB**. If you installed an earlier version, choose **Update now** when opening GI Log, then **More → Settings → Medicare files and AI reader → AI double-check → Download AI double-check · 2.55 GiB** if the file is missing. You can keep working with the first reader alone.
- Choose **Test AI double-check**. It reads five made-up entries and sets a time limit for this Mac. Wait for **seconds per note**. If the test fails, finish setup with the first reader and ask your helper later.
- At step 5, **Your settings**, read **Medicare files and the CPT licence**. Choose **Accept** for automatic downloads or **Don't accept** to load files yourself. If the terms are unavailable, you can return to them in Settings.
- Give the site a short nickname. A new log saves the full date by default. Choose **day**, **month** or **year**. Choose **Save and reopen** to continue to the review instructions. Step 7 lets you choose whether to share and try the tour.

You can change this later under **More → Settings → Coding choices → Save date choice**. An update, restore or move keeps the log’s date choice, even if you skipped setup. Changes apply to new entries. Dates stay on this Mac and in its backups and are never in shared cases.

### Medicare files

After you accept, GI Log downloads the files in the background. It checks for updates when you open it, at most once per day. A new licence needs your decision again. The next page after a load shows which quarter was updated. You can see it again under **More → Settings → Medicare files and AI reader**.

If you decline or a download fails, open **Medicare files** there. Choose **Open CMS links and import from Downloads**. Read the terms on CMS and save the six ZIPs for the quarter in Downloads with their original names. Select them together under **Choose ZIPs in Downloads** and choose **Import selected files**. See [Medicare files](SUPPORT.md#medicare-files) for the file list and offline instructions.

Before relying on values, check **More → Settings → Advanced → Checks, setup and demo**. The database should say **OK**, reference data **Loaded** and FileVault **On**. In **My contract**, check **Fee schedule release** and enter your figures if you want pay estimates. Check the defaults in **Coding choices**. Keep backups and exports away from cloud folders.

### Try the five-minute tour

Choose **Start tour** at the end of setup or in **Help** beside **Give feedback**. Follow the eight steps to add a made-up case, review cards, try Undo and see your total in **Summary**. Choose **Leave demo** at the end or **End tour** to leave early. You’ll return to where you started. If you left early, choose **Continue tour** in Help. **Start over** replaces only the practice entries. The demo records no usage and sends nothing.

## Share only if you choose

Leave the box empty and choose **Finish** to keep cases and activity on this Mac. If your hospital allows sharing and you want to opt in, have Asad [set up the connection](SUPPORT.md#encrypted-feedback) first. Choose **Show what will be sent** to inspect the entries.

The checkbox reads **Share my confirmed cases and future usage log with Asad to improve GI Log.** Check it only if you agree, then choose **Finish**.

GI Log checks confirmed cases for possible identifiers again. A warning keeps that case out, even if you accepted the warning earlier. The check can miss things. Every shared case includes your original procedure text and how it was read and reviewed. Matching saved phrases can be included. The case date, site, separate notes, pay and contract settings stay out.

GI Log keeps 90 days of activity on this Mac. It records screens opened, review steps, question types, time from first opening a card to confirmation and whether operations worked. Unopened cards have no review time. Usage leaves out your words, codes, answers and searches. Only activity after you agree can be sent, with cases or on its own. Automatic technical reports need a separate Yes. They describe where GI Log failed and how often, without error messages or anything you typed.

- GI Log encrypts the entries on this Mac so only Asad’s private key can open them. It sends existing cases when you opt in. It checks for waiting cases and usage on open and every four hours.
- Open **More → Settings → Sharing** to check the last send, cases waiting and cases held back. **Pause** stops future sends. It cannot recall a delivery already made. To resume, read the sharing choice again and choose **Share my confirmed cases and future usage log with Asad to improve GI Log.**
- **Sharing is paused** means the last send did not finish. Keep working. GI Log tries again automatically. If it persists, ask Asad to check the connection.
- Under **More → Settings → Backups**, **Export my confirmed cases** saves a readable CSV in a folder you choose, even with sharing off. It skips cases without a saved reading and entries that fail the identifier check. Keep this file private and outside cloud folders.

## Add and review

![Case text and Save drafts and review in an earlier preview](screenshots/m11b-add.png)

Check the site, service date and procedure type. GI Log remembers the last site and procedure type you saved. Paste your lines. **Look up without saving** previews them. **Save drafts and review** keeps them in your log. If an identifier warning appears, remove anything private and try again.

Open a case with a click or Enter. Answer one question at a time in yellow. Point to a code to see its words in blue. On a **Take a look** case, check the rows under your words. Choose **Change** beside an answer to choose again. Use **Confirm** for one case or the button above the ready cases for a group. With two ready, it says **Confirm all 2**. Confirmed cases stay listed. Only confirmed work counts. Saving a change to a confirmed case takes it out of the total until you confirm it again.

Choose **Edit** to correct the date, site or words, change a count, remove a line or open **Modifier** beside a code. Changing the words replaces the procedures and answers. In **Add a procedure**, pick a matching name or type a code and choose **Add**. Choose **Save** to apply your changes. To teach GI Log a phrase for a procedure you added, open **Edit** again and choose **Yes** under **Written in the note?** to see **Remember this phrase**.

Choose **More → Set aside for later** to come back to a case. **More** also offers **Private note**, **Harder than usual**, **Copy codes** and any **Report reminders**. To restore the original suggestions, choose **Edit → Start over → Save**. To delete a case, choose **Delete** on its card, then **Delete case** or **Keep it**. For feedback about the open case, choose **Give feedback** at the top.

**Undo** at the top of Review names the last step. Choose it again to go back further. GI Log keeps up to 50 steps until you close it. Private notes, duration and complexity save separately. Deleting a case is permanent.

Under **More → Settings → Coding choices → Coding defaults**, **Assume one unless my note says more** starts off. Turn it on and save to see **Counted as 1** when the app would otherwise ask about a missing count on a count and duct check. You can change it on each case. Your coding team has the final say.

## Check your totals

Open **Summary**. Choose **Month**, **Quarter**, **6 months** or **Year** and use the arrows for earlier periods. Add your rate, contract start date, length and yearly target in **My contract** if you have them. A start date and length add the **Contract** view.

Check the totals and pace. Open **All case types** above the chart and tick the types you want in the bars and the Cases table. The totals and pace still cover the whole period. Tick **All case types** to reset. Point to a bar or focus it with the keyboard for a breakdown. **Save full dates from now on** changes only new entries.

Below the bars, open either report for the selected period.

- In **Hospital check**, choose **Add** beside a month, enter **Hospital cases** and **Hospital wRVUs**, then choose **Save**. Use **Edit** to correct a report. Only months with reports count in the comparison. On Summary, the thin gray bars show those reports when the chart is monthly and all types are selected.
- In **Call weeks**, choose a calendar row to mark seven days. Choose it again to clear them. Each week counts from its first day. Set **wRVUs for each call week** here or in **My contract**. Look below the calendar for the total and the source of the value.

In **Cases**, choose a status or sort by **Date**, **Case**, **Type**, **wRVUs** or **Status**. On a narrow screen the type sits beside the case text. Use the page arrows or change **Rows** from 10 to 25, 50 or 100. The log remembers the size. **Edit** and **Undo** work here too. Below the table, open **Pay** or **More detail** for the same period.

## Backups, updates and help

Open **More → Settings**. Each row shows its current state. Choose **My contract**, **Coding choices**, **Sharing**, **Backups**, **Medicare files and AI reader** or **Advanced**. Choose **Back** to return to the list. Visits, Credentials, Guide and Accuracy are also in **More**. To bring back a question you answered with **Yes, every time**, choose **Ask me again** under **Advanced**. This affects future cases.

- Open **Backups** to check your copies. The first time you open GI Log each day, it saves a local backup. **Back up now** saves an extra copy. **Restore from a backup** replaces the log with the selected copy. Ask for help if you’re unsure which copy to use.
- At the top of Settings, choose **Check for updates** beside your version, even if you chose **Later** today. When an update appears, read what changed and save work in other tabs. Choose **Update now** to back up and reopen, or **Later** to keep working. Automatic updates start off under **Advanced → Updates**.
- To report a problem, choose **Give feedback** or use the box on the error page. Leave out patient information. **Include technical details** adds the location of that error. Untick it to leave this out. Choose **Save feedback**. Your message is saved on this Mac and goes to Asad automatically, even with sharing off. Find it in **Sharing → My feedback**. Never send a backup or a move file for support.

## January · moving to the new Mac

1. On the old Mac, finish editing and choose **More → Settings → Backups → Back up now**. Choose **Move to another Mac** and select a local encrypted drive. Keep the move ZIP private. Quit GI Log.
2. Install GI Log on the new Mac using the same line above. Open it and choose **More → Settings → Backups → Restore from a backup**. Under **Move file from another Mac**, select the ZIP, then choose **Import and replace this log**.
3. When the app reopens, check a recent confirmed month, your settings, saved phrases and an attachment. Set up and test the optional AI double-check again. The move file leaves out the model, sharing choice and token. After a restore or move, set up the connection on this Mac and choose again if you want to share.
4. Make a new backup. Keep the original Mac unchanged until you have checked the new log. Remove temporary transfer copies when you no longer need them.
