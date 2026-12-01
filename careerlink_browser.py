"""CareerLink browser adapter. Sign in through normal Chrome, then attach to that window."""
import atexit
import difflib
import json
import os
import re
import socket
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

import config  # loads .env

HOST = os.environ.get("CAREERLINK_HOST", "https://career-asu.admin.12twenty.com").rstrip("/")
STATUS = re.compile(r"^Job Posting Status: (Pending Approval|Application Open|Application Closed|Rejected)\.")
PROFILE = Path(os.environ.get("CAREERLINK_PROFILE", "~/.local/share/careerlink-sync/browser")).expanduser()
CDP_PORT = int(os.environ.get("CAREERLINK_CDP_PORT", "9222"))
CHROME = os.environ.get("CAREERLINK_CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
_runner = _context = _page = _db = None
_current = None
_selected = None


def _port_open():
    with socket.socket() as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(("127.0.0.1", CDP_PORT)) == 0


def open_chrome():
    if _port_open():
        return
    if not Path(CHROME).is_file():
        raise RuntimeError("Google Chrome was not found")
    PROFILE.mkdir(mode=0o700, parents=True, exist_ok=True)
    subprocess.Popen(
        [CHROME, f"--user-data-dir={PROFILE}", f"--remote-debugging-port={CDP_PORT}",
         HOST + "/dashboard/"],
        start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if _port_open():
            return
        time.sleep(0.2)
    raise RuntimeError("Chrome did not become ready")


def page():
    global _runner, _context, _page
    if _page is None:
        if not _port_open():
            raise RuntimeError("Sign in with python careerlink_browser.py and leave that Chrome window open")
        _runner = sync_playwright().start()
        browser = _runner.chromium.connect_over_cdp(f"http://127.0.0.1:{CDP_PORT}")
        if not browser.contexts:
            raise RuntimeError("Chrome has no open window")
        _context = browser.contexts[0]
        _context.set_default_timeout(8000)
        _page = _context.pages[0] if _context.pages else _context.new_page()
    return _page


@atexit.register
def close():
    # The signed-in Chrome window belongs to the user. Closing the context would quit it.
    if _runner is not None:
        _runner.stop()
    if _db is not None:
        _db.close()


def journal():
    global _db
    if _db is None:
        _db = sqlite3.connect(PROFILE.parent / "execution.sqlite3")
        _db.execute("""CREATE TABLE IF NOT EXISTS execution (
            job_id TEXT PRIMARY KEY, action TEXT NOT NULL,
            state TEXT NOT NULL, details TEXT NOT NULL)""")
    return _db


def save(job_id, action, state, details):
    db = journal()
    with db:
        db.execute("INSERT OR REPLACE INTO execution VALUES (?, ?, ?, ?)",
                   (job_id, action, state, json.dumps(details)))


def normalize(value):
    return " ".join(value.split())


def get_job(job_id):
    global _current
    if not re.fullmatch(r"[0-9]+", job_id):
        raise ValueError("Invalid job ID")
    p = page()
    dismiss_dialog()
    route = f"/jobPostings#/jobPostings/{job_id}?p=false"
    previous = ""
    if p.url != HOST + route and p.locator("h1").count():
        previous = normalize(p.locator("h1").first.inner_text())
    if _current != job_id or p.url != HOST + route:
        p.goto(HOST + route, wait_until="domcontentloaded")
        _current = job_id
    # Hash routes keep the previous posting on screen until its details are replaced.
    p.wait_for_function(
        """([jobId, previous]) => {
            const onJob = location.hash.includes('/jobPostings/' + jobId);
            const title = (document.querySelector('h1')?.innerText || '').replace(/\\s+/g, ' ').trim();
            const employer = [...document.querySelectorAll('dt')].find((dt) => dt.innerText.trim() === 'Employer');
            const name = (employer?.nextElementSibling?.innerText || '').replace(/\\s+/g, ' ').trim();
            return onJob && title && name && (!previous || title !== previous);
        }""",
        arg=[job_id, previous], timeout=20000)
    p.get_by_text(STATUS).wait_for(timeout=30000)
    title = p.locator("h1").first.inner_text()
    employer = p.get_by_text("Employer", exact=True).and_(p.locator("dt")).locator(
        "xpath=following-sibling::dd[1]").first.inner_text()
    match = STATUS.match(p.get_by_text(STATUS).inner_text())
    if not match or p.url != HOST + route:
        raise RuntimeError("Unexpected page or posting status")
    status = match.group(1)
    return {"job_id": job_id, "title": normalize(title), "employer": normalize(employer),
            "status": "pending" if status == "Pending Approval" else status,
            "decision": {"Application Open": "approve", "Rejected": "reject"}.get(status)}


DEFAULT_STUDENT_GROUPS = [
    "Undergraduate Student", "Graduate Student", "Certificate Student", "First-year",
    "Sophomore", "Junior", "Senior", "Postdoctoral",
]
FIELDS = ("Industry", "Job Function", "Type of Job", "Student Group")
GROUP_RULES = (
    (r"\bjuniors?\s+(?:and|or)\s+seniors?\b", ("Junior", "Senior")),
    (r"\bmust be an?\s+senior\b|\bseniors?\s+only\b|\bonly\s+seniors?\b", ("Senior",)),
    (r"\bmust be an?\s+junior\b|\bjuniors?\s+only\b|\bonly\s+juniors?\b", ("Junior",)),
    (r"\bmust be an?\s+sophomore\b|\bsophomores?\s+only\b|\bonly\s+sophomores?\b", ("Sophomore",)),
    (r"\bmust be an?\s+(?:first[- ]year|freshman)\b|\b(?:first[- ]years?|freshm[ae]n)\s+only\b",
     ("First-year",)),
    (r"\bmust be an?\s+undergraduate\b|\bundergraduate\s+students?\s+only\b"
     r"|\bonly\s+undergraduate\s+students?\b|\bcurrent\s+undergraduate\s+students?\s+only\b",
     ("Undergraduate Student",)),
    (r"\bmust be an?\s+graduate\b|\bgraduate\s+students?\s+only\b|\bonly\s+graduate\s+students?\b"
     r"|\b(?:phd|doctoral|mba)\s+students?\s+only\b",
     ("Graduate Student",)),
)
_reasons = []


class ReviewRequired(Exception):
    def __init__(self, unresolved):
        super().__init__("requires review")
        self.unresolved = unresolved


def review_reasons():
    return list(_reasons)


def split_pipe(value):
    return [part.strip() for part in str(value or "").split("|") if part.strip()]


def same_selection(actual, expected):
    return sorted(actual) == sorted(expected)


def resolve_authorized(row, field, explicit_key, recommended_key):
    explicit = split_pipe(row.get(explicit_key, ""))
    recommended = split_pipe(row.get(recommended_key, ""))
    if explicit and recommended and explicit != recommended:
        return [], [{"field": field, "value": " | ".join(explicit),
                     "reason": "conflicts with recommendation '" + " | ".join(recommended) + "'"}]
    chosen = explicit or recommended
    if not chosen:
        return [], [{"field": field, "value": "", "reason": "missing"}]
    return chosen, []


def classify_student_group(row, description):
    """Use an explicit sheet cell, otherwise a clear class limit, otherwise the eight defaults.

    A mention such as "undergraduate student" or "class standing" does not block
    approval. The sheet's Approve decision is the prescreen.
    """
    explicit = split_pipe(row.get("Student Group", ""))
    if explicit:
        return explicit, []
    text = description or ""
    for pattern, groups in GROUP_RULES:
        if re.search(pattern, text, re.I):
            return list(groups), []
    return list(DEFAULT_STUDENT_GROUPS), []


def canonical_option(value, available):
    exact = [name for name in available if name == value]
    if len(exact) == 1:
        return exact[0]
    folded = [name for name in available if name.casefold() == value.casefold()]
    if len(folded) == 1:
        return folded[0]
    hits = difflib.get_close_matches(value, available, n=2, cutoff=0.92)
    if len(hits) == 1:
        return hits[0]
    return None


def resolve_menu_values(label, wanted, existing, available):
    usable = [value for value in wanted if value.casefold() != "reviewer decision required"]
    if not usable:
        if existing:
            return list(existing), []
        # CareerLink requires an industry. This is the menu's own unspecified choice.
        if label == "Industry" and "Other Industries" in available:
            return ["Other Industries"], []
        return [], [{"field": label, "value": "", "reason": "missing"}]
    chosen = []
    unresolved = []
    for value in usable:
        match = canonical_option(value, available)
        if match is None:
            unresolved.append({"field": label, "value": value, "reason": "unavailable"})
        elif match in chosen:
            unresolved.append({"field": label, "value": value, "reason": "ambiguous"})
        else:
            chosen.append(match)
    return chosen, unresolved


def match_values(field, wanted, available):
    unresolved = []
    for value in wanted:
        count = sum(name == value for name in available)
        reason = "unavailable" if count == 0 else "ambiguous" if count != 1 or wanted.count(value) != 1 else ""
        if reason:
            unresolved.append({"field": field, "value": value, "reason": reason})
    return unresolved


def resolve_job_type(sheet_value, existing, available):
    sheet_value = (sheet_value or "").strip()
    if sheet_value:
        if existing == [sheet_value]:
            return [sheet_value], []
        if existing:
            return [], [{"field": "Type of Job", "value": sheet_value,
                         "reason": "conflicts with CareerLink selection '" + " | ".join(existing) + "'"}]
        return [sheet_value], match_values("Type of Job", [sheet_value], available)
    if len(existing) == 1:
        return list(existing), []
    if not existing:
        return [], [{"field": "Type of Job", "value": "", "reason": "missing"}]
    return [], [{"field": "Type of Job", "value": " | ".join(existing), "reason": "ambiguous"}]


def posting_description():
    return page().evaluate("""() => {
        const heading = [...document.querySelectorAll('h3')]
            .find((node) => node.innerText.trim() === 'Job Description');
        if (!heading || !heading.parentElement) return '';
        return heading.parentElement.innerText.replace(/^Job Description\\s*/, '');
    }""") or ""


def dismiss_dialog():
    dialog = page().get_by_role("dialog")
    if not dialog.count() or not dialog.first.is_visible():
        return
    cancel = dialog.get_by_role("button", name="Cancel", exact=True)
    if cancel.count():
        cancel.click()
        dialog.first.wait_for(state="hidden")


def prepare(job, item, row):
    global _reasons
    _reasons = []
    prior = journal().execute(
        "SELECT state FROM execution WHERE job_id = ?", (item["job_id"],)).fetchone()
    if prior and prior[0] == "verified":
        raise RuntimeError("Prior submission requires reconciliation")
    content = page().locator(".tab-content").first.inner_text()
    # "unpaid time" is leave language, not an unpaid job.
    blocked = re.search(
        r"\b(?:unpaid(?!\s+time\b)|commission[- ]only|10\+?\s+years?(?:\s+of)?\s+experience)\b",
        item["title"] + " " + row.get("Job Type", "") + " " + content, re.I)
    if blocked:
        _reasons = [{"field": "posting", "value": blocked.group(0), "reason": "requires review"}]
        return None
    if not page().get_by_role("button", name=row["Application URL"], exact=True).count():
        _reasons = [{"field": "Application URL", "value": row.get("Application URL", ""),
                     "reason": "unavailable"}]
        return None
    if item["action"] == "reject":
        return {}
    industry, industry_issues = resolve_authorized(row, "Industry", "Industry", "Recommended Industry")
    function, function_issues = resolve_authorized(
        row, "Job Function", "Job Function", "Recommended Job Functions")
    groups, group_issues = classify_student_group(row, posting_description())
    unresolved = industry_issues + function_issues + group_issues
    return {"Industry": industry, "Job Function": function, "Student Group": groups,
            "Type of Job": row.get("Job Type", ""), "unresolved": unresolved}


def checked_names(items):
    return [item["text"] for item in items if item["checked"] and item["text"].casefold() != "select all"]


def option_names(items):
    return [item["text"] for item in items if item["text"].casefold() != "select all"]


def open_menu(dialog, label):
    field = dialog.get_by_text(label + "*", exact=True)
    container = field.locator("xpath=ancestor::*[.//button][1]")
    container.get_by_role("button").first.click()
    menu = dialog.locator("ul.multiselect-container").locator("visible=true").last
    menu.wait_for()
    return menu


def read_menu(dialog, label):
    menu = open_menu(dialog, label)
    items = menu.evaluate("""element => [...element.querySelectorAll("li")].map((item) => {
        const text = (item.querySelector("label")?.innerText || "").replace(/\\s+/g, " ").trim();
        const input = item.querySelector("input[type=checkbox]");
        return {text, checked: !!(input && input.checked)};
    }).filter((item) => item.text)""")
    dialog.get_by_role("heading").click()
    return items


def close_dialog(dialog):
    if not dialog.is_visible():
        return
    if dialog.locator("ul.multiselect-container").locator("visible=true").count():
        dialog.get_by_role("heading").click()
    cancel = dialog.get_by_role("button", name="Cancel", exact=True)
    if cancel.count():
        cancel.click()
        dialog.wait_for(state="hidden")


def select_options(dialog, label, expected):
    menu = open_menu(dialog, label)
    select_all = menu.get_by_role("checkbox", name="Select all", exact=True)
    if select_all.count() == 1 and select_all.is_checked():
        select_all.uncheck()
    for name in checked_names(read_open_menu(menu)):
        if name in expected:
            continue
        box = menu.get_by_role("checkbox", name=name, exact=True)
        if box.count() == 1 and box.is_checked():
            box.uncheck()
    for name in expected:
        box = menu.get_by_role("checkbox", name=name, exact=True)
        if box.count() != 1:
            reason = "unavailable" if box.count() == 0 else "ambiguous"
            raise ReviewRequired([{"field": label, "value": name, "reason": reason}])
        if not box.is_checked():
            box.check()
    chosen = checked_names(read_open_menu(menu))
    dialog.get_by_role("heading").click()
    if not same_selection(chosen, expected):
        raise ReviewRequired([{"field": label, "value": " | ".join(expected),
                              "reason": "selection did not match after update"}])


def read_open_menu(menu):
    return menu.evaluate("""element => [...element.querySelectorAll("li")].map((item) => {
        const text = (item.querySelector("label")?.innerText || "").replace(/\\s+/g, " ").trim();
        const input = item.querySelector("input[type=checkbox]");
        return {text, checked: !!(input && input.checked)};
    }).filter((item) => item.text)""")


def finalize_intent(payload, menus):
    existing = {label: checked_names(menus[label]) for label in FIELDS}
    available = {label: option_names(menus[label]) for label in FIELDS}
    unresolved = list(payload.get("unresolved", []))
    intended = {}
    for label in ("Industry", "Job Function", "Student Group"):
        wanted = list(payload.get(label) or [])
        if any(issue["field"] == label for issue in unresolved):
            intended[label] = wanted
            continue
        intended[label], issues = resolve_menu_values(
            label, wanted, existing[label], available[label])
        unresolved.extend(issues)
    job_type, job_issues = resolve_job_type(payload.get("Type of Job", ""), existing["Type of Job"],
                                            available["Type of Job"])
    intended["Type of Job"] = job_type
    unresolved.extend(job_issues)
    return existing, intended, unresolved


def approval_dialog(payload, *, commit):
    dismiss_dialog()
    page().get_by_role("button", name="Approve", exact=True).click()
    dialog = page().get_by_role("dialog")
    dialog.wait_for()
    report = {"existing": None, "intended": None, "unresolved": []}
    leave_open = False
    try:
        menus = {label: read_menu(dialog, label) for label in FIELDS}
        existing, intended, unresolved = finalize_intent(payload, menus)
        report = {"existing": existing, "intended": intended, "unresolved": unresolved}
        if unresolved or not commit:
            return report
        for label in FIELDS:
            if same_selection(existing[label], intended[label]):
                continue
            select_options(dialog, label, intended[label])
        verified = {label: checked_names(read_menu(dialog, label)) for label in FIELDS}
        mismatched = [label for label in FIELDS if not same_selection(verified[label], intended[label])]
        if mismatched:
            report["unresolved"] = [{"field": label, "value": " | ".join(intended[label]),
                                     "reason": "selection did not match after update"}
                                    for label in mismatched]
            report["existing"] = verified
            return report
        leave_open = True
        return report
    except ReviewRequired as exc:
        report["unresolved"] = exc.unresolved
        return report
    finally:
        if not leave_open:
            close_dialog(dialog)


def preview(job, item, row):
    payload = prepare(job, item, row)
    if payload is None:
        return {"existing": None, "intended": None, "unresolved": review_reasons()}
    if item["action"] == "reject":
        return {"existing": None, "intended": {"reason": item["reason"], "allow_resubmission": True},
                "unresolved": []}
    return approval_dialog(payload, commit=False)


def submit(job_id, action, payload, *, reason, allow_resubmission):
    global _selected
    p = page()
    if get_job(job_id)["status"] != "pending":
        raise RuntimeError("Posting changed before submission")
    if action == "approve":
        report = approval_dialog(payload, commit=True)
        if report["unresolved"]:
            raise ReviewRequired(report["unresolved"])
        dialog = p.get_by_role("dialog")
        button = dialog.get_by_role("button", name="Approve", exact=True)
        selected = {label: report["intended"][label] for label in FIELDS}
    else:
        p.get_by_role("button", name="Reject", exact=True).click()
        dialog = p.get_by_role("dialog")
        dialog.get_by_role("textbox", name="Reason for Rejecting").fill(reason)
        dialog.get_by_role("radio", name="Yes" if allow_resubmission else "No",
                           exact=True).check()
        button = dialog.get_by_role("button", name="Reject Job Posting", exact=True)
        selected = {}
    _selected = {"fields": selected, "reason": reason, "allow_resubmission": allow_resubmission}
    save(job_id, action, "submitting", _selected)
    button.click()
    dialog.wait_for(state="hidden")
    p.get_by_text(re.compile(r"^Job Posting Status: (Application Open|Application Closed|Rejected)\.")).wait_for(timeout=30000)


def record_verified_result(item, result):
    details = {**item, **result, **(_selected or {}),
               "verified_at": datetime.now(ZoneInfo("America/Phoenix")).isoformat()}
    save(item["job_id"], item["action"], "verified", details)


if __name__ == "__main__":
    open_chrome()
    input("Sign in manually in the Chrome window, then press Enter here. Leave Chrome open. ")
