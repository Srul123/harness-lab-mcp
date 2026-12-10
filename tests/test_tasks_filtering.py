"""Pure selection rules, no HTTP."""

from __future__ import annotations

import pytest

from harness_lab.models import RejectionReason
from harness_lab.tasks import (
    CandidateCriteria,
    evaluate_files,
    is_test_file,
    looks_like_rebase_merge,
    package_of,
    parse_closing_issues,
)
from tests.factories import GOOD_FILES, commit, file

REPO = "twentyhq/twenty"

# --- closing references ------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("Closes #12", [12]),
        ("closes #12", [12]),
        ("CLOSED #12", [12]),
        ("close #12", [12]),
        ("Fix #3", [3]),
        ("fixes #3", [3]),
        ("Fixed #3", [3]),
        ("resolve #4", [4]),
        ("Resolves #4", [4]),
        ("resolved #4", [4]),
        ("Fixes: #5", [5]),
        ("fixes:#5", [5]),
        ("- Fixes twentyhq/twenty#6", [6]),
        ("Closes https://github.com/twentyhq/twenty/issues/7", [7]),
        ("Fixes #1, fixes #2 and resolves #1", [1, 2]),
        ("Closes TwentyHQ/Twenty#8", [8]),
    ],
)
def test_closing_keywords(body: str, expected: list[int]) -> None:
    assert parse_closing_issues(body, REPO) == expected


@pytest.mark.parametrize(
    "body",
    [
        None,
        "",
        "Related to #12",
        "See #12",
        "prefixed #12",  # 'fixed' inside a word
        "Fixes other/repo#12",  # another repository
        "Closes https://github.com/other/repo/issues/9",
        "Closes https://github.com/twentyhq/twenty/pull/9",  # a PR URL, not an issue
        "Fixes #12abc",
        "Fixes the bug in #12",  # keyword not directly followed by a reference
    ],
)
def test_not_closing_references(body: str | None) -> None:
    assert parse_closing_issues(body, REPO) == []


# --- file classification --------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "packages/a/src/x.test.ts",
        "packages/a/src/x.test.tsx",
        "packages/a/src/x.spec.ts",
        "packages/a/src/x.spec.tsx",
        "packages/a/src/__tests__/helper.ts",
        "packages/a/__tests__/deep/util.ts",
    ],
)
def test_is_test_file(path: str) -> None:
    assert is_test_file(path)


@pytest.mark.parametrize(
    "path",
    [
        "packages/a/src/x.ts",
        "packages/a/src/test-utils.ts",
        "packages/a/src/x.test.js",
        "packages/a/src/__tests__.ts",  # a file named like the dir
        "packages/a/src/x.stories.tsx",
    ],
)
def test_is_not_test_file(path: str) -> None:
    assert not is_test_file(path)


def test_test_patterns_are_configurable() -> None:
    criteria = CandidateCriteria(test_suffixes=(".e2e.ts",), test_dir_names=())
    assert is_test_file("packages/a/x.e2e.ts", criteria)
    assert not is_test_file("packages/a/x.test.ts", criteria)


def test_package_of() -> None:
    assert package_of("packages/twenty-front/src/a.ts") == "twenty-front"
    assert package_of("packages/twenty-front") is None
    assert package_of("tools/x/a.ts") is None


# --- evaluate_files: one fixture per rejection reason ----------------------------


def test_good_files_pass() -> None:
    result = evaluate_files(GOOD_FILES)
    assert result.reason is None
    assert result.package == "twenty-front"
    assert result.test_files == ["packages/twenty-front/src/modules/foo/__tests__/Foo.test.tsx"]


@pytest.mark.parametrize(
    "migration_path",
    [
        "packages/twenty-server/src/database/typeorm/core/migrations/1700-add.ts",
        "migrations/001.sql",
    ],
)
def test_touches_migrations(migration_path: str) -> None:
    result = evaluate_files([*GOOD_FILES, file(migration_path, "added")])
    assert result.reason is RejectionReason.TOUCHES_MIGRATIONS


def test_renamed_out_of_migrations_still_counts() -> None:
    renamed = file("packages/s/src/old.ts", "renamed", previous="packages/s/migrations/old.ts")
    assert evaluate_files([*GOOD_FILES, renamed]).reason is RejectionReason.TOUCHES_MIGRATIONS


def test_migration_named_file_is_not_a_migration_dir() -> None:
    assert evaluate_files([*GOOD_FILES, file("packages/s/src/migrations.ts")]).reason is None


def test_no_test_files() -> None:
    result = evaluate_files([file("packages/a/src/x.ts"), file("packages/a/src/y.ts")])
    assert result.reason is RejectionReason.NO_TEST_FILES


def test_removed_tests_do_not_count() -> None:
    result = evaluate_files([file("packages/a/src/x.ts"), file("packages/a/x.test.ts", "removed")])
    assert result.reason is RejectionReason.NO_TEST_FILES


def test_tests_outside_packages() -> None:
    result = evaluate_files([file("packages/a/src/x.ts"), file("e2e/flow.spec.ts", "added")])
    assert result.reason is RejectionReason.TESTS_OUTSIDE_PACKAGES


def test_tests_in_multiple_packages() -> None:
    result = evaluate_files([file("packages/a/x.test.ts"), file("packages/b/y.test.ts")])
    assert result.reason is RejectionReason.TESTS_IN_MULTIPLE_PACKAGES


def test_non_test_files_may_span_packages() -> None:
    files = [file("packages/a/x.test.ts"), file("packages/a/x.ts"), file("packages/b/shared.ts")]
    assert evaluate_files(files).reason is None


def test_migration_rule_wins_over_test_rules() -> None:
    files = [file("packages/a/migrations/1.ts"), file("packages/b/src/x.ts")]
    assert evaluate_files(files).reason is RejectionReason.TOUCHES_MIGRATIONS


# --- rebase-merge heuristic ------------------------------------------------------------


def test_squash_merge_is_not_rebase() -> None:
    squash = commit("m", ["base"], "Fix the thing (#42)\n\n* wip\n* more")
    assert not looks_like_rebase_merge(42, 5, squash)


def test_merge_commit_is_not_rebase() -> None:
    merge = commit("m", ["base", "head"], "Merge pull request #42 from x/y")
    assert not looks_like_rebase_merge(42, 5, merge)


def test_single_commit_rebase_is_kept() -> None:
    single = commit("m", ["base"], "Fix the thing")
    assert not looks_like_rebase_merge(42, 1, single)


def test_multi_commit_rebase_is_detected() -> None:
    last_replayed = commit("m", ["prev-pr-commit"], "Second step of the fix")
    assert looks_like_rebase_merge(42, 3, last_replayed)
