# Run CareerLink approvals from VS Code

Use the VS Code terminal. Paste one block, wait until it finishes, then paste the next one. Leave the CareerLink Chrome window open the whole time.

The script reads the **Decision** column on the sheet tab named in `CAREERLINK_SHEET_TAB` in your `.env` file (see the README for setup). `Approve` approves the posting. `Reject` rejects it. You do not click those buttons yourself.

## 1. Open the project and turn on Python

This moves into the project folder and turns on the Python environment the script needs.

```bash
cd "$HOME/Job Approval"
source .venv/bin/activate
```

The start of the line should now look like `(.venv)`.

## 2. Open Chrome and sign in

This opens a normal Chrome window for CareerLink and waits. It does not approve anything.

```bash
python careerlink_browser.py
```

The terminal prints: `Sign in manually in the Chrome window, then press Enter here. Leave Chrome open.`

In that Chrome window:

1. If a Cloudflare "Verifying you are human" check appears, complete it once.
2. Sign in to CareerLink.
3. Wait until the CareerLink dashboard is actually on screen.

Then click the terminal and press Enter. Do not close the Chrome window.

## 3. Let the script read the Google Sheet

If `GOOGLE_APPLICATION_CREDENTIALS` is set in your `.env`, skip this step. Otherwise this points the script at the sheet login file. Paste it again if you open a new terminal.

```bash
export GOOGLE_APPLICATION_CREDENTIALS="$HOME/.config/careerlink-sheets/credentials.json"
```

## 4. Check one job without changing it

Replace the number with the Job ID from the sheet. This opens that posting and checks that the title and employer match. It does not approve or reject.

```bash
python careerlink_sync.py --browser-check --adapter careerlink_browser --job-id <JOB_ID>
```

`identity_matches: true` means the sheet row and the CareerLink page are the same job.

## 5. Preview the decision

This opens the approval box, shows the current choices and the choices it would enter, then closes the box. It does not save or approve.

```bash
python careerlink_sync.py --preview --adapter careerlink_browser --job-id <JOB_ID>
```

`unresolved` should be `[]` before you approve. If it lists a field and a value, the script will not submit that job.

## 6. Approve or reject that one job

This follows the sheet Decision for that Job ID. Approve and reject both happen here.

```bash
python careerlink_sync.py --apply --adapter careerlink_browser --job-id <JOB_ID>
```

`verified_and_logged` means CareerLink accepted the decision. The posting should say Application Open after an approval, or Rejected after a rejection.

## 7. Run several jobs

Paste the Job IDs inside the `for` line, with a space between each one. The script still handles one job at a time.

```bash
for id in JOB_ID_1 JOB_ID_2 JOB_ID_3; do
  python careerlink_sync.py --apply --adapter careerlink_browser --job-id "$id"
done
```

Run this only for jobs you have already checked. A command without `--job-id` walks every row on the tab.

## What the results mean

- `verified_and_logged`: the decision was submitted and CareerLink confirmed it.
- `already_processed_or_not_pending`: the posting was not waiting for a decision.
- `requires_review`: the script stopped before clicking. Read the field and value it prints.
- `identity_mismatch`: the sheet title or employer does not match the page.
- `reconcile_before_retry`: the script stopped because it could not confirm the result. Look at that posting in Chrome before running it again.

## Why sign-in kept failing

The first browser was opened by the automation tool, Playwright, not as a normal Chrome window. CareerLink's Cloudflare check saw that and kept asking "Verifying you are human" after every click. A grey bar also said Chrome was started with `--no-sandbox`, which is another sign that the window was automated.

The check command made this worse. It only waited about 20 seconds, then quit and closed the window while you were still signing in.

The fix is the two-step flow above. `careerlink_browser.py` opens ordinary Chrome and lets you sign in yourself. Later commands attach to that same window. They do not open a second automated browser.

## If the human check loops again

1. Press `Ctrl+C` in the terminal.
2. Quit the CareerLink Chrome window the script opened. Your personal Chrome can stay open.
3. Run `python careerlink_browser.py` again.
4. Finish the human check and sign in. Press Enter only after the dashboard is visible, and leave that window open.

If the grey "unsupported command-line flag" bar is back, that window is the old automated Chrome. Quit it and start again from step 2. Clicking the box in that window will not start working.

If Chrome says the profile is already in use, the last script window is still open. Quit that window, then run step 2 again.
