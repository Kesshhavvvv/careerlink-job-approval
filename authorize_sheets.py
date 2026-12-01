#!/usr/bin/env python3
"""Authorize Google Sheets access for the local CareerLink script.

Read-only by default. Pass --edit for live runs: after CareerLink confirms a decision, the script writes
"Reviewer Decision" and "Reviewed By" back to the sheet, which needs edit access.
"""
import argparse
import json
import os
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client_json", type=Path)
    parser.add_argument("token_file", type=Path)
    parser.add_argument("--edit", action="store_true",
                        help="Also allow writing results back to the sheet (needed for --apply runs)")
    args = parser.parse_args()
    destination = args.token_file.expanduser()
    if destination.exists():
        parser.error("Choose a new token path. Existing credentials are preserved.")

    scope = ("https://www.googleapis.com/auth/spreadsheets" if args.edit
             else "https://www.googleapis.com/auth/spreadsheets.readonly")
    flow = InstalledAppFlow.from_client_secrets_file(str(args.client_json), [scope])
    credentials = flow.run_local_server(
        host="localhost", port=0, prompt="consent",
        authorization_prompt_message="Open the sign-in page in your browser.",
    )
    if not credentials.refresh_token:
        parser.error("Google did not issue a refresh token.")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                   "w", encoding="utf-8") as handle:
        json.dump({
            "type": "authorized_user",
            "client_id": credentials.client_id,
            "client_secret": credentials.client_secret,
            "refresh_token": credentials.refresh_token,
            "scopes": [scope],
        }, handle)
    print(f"{'Edit' if args.edit else 'Read-only'} credentials saved to {destination}")


if __name__ == "__main__":
    main()
