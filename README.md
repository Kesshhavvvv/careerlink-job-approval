# CareerLink job approval automation

Python tooling that reads approve/reject decisions from a Google Sheet and applies them in ASU CareerLink
(12twenty) through a signed-in Chrome window. You decide in the sheet. The script then:
1. opens each posting
2. fills the **Additional Details & Eligibility** form from the sheet row
3. clicks **Approve** (or **Reject**, with the reason)
4. checks that CareerLink shows the new status
5. logs the result and writes it back to the sheet

## Demo

A 40-second launch film of the automation, made from a recording of one real run.

| Video | Who it's for |
|---|---|
| [`demo/demo-full.mp4`](demo/demo-full.mp4) | Internal: real postings, unblurred |
| [`demo/demo-blurred.mp4`](demo/demo-blurred.mp4) | Shareable: job titles, employers and posting details blurred |

**The claim:** about 600 postings that would take 15 people 3–4 weeks to approve by hand were done in about
1.5 hours by the script. These are the author's own figures; the film shows them as stated and derives nothing
from them.

**What's real on screen:**
- The CareerLink screens are a recording of a real run: 10 postings checked, 9 approved and verified, 1 skipped
  because it was already open. That footage is sped up 6× in the payoff, and the film says so.
- The Google Sheet is a real screenshot. Row 607's values ("Research", "Artificial Intelligence") are the ones the
  script puts into that posting's form.
- The 15-screen grid is labelled as an illustration.

