"""scripts/check_pr_stack.py against a throwaway git repository (no GitHub, no network)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts.check_pr_stack import PullRequest, check, off_main, open_pull_requests


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path

    def git(self, *args: str) -> str:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        cmd = ["git", *identity, *args]
        out = subprocess.run(
            cmd, cwd=self.path, capture_output=True, text=True, check=True
        )
        return out.stdout.strip()

    def commit(self, branch: str, message: str, start: str | None = None) -> str:
        if start:
            self.git("checkout", "-q", "-b", branch, start)
        else:
            self.git("checkout", "-q", branch)
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def pr(self, number: int, head: str, base: str) -> PullRequest:
        self.git("update-ref", f"refs/remotes/origin/{base}", base)
        return PullRequest(number, head, self.git("rev-parse", head), base)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    off_main.cache_clear()  # keyed on commit ids, which two throwaway repos could repeat
    r = Repo(tmp_path)
    r.git("init", "-q", "-b", "main")
    r.git("commit", "-q", "--allow-empty", "-m", "root")
    monkeypatch.chdir(tmp_path)
    return r


def test_upper_pr_aimed_at_main_fails_and_stacked_one_passes(repo: Repo) -> None:
    repo.commit("lower", "lower", "main")
    repo.commit("upper", "upper", "lower")
    lower, wrong = repo.pr(1, "lower", "main"), repo.pr(2, "upper", "main")
    errors, _ = check(wrong, [lower, wrong])
    assert len(errors) == 1 and "target lower" in errors[0]
    right = repo.pr(2, "upper", "lower")
    assert check(right, [lower, right]) == ([], [])


def test_lower_pr_updated_after_upper_was_cut_is_still_reported(repo: Repo) -> None:
    repo.commit("lower", "lower", "main")
    repo.commit("upper", "upper", "lower")
    repo.commit("lower", "review fix")
    lower, upper = repo.pr(1, "lower", "main"), repo.pr(2, "upper", "main")
    for pr in (lower, upper):
        errors, warnings = check(pr, [lower, upper])
        assert errors == []
        assert len(warnings) == 1 and "share 1 commit" in warnings[0]


def test_stacked_pr_behind_its_base_shares_nothing(repo: Repo) -> None:
    repo.commit("lower", "lower", "main")
    repo.commit("upper", "upper", "lower")
    repo.commit("lower", "review fix")
    lower, upper = repo.pr(1, "lower", "main"), repo.pr(2, "upper", "lower")
    errors, warnings = check(upper, [lower, upper])
    assert errors == []
    assert len(warnings) == 1 and "has moved on" in warnings[0]


def test_commits_from_main_are_not_counted_as_shared(repo: Repo) -> None:
    repo.git("branch", "old-base")
    repo.commit("main", "landed")
    repo.git("update-ref", "refs/remotes/origin/main", "main")
    repo.commit("a", "a", "main")
    repo.commit("b", "b", "main")
    a, b = repo.pr(1, "a", "old-base"), repo.pr(2, "b", "old-base")
    assert check(a, [a, b]) == ([], [])


def test_gh_failure_fails_closed_and_shows_why(monkeypatch: pytest.MonkeyPatch) -> None:
    failed = subprocess.CompletedProcess(
        [], 1, stdout="", stderr="API rate limit exceeded"
    )
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: failed)
    with pytest.raises(RuntimeError, match="API rate limit exceeded"):
        open_pull_requests(None)
