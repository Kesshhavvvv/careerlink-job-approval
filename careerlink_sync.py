#!/usr/bin/env python3
"""Read one CareerLink decision tab and apply explicit decisions via a supported adapter."""
import argparse
import csv
import importlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import quote

import config  # loads .env

# Which Google Sheet and tab hold the decisions, and whose name is written to "Reviewed By".
# Set these in .env (see .env.example and the README); nothing about your sheet lives in the code.
SHEET_ID = config.required("CAREERLINK_SHEET_ID")
TAB = config.required("CAREERLINK_SHEET_TAB")
REVIEWER_NAME = config.required("CAREERLINK_REVIEWER_NAME")
DECISIONS = {"approve": "approve", "approved": "approve",
             "reject": "reject", "rejected": "reject",
             "reject - allow resubmission": "reject"}


def sheet_session(write=False):
    import google.auth
    from google.auth.transport.requests import AuthorizedSession
    scope = ("https://www.googleapis.com/auth/spreadsheets" if write
             else "https://www.googleapis.com/auth/spreadsheets.readonly")
    credentials, _ = google.auth.default(scopes=[scope])
    return AuthorizedSession(credentials)


def column_letter(index):
    number = index + 1
    letters = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def sheet_rows(filename):
    if filename:
        with filename.open(encoding="utf-8-sig", newline="") as source:
            return list(csv.reader(source))
    tab = "'" + TAB.replace("'", "''") + "'!A:Z"
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{SHEET_ID}/values/{quote(tab, safe='')}"
    response = sheet_session().get(url, timeout=30)
    response.raise_for_status()
    return response.json().get("values", [])


def confirm_on_sheet(row_number, decision_text):
    """Record that CareerLink accepted the sheet Decision."""
    if not decision_text:
        raise RuntimeError("Missing decision text for sheet confirmation")
    headers = [" ".join(str(cell or "").split()) for cell in sheet_rows(None)[0]]
    updates = {"Reviewer Decision": decision_text, "Reviewed By": REVIEWER_NAME}
    tab = "'" + TAB.replace("'", "''") + "'"
    data = []
    for name, value in updates.items():
        data.append({"range": f"{tab}!{column_letter(headers.index(name))}{row_number}",
                     "values": [[value]]})
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{SHEET_ID}/values:batchUpdate"
    response = sheet_session(write=True).post(
        url, json={"valueInputOption": "RAW", "data": data}, timeout=30)
    if response.status_code == 403 and "ACCESS_TOKEN_SCOPE_INSUFFICIENT" in response.text:
        raise RuntimeError("Google Sheet login can read but not edit. Sign in again with edit access.")
    response.raise_for_status()


def plan(values, column):
    if not values:
        raise ValueError("Decision tab is empty")
    headers = [" ".join(str(x or "").split()) for x in values[0]]
    required = {"Job ID", "Job Title", "Employer", column}
    if not required <= set(headers) or any(headers.count(h) != 1 for h in required):
        raise ValueError("Missing or duplicated required sheet headers")
    rows = [dict(zip(headers, (str(x or "").strip() for x in row)))
            for row in values[1:]]
    counts = Counter(row.get("Job ID") for row in rows)
    for number, row in enumerate(rows, 2):
        if not any(row.values()):
            continue
        job_id = row.get("Job ID", "")
        action = DECISIONS.get(row.get(column, "").casefold())
        reason = row.get("Reviewer Notes") or row.get("Decision Reason") or ""
        result = {"row": number, "job_id": job_id, "title": row.get("Job Title", ""),
                  "employer": row.get("Employer", ""), "action": action,
                  "reason": reason if action == "reject" else ""}
        if not re.fullmatch(r"[0-9]+", job_id):
            result["hold"] = "Missing or invalid job ID"
        elif counts[job_id] > 1:
            result["hold"] = "Duplicate job ID"
        elif not result["title"] or not result["employer"]:
            result["hold"] = "Missing title or employer"
        elif not action:
            result["hold"] = "No supported explicit decision"
        elif column == "Reviewer Decision" and not row.get("Reviewed By"):
            result["hold"] = "Missing reviewer attribution"
        elif not row.get("Application URL"):
            result["hold"] = "No external application URL"
        elif action == "reject" and not reason:
            result["hold"] = "Missing rejection reason"
        yield result, row


def same_posting(job, item):
    """The CareerLink job ID and title identify the posting.

    Employer text is not required to match. The sheet often has a longer legal
    name than the CareerLink page, such as Nationwide Mutual Insurance Company
    versus Nationwide.
    """
    title_matches = str(job["title"]).strip().casefold() == item["title"].casefold()
    return str(job["job_id"]).strip() == item["job_id"] and title_matches


