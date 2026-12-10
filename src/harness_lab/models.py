"""Typed results returned by the MCP tools (and reused by later stages)."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class RejectionReason(StrEnum):
    """Why an inspected PR is not a candidate task. Checked in this order."""

    NOT_MERGED = "not_merged"
    NO_CLOSING_REFERENCE = "no_closing_reference"
    TOUCHES_MIGRATIONS = "touches_migrations"
    NO_TEST_FILES = "no_test_files"
    TESTS_OUTSIDE_PACKAGES = "tests_outside_packages"
    TESTS_IN_MULTIPLE_PACKAGES = "tests_in_multiple_packages"
    REBASE_MERGE = "rebase_merge"


class CandidateTask(BaseModel):
    pr_number: int
    title: str
    merged_at: datetime
    linked_issues: list[int]
    package: str = Field(description="packages/<name> that contains all changed test files")
    test_files: list[str]
    changed_files: int
    additions: int
    deletions: int


class CandidateSearchResult(BaseModel):
    repo: str
    since: date
    limit: int
    max_file_checks: int = Field(description="Cap on PRs that needed the per-PR files call")
    inspected: int = Field(
        description="PRs in the time window that were evaluated (= candidates + rejections)"
    )
    file_checks: int = Field(description="PRs that needed the files call (cap usage)")
    candidates: list[CandidateTask]
    rejections: dict[RejectionReason, int] = Field(
        description="Count per rejection reason (every reason present, zeros included)"
    )
    rejected_prs: dict[RejectionReason, list[int]] = Field(
        description="PR numbers per rejection reason, in inspection order (for auditing)"
    )
    stop_reason: Literal["limit_reached", "file_check_cap", "exhausted"]


class ChangedFile(BaseModel):
    path: str
    status: str
    additions: int
    deletions: int
    previous_path: str | None = None


class LinkedIssue(BaseModel):
    number: int
    title: str
    body: str | None
    url: str
    is_pull_request: bool = False


class TaskDetails(BaseModel):
    pr_number: int
    title: str
    body: str | None
    url: str
    merged_at: datetime
    merge_commit_sha: str
    pre_fix_commit_sha: str = Field(description="First parent of the merge commit")
    linked_issues: list[LinkedIssue]
    test_files: list[ChangedFile]
    other_files: list[ChangedFile]
    context_files_at_pre_fix: dict[str, bool] = Field(
        description="Whether each configured context file exists at the pre-fix commit"
    )
    warnings: list[str]
