#!/usr/bin/env python3
"""Freshness Watch - read-only liveness check for renewal repos.

Why this exists: a repo can have Actions fully stopped while its output keeps
being updated by something else (an external host pushing with a PAT). The run
list then looks "stalled" while the service is fine, or worse: the external
pusher stops and nobody hears about it. Judging by run history alone misses
both cases.

Verdict per repo:
  LIVE      last schedule run within expected window
  FROZEN    no recent schedule run, but commits still fresh -> external pusher
  STALLED   no recent schedule run and commits stale -> nobody is running it
  NO-SCHED  repo declares a cron but has no event=schedule run on record

NO-SCHED is an alert, not a pass: a repo that declares cron and never ran it is
exactly the silent-failure shape this watch exists for. One caveat is reported
in the detail text: repos whose workflow runs `gh run delete` keep only the last
N runs, so an empty schedule history can also mean "records were destroyed",
not "it never ran". Check the workflow before concluding.

Read-only: GET requests only. Exit code 1 if any repo needs attention.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

OWNER = os.environ.get("WATCH_OWNER", "jardanlau2020")
REPOS = [r.strip() for r in os.environ.get("WATCH_REPOS", "freesub").split(",") if r.strip()]
FRESH_MAX_H = float(os.environ.get("FRESH_MAX_H", "24"))
SCHED_MAX_H = float(os.environ.get("SCHED_MAX_H", "36"))
TOKEN = os.environ.get("WATCH_TOKEN", "").strip()

API = "https://api.github.com"
SELF_DELETE_NOTE = "or the repo deletes its own run history (gh run delete) - check the workflow"


def get(path: str):
    req = urllib.request.Request(API + path)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "freshness-watch")
    if TOKEN:
        req.add_header("Authorization", "Bearer " + TOKEN)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8")), resp.status
    except urllib.error.HTTPError as e:
        # 403 + remaining=0 means OUR quota ran out, not that the repo is broken.
        # Reporting that as a repo error would be a false alarm of exactly the
        # kind this tool is meant to catch.
        if e.code == 403 and (e.headers.get("X-RateLimit-Remaining") == "0" or
                              "rate limit" in (e.read() or b"").decode("utf-8", "ignore").lower()):
            return None, 4030
        return None, e.code
    except Exception as e:  # noqa: BLE001 - report, never crash the whole run
        print(f"  ! request failed {path}: {e}")
        return None, -1


def parse_ts(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def hours_since(ts: datetime | None, now: datetime) -> float | None:
    return None if ts is None else round((now - ts).total_seconds() / 3600.0, 1)


def check(repo: str, now: datetime) -> dict:
    meta, code = get(f"/repos/{OWNER}/{repo}")
    if code == 4030:
        return {
            "repo": repo,
            "verdict": "RATE-LIMIT",
            "detail": "HTTP 403 quota exhausted for this runner - repo health UNKNOWN, set WATCH_TOKEN",
            "bad": True,
        }
    if meta is None:
        return {"repo": repo, "verdict": "ERROR", "detail": f"repo metadata HTTP {code}", "bad": True}

    # Server-side filter: ask for the newest schedule run directly instead of
    # scanning the last N runs. A busy repo (pushes/dispatches) can easily push
    # every schedule run out of a 30-item window and fake a FROZEN verdict.
    runs, rcode = get(f"/repos/{OWNER}/{repo}/actions/runs?event=schedule&per_page=1")
    last_sched = None
    last_sched_concl = "-"
    sched_total = 0
    if rcode == 200 and runs:
        sched_total = runs.get("total_count", 0)
        items = runs.get("workflow_runs") or []
        if items:
            last_sched = parse_ts(items[0].get("created_at"))
            last_sched_concl = items[0].get("conclusion") or "?"

    commits, ccode = get(f"/repos/{OWNER}/{repo}/commits?per_page=1")
    last_commit = None
    if commits:
        try:
            last_commit = parse_ts(commits[0]["commit"]["committer"]["date"])
        except (KeyError, IndexError, TypeError):
            last_commit = parse_ts(meta.get("pushed_at"))

    sched_age = hours_since(last_sched, now)
    commit_age = hours_since(last_commit, now)

    if rcode != 200:
        verdict, bad = "ERROR", True
        detail = f"runs API HTTP {rcode}"
    elif last_sched is None:
        verdict, bad = "NO-SCHED", True
        detail = f"cron declared but no event=schedule run on record (total={sched_total}); {SELF_DELETE_NOTE}"
    elif sched_age is not None and sched_age <= SCHED_MAX_H:
        verdict, bad = "LIVE", False
        detail = f"last schedule {sched_age}h ago ({last_sched_concl})"
    elif commit_age is not None and commit_age <= FRESH_MAX_H:
        verdict, bad = "FROZEN", True
        detail = f"schedule dead {sched_age}h, but commit {commit_age}h ago -> external pusher"
    else:
        verdict, bad = "STALLED", True
        detail = f"schedule dead {sched_age}h, commit {commit_age}h ago -> nothing is running it"

    return {
        "repo": repo,
        "verdict": verdict,
        "detail": detail,
        "sched_age": sched_age,
        "commit_age": commit_age,
        "sched_total": sched_total,
        "last_sched": last_sched.strftime("%Y-%m-%d %H:%MZ") if last_sched else "-",
        "last_commit": last_commit.strftime("%Y-%m-%d %H:%MZ") if last_commit else "-",
        "bad": bad,
    }


def main() -> int:
    now = datetime.now(timezone.utc)
    print(f"# Freshness Watch  (now {now.strftime('%Y-%m-%d %H:%M:%SZ')})")
    print(f"# thresholds: schedule_max={SCHED_MAX_H}h  commit_fresh_max={FRESH_MAX_H}h")
    if TOKEN:
        print("# auth: token")
    else:
        print("# auth: ANONYMOUS - 60 req/h per IP, shared hosted-runner IPs often exhaust it.")
        print("#       RATE-LIMIT rows below mean quota, NOT repo breakage. Set WATCH_TOKEN to fix.")
    print(f"# query: /actions/runs?event=schedule&per_page=1 (server-side filter)")
    print()

    rows = [check(repo, now) for repo in REPOS]

    print("| repo | verdict | sched_total | schedule | last schedule | last commit | detail |")
    print("|---|---|---|---|---|---|---|")
    for row in rows:
        if row["verdict"] in ("ERROR", "RATE-LIMIT"):
            print(f"| {row['repo']} | {row['verdict']} | - | - | - | - | {row['detail']} |")
            continue
        age_txt = "-" if row["sched_age"] is None else f"{row['sched_age']}h"
        print(
            f"| {row['repo']} | {row['verdict']} | {row['sched_total']} | {age_txt} ago | "
            f"{row['last_sched']} | {row['last_commit']} | {row['detail']} |"
        )

    print()
    print("bad flags: " + ", ".join(f"{r['repo']}={r['bad']}" for r in rows))

    bad = [r for r in rows if r["bad"]]
    print()
    if bad:
        print(f"RESULT: {len(bad)} repo(s) need attention: " + ", ".join(r["repo"] for r in bad))
        return 1
    print(f"RESULT: all {len(rows)} repo(s) healthy")
    return 0


if __name__ == "__main__":
    sys.exit(main())