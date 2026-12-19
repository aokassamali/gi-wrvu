# GI Log on your Mac

GI Log opens in your browser. Your log is stored on this Mac. Sharing confirmed cases is optional and starts off. Use it only if your hospital allows it. Leave out patient information.

## Install once

1. Connect to the internet and plug in your Mac. Press **Command–Space**, type **Terminal** and press **Return**.
2. Copy this whole line, paste it into Terminal and press **Return** once.

   ```sh
   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/aokassamali/gi-wrvu/v0.11.3/scripts/install.sh)"
   ```

3. The optional AI double-check downloads during installation. The file is 2.55 GiB and may take several minutes. Wait for **GI Log is ready**. Close Terminal. Open **Applications** in Finder and double-click **GI Log**. If it’s missing, press **Command–Space** and search for **GI Log**. If the Mac blocks it or asks you to change security settings, stop and ask for help.
4. Leave the GI Log icon running while you work in the browser. To stop it, click that icon in the Dock and press **Command–Q**. Closing the browser tab alone leaves it running.

## First time

![The welcome screen with Try demo and Continue](screenshots/m11b-welcome.png)

Choose **Try demo** to open Review with ten made-up cases. **Practice values** means each unit is worth a pretend 1.00 wRVU in this separate log. **Leave demo** returns you to your own log. You can quit during setup and continue next time. **More → Settings → Help → Open setup** starts the tour again.

![The practice screen showing what to paste](screenshots/m11b-paste.png)

- Put each case on its own line. Never paste a chart, patient details, names, record numbers, contact information or full dates. Choose the date separately. Read what you pasted even if no warning appears.
- **AI double-check** is optional. A small AI model on this Mac reads each note again. When it disagrees with the first reading, you are asked which is right. When you see **SHA-256 matches the release**, choose **Continue**. If the connection broke, choose **Resume download**. If you installed an earlier version, choose **Update now** when opening GI Log, then **More → Settings → This Mac → AI double-check → Download AI double-check** if the file is missing. You can keep working with the first reader alone.
- Choose **Test AI double-check**. It reads five made-up entries and sets a time limit for this Mac. Wait for **seconds per note**. If the test fails, finish setup with the first reader and ask your helper later.
- Give the site a short nickname and choose how much of the date to save. The log reopens. Check the defaults in **More → Settings → My setup** and add your own contract figures there if you want pay estimates.
- Before relying on values, have your helper [load the Medicare files](SUPPORT.md#medicare-files) and check **More → Settings → Help**. The database should say **OK**, reference data **Loaded** and FileVault **On**. Keep any backups and exports away from cloud folders.

## Share only if you choose

![The unchecked consent box at the end of setup](screenshots/m11b-consent.png)

Leave the box empty and choose **Finish** to keep cases on this Mac. If your hospital allows it and you want Asad to receive your confirmed cases, have him [set up the connection](SUPPORT.md#encrypted-feedback) first. Select **Show what will be sent** to inspect the exact entries. Check the box only if you agree.

GI Log checks confirmed cases for possible identifiers again. A warning keeps that case out, even if you accepted the warning earlier. The check can miss things. Every shared case includes your original procedure text and how it was read and reviewed. Matching saved phrases can be included. The case date, site, separate notes, pay and contract settings stay out.

![Sharing controls with made-up cases](screenshots/m11b-sharing.png)

- GI Log encrypts the entries on this Mac so only Asad’s private key can open them. It sends existing cases when you opt in. It sends new or revised confirmed cases the next time the app opens.
- Open **More → Settings → This Mac → Sharing** to check the last send, cases waiting and cases held back. **Pause** stops future sends. It cannot recall a delivery already made. To resume, choose **Share my confirmed cases with Asad so the app can improve**.
- **Sharing is paused** means the last send did not finish. Keep working. The queue stays here for the next opening. If it persists, ask Asad to check the connection.
- **Export my confirmed cases** saves a readable CSV in a folder you choose, even with sharing off. It skips cases without a saved reading and entries that fail the identifier check. Keep this file private and outside cloud folders.

## Add and review

![The Add cases page in the demo](screenshots/m11b-add.png)

Check the site, service date and procedure type. GI Log remembers the last site and procedure type you saved. Paste your lines. **Look up without saving** previews them. **Save drafts and review** keeps them in your log. If an identifier warning appears, remove anything private and try again.

![One open demo case with a question and its two highlighted phrases](screenshots/m11d-review.png)

Choose **Got it** to dismiss the introduction. Start with the yellow questions. Point to a code to see the words it came from. Click the included code count for details. On a **Take a look** case, check the suggested choice and use **Change** if needed. **Confirm all** applies only to ready cases. **Undo** reverses the last confirmation, including a group, until you confirm again or leave Review.

Use **Later** to set a case aside. **Edit** lets you change units or search for a procedure by name or short form. When you add a procedure, **Written in the note?** starts at No. Choose Yes to see **Remember this phrase**. **More** on the card holds the private note, duration, complexity, report checklist and copy button. Only confirmed work counts.

Under **More → Settings → My setup → Coding defaults**, **Assume one unless my note says more** starts off. Turn it on and save to see **Counted as 1** when the app would otherwise ask about a missing count on a count and duct check. You can change it on each case. Your coding team has the final say.

## Backups, updates and help

![Settings on a practice log](screenshots/m11b-settings-after.png)

Open **More → Settings** for **My setup**, **This Mac**, **Help** and **Advanced**. Visits, Credentials, Guide and Accuracy are also in **More**.

- In **This Mac**, check backups and updates. The first time you open GI Log each day, it saves a local backup. **Back up now** saves an extra copy. **Restore from a backup** replaces the log with the selected copy. Ask for help if you’re unsure which copy to use.
- When an update appears, read what changed. Choose **Update now** to back up and reopen, or **Later** to work as usual. Automatic updates start off.
- If something goes wrong, open **More → Settings → Help → Report a problem**. Use a short description such as “The page is blank”. Leave it blank if needed. Choose **Send to Asad** to encrypt and send this one technical report. This works with case sharing off. You can also choose **Save problem ZIP**, pick a local folder and give Asad only the file starting with **GI-Log-problem**. Never send a backup or a move file for support.

## January · moving to the new Mac

1. On the old Mac, finish editing and choose **More → Settings → This Mac → Back up now**. Choose **Move to another Mac** and select a local encrypted drive. Keep the move ZIP private. Quit GI Log.
2. Install GI Log on the new Mac using the same line above. Open it and choose **More → Settings → This Mac → Restore from a backup**. Under **Move file from another Mac**, select the ZIP, then choose **Import and replace this log**.
3. When the app reopens, check a recent confirmed month, your settings, saved phrases and an attachment. Set up and test the optional AI double-check again. The move file leaves out the model, sharing choice and token. After a restore or move, set up the connection on this Mac and choose again if you want to share.
4. Make a new backup. Keep the original Mac unchanged until you have checked the new log. Remove temporary transfer copies when you no longer need them.
