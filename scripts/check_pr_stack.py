"""Fail when an open pull request carries another open pull request's commits without being stacked on it.

The mistake this catches: a branch built on top of another PR's branch but opened against main. Its diff then repeats
the lower PR's changes, the two can be merged in either order, and a reviewer approves the same code twice.

Rule, per pull request P with base B: for every other open pull request Q whose head commit is an ancestor of P's head,
Q's head must also be reachable from B (P targets Q's branch or a branch stacked above it). Otherwise P is mis-stacked.
A base that has moved since P was branched (B's tip is not an ancestor of P's head) is reported as a warning: P needs
updating from its base, but its diff is still its own.

The rule is also checked the other way: an open PR that contains P's commits but is not stacked on P is reported on P
as a warning. That catches the upper PR being opened first, when its own check had no lower PR to compare against. It
is a warning because the mistake is in the other PR, and that PR fails when it next runs.

If the lower PR gets a new commit after the upper one was branched, neither head contains the other. Commits that both
PRs would show in their diffs are then reported as a warning: history alone does not say which PR is the upper one.

Usage:
    python scripts/check_pr_stack.py            # every open PR (a local audit)
    python scripts/check_pr_stack.py --pr 31    # one PR (what CI runs)
Needs `gh` (authenticated) and the PR heads fetched: refs/remotes/origin/<branch> for bases, and each PR's head commit
(CI fetches refs/pull/*/head).
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import subprocess
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class PullRequest:
    number: int
    head_ref: str
    head_sha: str
    base_ref: str


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False)


def is_ancestor(ancestor: str, descendant: str) -> bool:
    """True when `ancestor` is reachable from `descendant`. Raises when either commit is not available locally."""
    result = _git("merge-base", "--is-ancestor", ancestor, descendant)
    if result.returncode not in (0, 1):
        raise RuntimeError(
            f"git cannot compare {ancestor} and {descendant}: {result.stderr.strip()}"
        )
    return result.returncode == 0


def base_sha(pr: PullRequest) -> str:
    result = _git(
        "rev-parse", "--verify", f"refs/remotes/origin/{pr.base_ref}^{{commit}}"
    )
    if result.returncode != 0:
        raise RuntimeError(f"base branch {pr.base_ref} of #{pr.number} is not fetched")
    return result.stdout.strip()


def commits_not_in(head: str, excluded: tuple[str, ...]) -> frozenset[str]:
    """Commits reachable from `head` but from none of `excluded`."""
    result = _git("rev-list", head, "--not", *excluded)
    if result.returncode != 0:
        raise RuntimeError(
            f"git cannot list the commits of {head}: {result.stderr.strip()}"
        )
    return frozenset(result.stdout.split())


@functools.cache
def off_main(head: str) -> tuple[frozenset[str], tuple[str, ...]]:
    """(commits of `head` that are not on main, the refs that exclude main). Cached: a full audit asks per pair."""
    main_ref = "refs/remotes/origin/main"
    on_main = (
        (main_ref,)
        if _git("rev-parse", "--verify", "-q", main_ref).returncode == 0
        else ()
    )
    return commits_not_in(head, on_main), on_main


def shared_commits(a: PullRequest, b: PullRequest) -> int:
    """Commits that appear in both PRs' diffs: in both heads, in neither base, and not already on main."""
    (first, on_main), (second, _) = off_main(a.head_sha), off_main(b.head_sha)
    if not first & second:  # most pairs: nothing to share, and no more git calls
        return 0
    own_a = commits_not_in(a.head_sha, (base_sha(a), *on_main))
    own_b = commits_not_in(b.head_sha, (base_sha(b), *on_main))
    return len(own_a & own_b)


def open_pull_requests(repo: str | None) -> list[PullRequest]:
    cmd = [
        "gh",
        "pr",
        "list",
        "--state",
        "open",
        "--limit",
        "500",
        "--json",
        "number,headRefName,headRefOid,baseRefName",
    ]
    if repo:
        cmd += ["-R", repo]
    # Fails closed: without the list nothing was checked. gh's stderr says why (auth, rate limit, outage).
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"gh pr list failed: {result.stderr.strip()}")
    return [
        PullRequest(p["number"], p["headRefName"], p["headRefOid"], p["baseRefName"])
        for p in json.loads(result.stdout)
    ]


def mis_stacked(upper: PullRequest, lower: PullRequest) -> bool:
    """True when `upper` contains `lower`'s head commit but its base does not: upper's diff repeats lower's."""
    return is_ancestor(lower.head_sha, upper.head_sha) and not is_ancestor(
        lower.head_sha, base_sha(upper)
    )


def check(pr: PullRequest, others: list[PullRequest]) -> tuple[list[str], list[str]]:
    """(errors, warnings) for one pull request."""
    errors: list[str] = []
    warnings: list[str] = []
    base = base_sha(pr)
    for q in others:
        if q.number == pr.number or q.head_sha == pr.head_sha:
            continue
        if mis_stacked(pr, q):
            errors.append(
                f"#{pr.number} ({pr.head_ref} -> {pr.base_ref}) contains the commits of open #{q.number} ({q.head_ref}); "
                f"target {q.head_ref} (or a branch stacked on it) instead of {pr.base_ref}"
            )
        elif mis_stacked(q, pr):
            warnings.append(
                f"open #{q.number} ({q.head_ref} -> {q.base_ref}) contains this PR's commits but is not stacked on it; "
                f"#{q.number} should target {pr.head_ref}"
            )
        elif count := shared_commits(pr, q):
            warnings.append(
                f"#{pr.number} and open #{q.number} ({q.head_ref}) share {count} commit(s) that neither base has; "
                f"if one was built on the other, stack it on that branch"
            )
    if not is_ancestor(base, pr.head_sha):
        warnings.append(
            f"#{pr.number}: base {pr.base_ref} has moved on since this branch was cut; update it from {pr.base_ref}"
        )
    return errors, warnings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--pr", type=int, help="check only this pull request (default: every open one)"
    )
    parser.add_argument("--repo", help="owner/name, when not the current repository")
    args = parser.parse_args()

    prs = open_pull_requests(args.repo)
    targets = [p for p in prs if args.pr is None or p.number == args.pr]
    if args.pr is not None and not targets:
        print(f"#{args.pr} is not an open pull request; nothing to check")
        return 0
    errors: list[str] = []
    warnings_seen: list[str] = []
    for pr in targets:
        found, warned = check(pr, prs)
        errors += found
        for w in warned:
            print(f"warning: {w}")
        warnings_seen += warned
    for e in errors:
        print(f"error: {e}")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # Annotations put the finding on the PR's checks summary, not only in the job log.
        for w in warnings_seen:
            print(f"::warning title=PR stack::{w}")
        for e in errors:
            print(f"::error title=PR stack::{e}")
    if not errors:
        print(
            f"stack ok: {len(targets)} pull request(s) checked against {len(prs)} open"
        )
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
