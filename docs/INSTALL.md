# GI Log on your Mac

GI Log opens in your browser. Your log stays on this Mac. Use it only if your hospital allows it. Leave out patient information.

## Install once

1. Connect to the internet and plug in your Mac. Press **Command–Space**, type **Terminal** and press **Return**.
2. Copy this whole line, paste it into Terminal and press **Return** once.

   ```sh
   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/aokassamali/gi-wrvu/v0.11.1/scripts/install.sh)"
   ```

3. The optional second reader downloads during installation. The file is 2.55 GiB and may take several minutes. Wait for **GI Log is ready**. Close Terminal. Open **Applications** in Finder and double-click **GI Log**. If it’s missing, press **Command–Space** and search for **GI Log**. If the Mac blocks it or asks you to change security settings, stop and ask for help.
4. Leave the GI Log icon running while you work in the browser. To stop it, click that icon in the Dock and press **Command–Q**. Closing the browser tab alone leaves it running.

## First time

![The welcome screen with Try demo and Continue](screenshots/m11a-welcome.png)

Choose **Try demo** to practice with made-up cases. A banner tells you when you’re in the demo. **Leave demo** returns you to your own log. You can quit during setup and continue next time. **Settings → Open setup** starts the tour again.

![The practice screen showing what to paste](screenshots/m11a-paste.png)

- Put each case on its own line. Never paste a chart, patient details, names, record numbers, contact information or full dates. Choose the date separately. Read what you pasted even if no warning appears.
- The second reader checks the first reading on this Mac. When you see **SHA-256 matches the release**, choose **Continue**. If the connection broke, choose **Resume download**. If you installed an earlier version, choose **Update now** when opening GI Log, then **Settings → Second reader → Download second reader** if the file is missing. You can keep working with the first reader alone.
- Choose **Test second reader**. It reads five made-up entries and sets a time limit for this Mac. Wait for **seconds per note**. If the test fails, finish setup with the first reader and ask your helper later.
- Give the site a short nickname and choose how much of the date to save. The log reopens. Check the defaults in **Settings** and add your own contract figures there if you want pay estimates.
- Before relying on values, have your helper [load the Medicare files](SUPPORT.md#medicare-files) and check **Settings → This Mac**. The database should say **OK**, reference data **Loaded** and FileVault **On**. Keep any backups and exports away from cloud folders.

## Add and review

![The Add cases page in the demo](screenshots/m11a-add.png)

Choose the site, service date and procedure type. Paste your lines. **Look up without saving** previews them. **Save drafts and review** keeps them in your log. If an identifier warning appears, remove anything private and try again.

![The review cards in the demo](screenshots/m11a-review.png)

Point to a suggestion to see the words it came from. Answer required questions, check the suggestions and confirm only what looks right. **Review later** saves a case for another day. Only confirmed work counts. Your coding team has the final say.

## Backups, updates and help

![Settings on an empty example installation](screenshots/m11a-settings.png)

- The first time you open GI Log each day, it saves a local backup. **Back up now** saves an extra copy. **Restore from a backup** replaces the log with the selected copy. Ask for help if you’re unsure which copy to use.
- When an update appears, read what changed. Choose **Update now** to back up and reopen, or **Later** to work as usual. Automatic updates start off.
- If something goes wrong, open **Settings → Report a problem**. Use a short description such as “The page is blank”. Leave it blank if needed. Choose **Save problem ZIP**, pick a local folder, then send only the file starting with **GI-Log-problem** to your helper. The app sends nothing for you. Never send a backup or a move file for support.

## January · moving to the new Mac

1. On the old Mac, finish editing and choose **Settings → Back up now**. Choose **Move to another Mac** and select a local encrypted drive. Keep the move ZIP private. Quit GI Log.
2. Install GI Log on the new Mac using the same line above. Open it and choose **Settings → Restore from a backup**. Under **Move file from another Mac**, select the ZIP, then choose **Import and replace this log**.
3. When the app reopens, check a recent confirmed month, your settings, saved phrases and an attachment. Set up and test the optional second reader again. The move file leaves out the model.
4. Make a new backup. Keep the original Mac unchanged until you have checked the new log. Remove temporary transfer copies when you no longer need them.