**Credits:**
- Music from the HeyGen music library.
- "Impact" by original_sound, CC BY 3.0. "Deep Whoosh #6" by Kinoton, CC0.
- Other sound effects from the HyperFrames bundled library.
- Made with [HyperFrames](https://hyperframes.heygen.com).

## How it works

```
Google Sheet (Decision + recommended values)
   → careerlink_sync.py reads and validates each row
   → careerlink_browser.py attaches to your signed-in Chrome (it never signs in for you)
   → opens the posting, fills Industry / Job Function / Type of Job / Student Group, clicks Approve or Reject
   → re-reads the posting status (Application Open / Rejected) to verify
   → writes the result to a local journal and back to the sheet ("Reviewer Decision", "Reviewed By")
```

Built-in safety rules:
- **Explicit decisions only.** A row is held, not submitted, if it has any of these problems:
  - no supported Decision
  - a duplicate or invalid Job ID
  - a missing title, employer or Application URL
  - a reject without a reason
- **Identity check.** The Job ID and title on the CareerLink page must match the sheet row.
- **Stops before submitting** if a menu value can't be matched or the page doesn't load as expected
  (`requires_review`). It stops the whole run if it can't confirm whether a submission went through
  (`reconcile_before_retry`).
- **Never repeats a submission blindly.** Postings that are already processed are skipped. A local journal
  (`~/.local/share/careerlink-sync/execution.sqlite3`) records every verified decision.
- **Your Chrome window stays yours.** You sign in yourself. The script attaches to that window and never
  closes it.

## Setup

### 1. Install

```bash
git clone https://github.com/Kesshhavvvv/careerlink-job-approval.git
cd careerlink-job-approval
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chrome
```

### 2. Google Cloud setup (one time): let the script read your sheet

The script reads the sheet through the Google Sheets API, using your own Google login. To create that login:

1. Open **[Google Cloud Console](https://console.cloud.google.com/)** and create a project, or pick an existing one.
2. Go to **APIs & Services → Library**, search for **Google Sheets API** and click **Enable**.
3. Go to **APIs & Services → OAuth consent screen**.
   - Choose **Internal** if your organisation allows it, otherwise **External**.
   - Fill in the app name and your email.
   - For External, add yourself under **Test users**.
4. Go to **APIs & Services → Credentials → Create credentials → OAuth client ID**.
   - Choose application type **Desktop app** and click **Create**.
   - Click **Download JSON** (for example to `~/Downloads/client_secret.json`).
5. Turn that client file into a login token for this script:

   ```bash
   python authorize_sheets.py ~/Downloads/client_secret.json ~/.config/careerlink-sheets/credentials.json --edit
   ```

   - A browser window opens. Sign in with the Google account that can open the sheet.
   - `--edit` is needed for live runs, because the script writes the result back to the sheet.
   - Leave `--edit` off for a read-only token, which is enough for dry runs and previews.
   - The token file is created so that only your user account can read it.
6. Keep `client_secret.json` and the token file **out of the repo**. Both are gitignored.

### 3. Find your sheet ID and tab name

Open the sheet in your browser. The **sheet ID** is the long part of the URL between `/d/` and `/edit`:

```
https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789/edit#gid=0
                                       └──────────── sheet ID ────────────┘
```

The **tab name** is the name on the tab at the bottom of the sheet, written exactly as shown (spaces and
apostrophes are fine). The Google account you authorised in step 2 must have access to the sheet: **edit**
access for live runs.

### 4. Create your `.env`

```bash
cp .env.example .env
```

Then fill in these settings:

| Setting | Required | What it is |
|---|---|---|
| `CAREERLINK_SHEET_ID` | yes | The sheet ID from step 3 |
| `CAREERLINK_SHEET_TAB` | yes | The tab with the decisions, for example `Approvals` |
| `CAREERLINK_REVIEWER_NAME` | yes | Written to **Reviewed By** after each verified decision |
| `GOOGLE_APPLICATION_CREDENTIALS` | yes | Path to the token file from step 2 |
| `CAREERLINK_HOST` | no | CareerLink admin URL (default `https://career-asu.admin.12twenty.com`) |
| `CAREERLINK_PROFILE` | no | Chrome profile folder for the signed-in window (default `~/.local/share/careerlink-sync/browser`) |
| `CAREERLINK_CDP_PORT` | no | Debugging port the script attaches to (default `9222`) |
| `CAREERLINK_CHROME` | no | Chrome executable (default: the macOS app path) |

`.env` is gitignored. A value exported in your terminal overrides the file for that run.

### 5. Sheet columns

The first row of the tab must contain these headers. Spelling and capitals matter; extra columns are fine.

| Column | Required | Used for |
|---|---|---|
| `Job ID` | yes | The CareerLink posting ID (digits only, unique per row) |
| `Job Title` | yes | Identity check against the posting |
| `Employer` | yes | Shown in the output; a row without it is held |
| `Decision` | yes | `Approve`, `Approved`, `Reject`, `Rejected` or `Reject - Allow Resubmission`. Or use `Reviewer Decision`, with `--decision-column "Reviewer Decision"` |
| `Application URL` | yes | Rows without an external application URL are held |
| `Job Type` | for approvals | Selected as **Type of Job** |
| `Industry` / `Recommended Industry` | for approvals | The **Industry** menu: the explicit value wins, otherwise the recommended one |
| `Job Function` / `Recommended Job Functions` | for approvals | The **Job Function** menu, same rule |
| `Student Group` | no | **Student Group**. If empty, a clear class limit in the posting text is used; otherwise the eight defaults |
| `Reviewer Notes` or `Decision Reason` | for rejects | The rejection reason |
| `Reviewer Decision`, `Reviewed By` | yes (written) | The script fills these after CareerLink confirms the decision |

Separate multiple values in one cell with `|`, for example `Research | Engineering`.

## Running it

Step-by-step commands (sign in, check one job, preview, approve one, run several) are in
**[INSTRUCTIONS.md](INSTRUCTIONS.md)**. In short:

```bash
python careerlink_browser.py                      # opens Chrome; sign in yourself, press Enter, leave it open
python careerlink_sync.py                         # dry run: plans every row, changes nothing
python careerlink_sync.py --preview --adapter careerlink_browser --job-id <JOB_ID>   # fills the form, doesn't approve
python careerlink_sync.py --apply   --adapter careerlink_browser --job-id <JOB_ID>   # live: one posting
```

## Files

| File | Purpose |
|---|---|
| `careerlink_sync.py` | Reads the sheet, validates rows, runs dry / preview / live modes, writes results back |
| `careerlink_browser.py` | The CareerLink adapter: attaches to Chrome, reads postings, fills and submits the approval form, keeps the journal |
| `authorize_sheets.py` | Creates the Google Sheets login token (read-only, or `--edit`) |
| `config.py` | Loads `.env` |
| `.env.example` | Every setting, with placeholders |
| `INSTRUCTIONS.md` | Runbook for day-to-day use |
| `demo/` | The two demo videos |

## Limits

- Built for ASU CareerLink's admin pages (12twenty). Another 12twenty instance may label fields differently.
- The default Chrome path is for macOS. Set `CAREERLINK_CHROME` on other systems.
- One posting at a time, by design: every submission is verified before the next one starts.
