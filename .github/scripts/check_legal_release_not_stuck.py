#!/usr/bin/env python3
"""Fail when the newest release run failed; name (warn on) any held release run.

Mirrors `infra-commons/security/.github/scripts/check_release_not_stuck.py` (since
`infra-commons/security#199`, 2026-11-10): `release-legal-review.yml` no longer gates
`release` on the `legal-release` environment. The operator's merge is the ship decision,
and green `Tests` after it release automatically. Held runs therefore warn instead of
failing, while a stale tag still fails `check_legal_reusable_tags_released.py` and a failed
release run fails `evaluate_last_release`.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

GITHUB_API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
WORKFLOW_FILE = "release-legal-review.yml"

# A run in one of these has been created and is not running. With no approval gate, a held
# run warns instead of failing; a stale tag behind it still fails the tag check.
_HELD_STATUSES = frozenset({"waiting", "queued", "pending", "action_required", "requested"})

# Threshold governs the warning; it never fails the check.
DEFAULT_THRESHOLD_HOURS = 24

_FAILED_CONCLUSIONS = frozenset({"failure", "timed_out", "startup_failure"})


def _parse_ts(value: str) -> datetime:
    """Parse a GitHub API timestamp into an aware UTC datetime."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def evaluate(runs, now: datetime, threshold_hours: float = DEFAULT_THRESHOLD_HOURS):
    """Pure decision step, so every failure mode is unit-testable without the API.

    `runs` is the API's run list (dicts with at least `id`, `status`, `created_at`). Returns
    (stuck, messages).

    An empty `runs` is an ERROR, never a pass. This check's whole input is the run list;
    finding none means the query broke, the workflow was renamed, or the token lost
    `actions: read` — not that the release path is healthy.
    """
    messages: list[str] = []

    if not runs:
        messages.append(
            f"::error::Found no `{WORKFLOW_FILE}` runs at all. This check reads the Actions "
            f"run list; no runs means the query, the workflow name, or the `actions: read` "
            f"permission changed — not that the release path is healthy. Fix or delete this "
            f"check deliberately."
        )
        return [], messages

    stuck = []
    held_below = []
    for run in runs:
        if run.get("status") not in _HELD_STATUSES:
            continue
        created = _parse_ts(run["created_at"])
        held_hours = (now - created).total_seconds() / 3600
        if held_hours < threshold_hours:
            held_below.append(run)
            messages.append(
                f"::notice::Release run {run['id']} is `{run['status']}`, held "
                f"{held_hours:.0f}h (since {run['created_at']}) — under the "
                f"{threshold_hours:.0f}h threshold. If a tag-staleness check failed in "
                f"this run, this is why: a held release moves no tags. "
                f"{run.get('html_url', '(no url)')}"
            )
            continue
        stuck.append(run)
        messages.append(
            f"::warning::Release run {run['id']} has been `{run['status']}` for "
            f"{held_hours:.0f}h (since {run['created_at']}). With no approval gate this "
            f"should not happen; a held release moves no tags, so check the runners and "
            f"the concurrency group, or cancel it: {run.get('html_url', '(no url)')}"
        )

    if len(stuck) + len(held_below) > 1:
        messages.append(
            f"::notice::{len(stuck) + len(held_below)} release runs are held at once. "
            f"They share one concurrency group, so the OLDEST holds the slot and the "
            f"others cannot proceed until it finishes; cancelling the stale ones clears it."
        )

    if not stuck and not held_below:
        messages.append(
            f"No `{WORKFLOW_FILE}` run is held at all ({len(runs)} run(s) checked). ✅"
        )
    elif not stuck:
        messages.append(
            f"No `{WORKFLOW_FILE}` run has been held longer than {threshold_hours:.0f}h, "
            f"but {len(held_below)} IS held and named above ({len(runs)} run(s) checked)."
        )
    return stuck, messages


def evaluate_last_release(runs):
    """Error messages if the newest completed release run failed, else [].

    Only `workflow_run` runs release; `schedule`/`workflow_dispatch` runs are this
    heartbeat. A newer success clears an older failure.
    """
    releases = [
        r for r in runs if r.get("event") == "workflow_run" and r.get("status") == "completed"
    ]
    if not releases:
        return []
    newest = max(releases, key=lambda r: _parse_ts(r["created_at"]))
    if newest.get("conclusion") not in _FAILED_CONCLUSIONS:
        return []
    return [
        f"::error::The newest release run {newest['id']} concluded "
        f"`{newest['conclusion']}` (created {newest['created_at']}). Read its log: "
        f"{newest.get('html_url', '(no url)')}"
    ]


def fetch_runs(repo: str, token: str, per_page: int = 50):
    """The most recent runs of this workflow. Raises rather than returning []."""
    url = (
        f"{GITHUB_API}/repos/{repo}/actions/workflows/{WORKFLOW_FILE}/runs"
        f"?per_page={per_page}"
    )
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response).get("workflow_runs", [])


def main() -> int:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    if not repo or not token:
        print(
            "::error::GITHUB_REPOSITORY and GITHUB_TOKEN are required. Without them this "
            "check cannot read the run list, and it must not pass on that basis.",
            file=sys.stderr,
        )
        return 1

    try:
        runs = fetch_runs(repo, token)
    except (urllib.error.URLError, ValueError, KeyError) as exc:
        # Deliberately not a pass. An unreachable API is an unknown, and this check exists
        # precisely because an unknown was being read as fine.
        print(f"::error::Could not read the {WORKFLOW_FILE} run list: {exc}", file=sys.stderr)
        return 1

    stuck, messages = evaluate(runs, datetime.now(timezone.utc))
    messages = messages + evaluate_last_release(runs)
    for message in messages:
        print(message)

    return 1 if any(m.startswith("::error::") for m in messages) else 0


if __name__ == "__main__":
    sys.exit(main())
