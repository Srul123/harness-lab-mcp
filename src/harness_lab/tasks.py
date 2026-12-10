"""Task discovery: which merged PRs make good experiment tasks, and their details.

The pure functions (`parse_closing_issues`, `is_test_file`, `evaluate_files`,
`looks_like_rebase_merge`) hold every selection rule and are unit-tested without
HTTP. The async functions only fetch data and apply them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote

from harness_lab.github_client import GitHubClient, GitHubNotFound
from harness_lab.models import (
    CandidateSearchResult,
    CandidateTask,
    ChangedFile,
    LinkedIssue,
    RejectionReason,
    TaskDetails,
)


class TaskError(Exception):
    """A PR cannot be used as a task (e.g. not merged). Message is safe to show."""


@dataclass(frozen=True)
class CandidateCriteria:
    """The single place to configure what counts as a test, a migration, etc."""

    test_suffixes: tuple[str, ...] = (".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx")
    test_dir_names: tuple[str, ...] = ("__tests__",)
    migration_dir_name: str = "migrations"
    packages_root: str = "packages"
    # File statuses (GitHub PR files API) that count as "adds or modifies a test".
    test_change_statuses: frozenset[str] = field(
        default_factory=lambda: frozenset({"added", "modified", "renamed", "changed"})
    )
    # Context files that distinguish config A from config B. Later: .claude/, skills dirs.
    context_file_paths: tuple[str, ...] = ("AGENTS.md", "CLAUDE.md")


DEFAULT_CRITERIA = CandidateCriteria()


# --- closing references --------------------------------------------------------

# GitHub's closing keywords: close/closes/closed, fix/fixes/fixed, resolve/resolves/resolved,
# optionally followed by a colon. References: #N, owner/repo#N, or a full issue URL.
_CLOSING_RE = re.compile(
    r"(?<![\w-])(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)(?::\s*|\s+)"
    r"(?:"
    r"https?://github\.com/(?P<url_repo>[\w.-]+/[\w.-]+)/issues/(?P<url_num>\d+)"
    r"|(?P<repo>[\w.-]+/[\w.-]+)?#(?P<num>\d+)"
    r")\b",
    re.IGNORECASE,
)


def parse_closing_issues(body: str | None, repo: str) -> list[int]:
    """Issue numbers in `repo` closed by keywords in a PR body, in order, de-duplicated.

    References to other repositories are ignored.
    """
    if not body:
        return []
    found: list[int] = []
    for match in _CLOSING_RE.finditer(body):
        ref_repo = match.group("url_repo") or match.group("repo")
        number = match.group("url_num") or match.group("num")
        if ref_repo is not None and ref_repo.lower() != repo.lower():
            continue
        value = int(number)
        if value not in found:
            found.append(value)
    return found


# --- file classification -------------------------------------------------------
# GitHub reports paths with forward slashes on every OS, so PurePosixPath is used
# here; local filesystem paths elsewhere use pathlib.Path.


def is_test_file(path: str, criteria: CandidateCriteria = DEFAULT_CRITERIA) -> bool:
    p = PurePosixPath(path)
    if p.name.endswith(criteria.test_suffixes):
        return True
    return any(part in criteria.test_dir_names for part in p.parts[:-1])


def package_of(path: str, criteria: CandidateCriteria = DEFAULT_CRITERIA) -> str | None:
    """`packages/<name>/...` -> `<name>`; anything else -> None."""
    parts = PurePosixPath(path).parts
    if len(parts) >= 3 and parts[0] == criteria.packages_root:
        return parts[1]
    return None


def touches_migrations(path: str, criteria: CandidateCriteria = DEFAULT_CRITERIA) -> bool:
    return criteria.migration_dir_name in PurePosixPath(path).parts[:-1]


@dataclass(frozen=True)
class FileEvaluation:
    reason: RejectionReason | None
    package: str | None
    test_files: list[str]


def evaluate_files(
    files: Sequence[Mapping[str, Any]], criteria: CandidateCriteria = DEFAULT_CRITERIA
) -> FileEvaluation:
    """Apply the file-based rules to a PR's changed files.

    Order (first failure wins): migrations, no tests, tests outside packages/,
    tests in more than one package.
    """
    for f in files:
        paths = [f["filename"], *([f["previous_filename"]] if f.get("previous_filename") else [])]
        if any(touches_migrations(p, criteria) for p in paths):
            return FileEvaluation(RejectionReason.TOUCHES_MIGRATIONS, None, [])

    tests = [
        f["filename"]
        for f in files
        if f.get("status") in criteria.test_change_statuses
        and is_test_file(f["filename"], criteria)
    ]
    if not tests:
        return FileEvaluation(RejectionReason.NO_TEST_FILES, None, [])

    packages = {package_of(t, criteria) for t in tests}
    if None in packages:
        return FileEvaluation(RejectionReason.TESTS_OUTSIDE_PACKAGES, None, tests)
    if len(packages) > 1:
        return FileEvaluation(RejectionReason.TESTS_IN_MULTIPLE_PACKAGES, None, tests)
    (package,) = packages
    return FileEvaluation(None, package, tests)


# --- merge strategy --------------------------------------------------------------


def looks_like_rebase_merge(
    pr_number: int, pr_commit_count: int, merge_commit: Mapping[str, Any]
) -> bool:
    """Heuristic for a multi-commit rebase merge.

    A rebase merge replays each PR commit onto the base; `merge_commit_sha` is the
    last replayed commit, so its first parent is another PR commit, not the base.
    Signals: the PR has >1 commit, the merge commit has a single parent, and its
    message lacks the "(#N)" suffix GitHub adds to squash-merge titles.
    A single-commit rebase is not flagged: its only commit is the whole PR, so its
    parent is the pre-fix base, exactly as for a squash merge.
    """
    parents = merge_commit.get("parents") or []
    if len(parents) != 1 or pr_commit_count <= 1:
        return False
    message = str((merge_commit.get("commit") or {}).get("message") or "")
    return f"(#{pr_number})" not in message


async def resolve_merge_commit_sha(gh: GitHubClient, repo: str, pr: Mapping[str, Any]) -> str:
    """The commit a merged PR landed as.

    Uses `merge_commit_sha` from the PR (present in API version 2022-11-28). API
    version 2026-03-10 removed that field, so fall back to the PR's "merged" issue
    event, whose `commit_id` is the same commit.
    """
    sha = pr.get("merge_commit_sha")
    if isinstance(sha, str) and sha:
        return sha
    number = pr["number"]
    async for event in gh.paginate(f"/repos/{repo}/issues/{number}/events"):
        if event.get("event") == "merged" and event.get("commit_id"):
            return str(event["commit_id"])
    raise TaskError(f"PR #{number}: could not determine the merge commit")


# --- list_candidate_tasks --------------------------------------------------------


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


async def list_candidate_tasks(
    gh: GitHubClient,
    repo: str,
    *,
    since: date,
    limit: int,
    max_file_checks: int,
    criteria: CandidateCriteria = DEFAULT_CRITERIA,
) -> CandidateSearchResult:
    """Find merged PRs (merged on/after `since`, UTC) that are suitable tasks.

    Walks closed PRs by `updated_at` descending and stops when `updated_at < since`
    (safe: a PR's updated_at is never before its merged_at). Closed PRs updated in
    the window count as inspected; merged PRs merged before `since` are outside the
    window and are skipped without counting. Rules run cheapest first, so file and
    commit lookups happen only for PRs that pass the cheaper checks.

    The cap `max_file_checks` bounds API cost: it counts only PRs that needed the
    per-PR files call. Cheap rejections (no API call) never consume it.
    """
    since_dt = datetime.combine(since, time.min, tzinfo=UTC)
    rejected: dict[RejectionReason, list[int]] = {reason: [] for reason in RejectionReason}
    candidates: list[CandidateTask] = []
    inspected = 0
    file_checks = 0
    stop_reason: str = "exhausted"

    pulls = gh.paginate(
        f"/repos/{repo}/pulls", {"state": "closed", "sort": "updated", "direction": "desc"}
    )
    async for pr in pulls:
        if _parse_ts(pr["updated_at"]) < since_dt:
            break
        merged_at = pr.get("merged_at")
        if merged_at and _parse_ts(merged_at) < since_dt:
            continue
        number = int(pr["number"])

        cheap = cheap_rejection(pr, repo)
        if cheap is not None:
            inspected += 1
            rejected[cheap].append(number)
            continue
        if file_checks >= max_file_checks:
            # This PR is not evaluated, so it is not counted as inspected.
            stop_reason = "file_check_cap"
            break
        inspected += 1
        file_checks += 1

        outcome = await _evaluate_pr_files_and_merge(gh, repo, pr, criteria)
        if isinstance(outcome, RejectionReason):
            rejected[outcome].append(number)
            continue
        candidates.append(outcome)
        if len(candidates) >= limit:
            stop_reason = "limit_reached"
            break

    return CandidateSearchResult.model_validate(
        {
            "repo": repo,
            "since": since,
            "limit": limit,
            "max_file_checks": max_file_checks,
            "inspected": inspected,
            "file_checks": file_checks,
            "candidates": candidates,
            "rejections": {reason: len(prs) for reason, prs in rejected.items()},
            "rejected_prs": rejected,
            "stop_reason": stop_reason,
        }
    )


def cheap_rejection(pr: Mapping[str, Any], repo: str) -> RejectionReason | None:
    """Rules that need only the PR list data (no API call)."""
    if not pr.get("merged_at"):
        return RejectionReason.NOT_MERGED
    if not parse_closing_issues(pr.get("body"), repo):
        return RejectionReason.NO_CLOSING_REFERENCE
    return None


async def _evaluate_pr_files_and_merge(
    gh: GitHubClient, repo: str, pr: Mapping[str, Any], criteria: CandidateCriteria
) -> RejectionReason | CandidateTask:
    """Rules that need API calls: the files call, then (for would-be candidates)
    the PR detail and merge commit. Assumes `cheap_rejection` passed."""
    number = int(pr["number"])
    issues = parse_closing_issues(pr.get("body"), repo)

    files = [f async for f in gh.paginate(f"/repos/{repo}/pulls/{number}/files")]
    evaluation = evaluate_files(files, criteria)
    if evaluation.reason is not None:
        return evaluation.reason
    assert evaluation.package is not None  # noqa: S101 - guaranteed by evaluate_files

    # Only would-be candidates pay for these two calls.
    detail = await gh.get_json(f"/repos/{repo}/pulls/{number}")
    merge_sha = await resolve_merge_commit_sha(gh, repo, detail)
    merge_commit = await gh.get_json(f"/repos/{repo}/commits/{merge_sha}")
    if looks_like_rebase_merge(number, int(detail.get("commits") or 0), merge_commit):
        return RejectionReason.REBASE_MERGE

    return CandidateTask(
        pr_number=number,
        title=str(pr.get("title") or ""),
        merged_at=_parse_ts(str(pr["merged_at"])),
        linked_issues=issues,
        package=evaluation.package,
        test_files=evaluation.test_files,
        changed_files=int(detail.get("changed_files") or len(files)),
        additions=int(detail.get("additions") or sum(int(f.get("additions", 0)) for f in files)),
        deletions=int(detail.get("deletions") or sum(int(f.get("deletions", 0)) for f in files)),
    )


# --- get_task_details --------------------------------------------------------------


async def get_task_details(
    gh: GitHubClient,
    repo: str,
    pr_number: int,
    criteria: CandidateCriteria = DEFAULT_CRITERIA,
) -> TaskDetails:
    """Everything needed to set up and grade one task."""
    pr = await gh.get_json(f"/repos/{repo}/pulls/{pr_number}")
    if not pr.get("merged_at"):
        raise TaskError(f"PR #{pr_number} is not merged")
    warnings: list[str] = []

    # Pre-fix commit = first parent of the commit the PR landed as.
    # - Squash merge: GitHub creates one new commit on the base branch whose only
    #   parent is the base tip at merge time, i.e. the code just before the fix.
    # - Merge commit: two parents; by git convention parents[0] is the base branch
    #   tip being merged into and parents[1] is the PR head. parents[0] is again the
    #   base just before the fix.
    # - Rebase merge (multi-commit): merge_commit_sha is the last replayed commit and
    #   parents[0] is another PR commit, so the result would be wrong. Such PRs are
    #   rejected by list_candidate_tasks and flagged with a warning here.
    merge_sha = await resolve_merge_commit_sha(gh, repo, pr)
    merge_commit = await gh.get_json(f"/repos/{repo}/commits/{merge_sha}")
    parents = merge_commit.get("parents") or []
    if not parents:
        raise TaskError(f"PR #{pr_number}: merge commit {merge_sha} has no parents")
    pre_fix_sha = str(parents[0]["sha"])
    if looks_like_rebase_merge(pr_number, int(pr.get("commits") or 0), merge_commit):
        warnings.append(
            "PR looks rebase-merged (several commits, single-parent merge commit without "
            f"'(#{pr_number})'): pre_fix_commit_sha may point inside the PR. Do not use as a task."
        )

    context_files = {
        path: await gh.exists(f"/repos/{repo}/contents/{quote(path)}", {"ref": pre_fix_sha})
        for path in criteria.context_file_paths
    }
    if not any(context_files.values()):
        warnings.append(
            f"None of {', '.join(criteria.context_file_paths)} exist at the pre-fix commit: "
            "this task cannot distinguish config A from config B."
        )

    linked: list[LinkedIssue] = []
    for number in parse_closing_issues(pr.get("body"), repo):
        try:
            issue = await gh.get_json(f"/repos/{repo}/issues/{number}")
        except GitHubNotFound:
            warnings.append(f"Linked issue #{number} was not found.")
            continue
        is_pr = "pull_request" in issue
        if is_pr:
            warnings.append(f"Linked #{number} is a pull request, not an issue.")
        linked.append(
            LinkedIssue(
                number=number,
                title=str(issue.get("title") or ""),
                body=issue.get("body"),
                url=str(issue.get("html_url") or ""),
                is_pull_request=is_pr,
            )
        )
    if not linked:
        warnings.append("No linked issue could be resolved.")

    test_files: list[ChangedFile] = []
    other_files: list[ChangedFile] = []
    async for f in gh.paginate(f"/repos/{repo}/pulls/{pr_number}/files"):
        changed = ChangedFile(
            path=f["filename"],
            status=str(f.get("status") or ""),
            additions=int(f.get("additions") or 0),
            deletions=int(f.get("deletions") or 0),
            previous_path=f.get("previous_filename"),
        )
        (test_files if is_test_file(changed.path, criteria) else other_files).append(changed)

    return TaskDetails(
        pr_number=pr_number,
        title=str(pr.get("title") or ""),
        body=pr.get("body"),
        url=str(pr.get("html_url") or ""),
        merged_at=_parse_ts(str(pr["merged_at"])),
        merge_commit_sha=merge_sha,
        pre_fix_commit_sha=pre_fix_sha,
        linked_issues=linked,
        test_files=test_files,
        other_files=other_files,
        context_files_at_pre_fix=context_files,
        warnings=warnings,
    )
