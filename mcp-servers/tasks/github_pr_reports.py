"""Private Creations counted from one repository through the caller's GitHub connection."""
from datetime import datetime, timezone
import re

import creation_page as page
from creation_reports import Breakdown, Report, save_report, save_report_sheet
import creations
import mytools


LIMIT = mytools.MAX_ITEMS
_REPO = r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}"
_REPO_IN_TEXT = re.compile(r"(?<![\w/.-])(?:https://github\.com/)?(" + _REPO +
                           r")(?:/pulls)?/?(?![\w/-])", re.I)
_STATE_NAME = r"(?:open|closed(?: without merg(?:e|ing))?|merged)"
_SEPARATOR = r"(?:,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+|\s*/\s*)"
_STATE_LIST = re.compile(rf"\b{_STATE_NAME}(?:{_SEPARATOR}{_STATE_NAME}){{2}}\b")
_SCOPE = (f"This report counts the newest {LIMIT} pull requests by creation time in one "
          "GitHub repository, grouped by current status. Ask whether that scope works.")
UNREADABLE = "GitHub returned an incomplete pull request record. Ask again to read the repository."


def _repository(value):
    if not re.fullmatch(_REPO, value) or value.split("/")[1] in {".", ".."}:
        raise creations.Refused("Which GitHub repository should I read? Give its owner/name.")
    return value


def from_ask(what, kind, title=""):
    """Fallback for the regular chat maker. Only dispatch an unambiguous request.

    Refuse an unrecognised qualifier rather than answering a different question
    with an attractive chart. Other kinds of creations keep their usual path.
    """
    description = (what + " " + title).strip()
    if not re.search(r"\b(?:pull[ -]requests?|PRs?)\b", description, re.I):
        return None
    formats = re.findall(r"\b(dashboard|chart|report|spreadsheet|workbook|sheet|xlsx|excel|"
                         r"powerpoint|pptx|presentation|slides|deck)\b", description, re.I)
    if kind not in (page.DATA, page.SHEET, page.SLIDES) and not formats:
        return None
    if not re.search(r"\b(?:github|repo(?:sitory)?|pull[ -]requests?|PRs)\b",
                     description, re.I) and "/" not in description:
        return None
    matches = {m.group(1).rstrip(".").casefold(): m.group(1).rstrip(".")
               for m in _REPO_IN_TEXT.finditer(description)}
    if not matches and re.search(r"\b(?:tutorial|guide|how .*?works?|explaining)\b", what, re.I):
        return None
    if len(matches) != 1:
        raise creations.Refused("Which single GitHub repository should I read? Give its owner/name.")
    repository = _repository(next(iter(matches.values())))
    remaining = _REPO_IN_TEXT.sub(" ", what).lower()
    # Explicitly supported wording for a status breakdown. Dates, authors,
    # branches, state filters and other metrics need a different query.
    def remove_group(match):
        names = re.findall(r"\b(?:open|merged|closed)\b", match.group())
        return " " if len(set(names)) == 3 else match.group()

    remaining = _STATE_LIST.sub(remove_group, remaining)
    remaining = re.sub(rf"\b(?:latest|newest|most recent) {LIMIT}\b", "", remaining)
    if re.search(r"\bmy (?:github )?(?:pull requests?|prs?)\b", remaining):
        raise creations.Refused(_SCOPE)
    allowed = set(("a an the me us please make create build generate put together show give of in from for "
                   "on at my our this that with by to as using use repository repo github connected "
                   "account pull request requests pr prs status statuses state states breakdown counts "
                   "count grouped group their current newest latest most recent and how many are "
                   "showing shows broken down display give see want can you it").split())
    allowed.update(word.lower() for word in formats)
    allowed.update(("file", "data"))
    if set(re.findall(r"[\w]+", remaining)) - allowed:
        raise creations.Refused(_SCOPE)
    words = {word.lower() for word in formats}
    if kind == page.PAGE:
        if words & {"spreadsheet", "workbook", "sheet", "xlsx", "excel"}:
            kind = page.SHEET
        elif words & {"powerpoint", "pptx", "presentation", "slides", "deck"}:
            kind = page.SLIDES
        else:
            kind = page.DATA
    return repository, kind


def _state(row):
    if (not isinstance(row, dict) or type(row.get("number")) is not int or row["number"] < 1
            or "merged_at" not in row):
        raise creations.Refused(UNREADABLE)
    state, merged = row.get("state"), row["merged_at"]
    if state == "open" and merged is None:
        return "Open"
    if state == "closed" and merged is None:
        return "Closed without merge"
    if state == "closed" and isinstance(merged, str) and merged:
        return "Merged"
    raise creations.Refused(UNREADABLE)


def summarize(repository, records, partial):
    """Count exactly the supplied GitHub REST list rows. A full page may have older PRs."""
    _repository(repository)
    counts = {"Open": 0, "Merged": 0, "Closed without merge": 0}
    numbers = set()
    for row in records:
        counts[_state(row)] += 1
        numbers.add(row["number"])
    if len(numbers) != len(records):
        raise creations.Refused(UNREADABLE)
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    scope = (f"Newest {len(records)} by creation time. Older pull requests are excluded."
             if partial else "All pull requests returned for this repository.")
    if numbers:
        scope += f" PR numbers #{min(numbers)} through #{max(numbers)}."
    return Report(title=f"{repository} pull requests",
                  source=f"GitHub · {repository} · {timestamp}",
                  total=len(records), unit="pull requests",
                  breakdowns=[Breakdown("Status", list(counts.items()))], note=scope)


async def make(email, repository, kind, title=""):
    repository = _repository(repository.strip())
    if kind not in (page.DATA, page.SLIDES, page.SHEET):
        raise creations.Refused("Choose a dashboard, presentation or spreadsheet for the pull requests.")
    owner, repo = repository.split("/")
    tool = next(t for t in mytools.GITHUB_TOOLS if t.name == "list_repo_pull_requests")
    # One extra answer tells us whether any older PR exists. The shared
    # connector trims to LIMIT and records that fact in 'truncated'.
    answer = await mytools._call("github", tool, email, {"owner": owner, "repo": repo,
                                 "state": "all", "limit": LIMIT + 1})
    if not answer["ok"]:
        raise creations.Refused(answer["error"])
    records = answer.get("items")
    if not isinstance(records, list) or not isinstance(answer.get("truncated"), bool):
        raise creations.Refused(UNREADABLE)
    report = summarize(repository, records, answer["truncated"])
    if title.strip():
        report.title = " ".join(title.split())[:80]
    if kind == page.SHEET:
        rows = [["PR number", "Title", "Status", "GitHub URL"]]
        for row in records:
            if not isinstance(row.get("title"), str):
                raise creations.Refused(UNREADABLE)
            rows.append([str(row["number"]), row["title"], _state(row),
                         f"https://github.com/{repository}/pull/{row['number']}"])
        rows.extend([[], ["Source", report.source], ["Scope", report.note]])
        made = await save_report_sheet(email, report, rows, literal_columns=(1,))
    else:
        made = await save_report(email, kind, report)
    return {**made, "status": creations.READY, "total": report.total, "scope": report.note}