def prior_state(adapter, job_id):
    journal = getattr(adapter, "journal", None)
    if journal is None:
        return None
    found = journal().execute(
        "SELECT state FROM execution WHERE job_id = ?", (job_id,)).fetchone()
    return found[0] if found else None


def apply_one(adapter, item, row):
    # Adapter must read live job state, validate the documented field options and
    # enforce ASU scope rules. It must raise or return a hold for uncertain cases.
    job = adapter.get_job(item["job_id"])
    if not same_posting(job, item):
        return "identity_mismatch", {}
    if job["status"] != "pending":
        # A confirmed approval whose sheet write failed should be recorded, not skipped.
        if (prior_state(adapter, item["job_id"]) == "verified"
                and job.get("decision") == item["action"]):
            confirm_on_sheet(item["row"], row.get("Decision", ""))
            return "verified_and_logged", {}
        return "already_processed_or_not_pending", {}
    payload = adapter.prepare(job, item, row)
    if payload is None:
        return "requires_review", {"unresolved": adapter.review_reasons()}
    try:
        # The adapter uses a conditional write when supported. Never blindly
        # repeat a submission following an error or timeout.
        adapter.submit(item["job_id"], item["action"], payload,
                       reason=item["reason"], allow_resubmission=item["action"] == "reject")
    except adapter.ReviewRequired as exc:
        return "requires_review", {"unresolved": exc.unresolved}
    result = adapter.get_job(item["job_id"])
    if result.get("decision") != item["action"]:
        raise RuntimeError("CareerLink did not confirm the requested decision")
    adapter.record_verified_result(item, result)
    confirm_on_sheet(item["row"], row.get("Decision", ""))
    return "verified_and_logged", {}


def preview_one(adapter, item, row):
    job = adapter.get_job(item["job_id"])
    if not same_posting(job, item):
        return {"outcome": "identity_mismatch"}
    if job["status"] != "pending":
        return {"outcome": "already_processed_or_not_pending"}
    return {"outcome": "preview", **adapter.preview(job, item, row)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, help="Use a local tab export for dry runs")
    parser.add_argument("--decision-column", choices=("Reviewer Decision", "Decision"),
                        default="Decision")
    parser.add_argument("--apply", action="store_true", help="Enable live writes")
    parser.add_argument("--adapter", help="Installed ASU integration module")
    parser.add_argument("--job-id", help="Limit a pilot run to this exact job ID")
    parser.add_argument("--browser-check", action="store_true",
                        help="Open matching jobs in the browser without submitting")
    parser.add_argument("--preview", action="store_true",
                        help="Open the approval dialog and report selections without approving")
    args = parser.parse_args()
    if args.browser_check and (args.apply or args.preview or not args.adapter or not args.job_id):
        parser.error("--browser-check requires --adapter and --job-id and cannot use --apply")
    if args.preview and (args.apply or not args.adapter or not args.job_id):
        parser.error("--preview requires --adapter and --job-id and cannot use --apply")
    if args.apply and (not args.adapter or args.csv):
        parser.error("Live execution requires an adapter and a live Google Sheet")
    adapter = importlib.import_module(args.adapter) if args.apply or args.browser_check or args.preview else None
    counts = Counter()
    matched = False
    for item, row in plan(sheet_rows(args.csv), args.decision_column):
        if args.job_id and item["job_id"] != args.job_id:
            continue
        matched = True
        extra = {}
        if item.get("hold"):
            outcome = "held"
        elif adapter is None:
            outcome = "planned"
        else:
            try:
                if args.browser_check:
                    job = adapter.get_job(item["job_id"])
                    outcome = {"browser_status": job["status"],
                               "identity_matches": same_posting(job, item)}
                    print(json.dumps({**item, **outcome}), flush=True)
                    return 0 if outcome["identity_matches"] else 1
                if args.preview:
                    outcome = preview_one(adapter, item, row)
                    print(json.dumps({**item, **outcome}), flush=True)
                    return 0 if not outcome.get("unresolved") else 1
                outcome, extra = apply_one(adapter, item, row)
            except Exception as exc:
                # Stop on an ambiguous write. Reconcile CareerLink and the log
                # before restarting. Do not print potentially sensitive errors.
                print(json.dumps({**item, "outcome": "reconcile_before_retry",
                                  "error_type": type(exc).__name__}), flush=True)
                return 1
        counts[outcome] += 1
        print(json.dumps({**item, "outcome": outcome, **(extra if adapter else {})}), flush=True)
    if args.job_id and not matched:
        parser.error("Job ID not found in the selected sheet tab")
    print(json.dumps({"summary": dict(counts)}), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
