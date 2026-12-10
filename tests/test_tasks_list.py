"""list_candidate_tasks against a small mocked GitHub."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date

import pytest
import respx
from pydantic import SecretStr

from harness_lab.github_client import GitHubClient
from harness_lab.models import RejectionReason
from harness_lab.tasks import list_candidate_tasks
from tests.conftest import FAKE_TOKEN
from tests.factories import API, GOOD_FILES, REPO, commit, file, pr

pytestmark = pytest.mark.anyio

SINCE = date(2026, 9, 1)
R = f"{API}/repos/{REPO}"

# Closed PRs, updated_at descending, one per rejection reason plus one candidate.
PULLS = [
    pr(101, updated="2026-11-20T10:00:00Z", merged=None, body="Fixes #1"),
    pr(102, updated="2026-11-19T10:00:00Z", merged="2026-11-19T09:00:00Z", body="Improves X"),
    pr(103, updated="2026-11-18T10:00:00Z", merged="2026-11-18T09:00:00Z", body="Fixes #3"),
    pr(104, updated="2026-11-17T10:00:00Z", merged="2026-11-17T09:00:00Z", body="closes #4"),
    pr(105, updated="2026-11-16T10:00:00Z", merged="2026-11-16T09:00:00Z", body="resolves #5"),
    pr(106, updated="2026-11-15T10:00:00Z", merged="2026-11-15T09:00:00Z", body="fix #6"),
    pr(107, updated="2026-11-14T10:00:00Z", merged="2026-11-14T09:00:00Z", body="Fixes #7"),
    pr(108, updated="2026-11-13T10:00:00Z", merged="2026-11-13T09:00:00Z", body="Closes o/r#8"),
    # merged before the window but updated inside it: skipped, not counted
    pr(109, updated="2026-09-05T10:00:00Z", merged="2026-08-20T09:00:00Z", body="Fixes #9"),
    pr(110, updated="2026-09-01T00:00:00Z", merged="2026-09-01T00:00:00Z", body="Fixes #10"),
    # updated before the window: iteration stops here
    pr(111, updated="2026-08-31T23:59:59Z", merged="2026-08-31T23:00:00Z", body="Fixes #11"),
]

FILES = {
    103: [*GOOD_FILES, file("packages/twenty-server/src/database/migrations/1-x.ts", "added")],
    104: [file("packages/twenty-front/src/a.ts")],
    105: [file("packages/twenty-front/src/a.ts"), file("e2e/flow.spec.ts", "added")],
    106: [file("packages/a/x.test.ts"), file("packages/b/y.test.ts")],
    107: GOOD_FILES,
    108: GOOD_FILES,
    110: [file("packages/twenty-server/src/x.ts"), file("packages/twenty-server/x.spec.ts")],
}

DETAILS = {
    107: pr(107, updated="", merged="2026-11-14T09:00:00Z", commits=3),
    108: pr(108, updated="", merged="2026-11-13T09:00:00Z", commits=4, additions=42),
    110: pr(110, updated="", merged="2026-09-01T00:00:00Z", commits=1),
}

COMMITS = {
    107: commit("merge107", ["pr-commit-2"], "Second step"),  # multi-commit rebase
    108: commit("merge108", ["base108"], "Fix things (#108)"),  # squash
    110: commit("merge110", ["base110"], "One commit"),  # single-commit rebase: kept
}


@pytest.fixture
async def gh(respx_mock: respx.MockRouter) -> AsyncIterator[GitHubClient]:
    respx_mock.get(f"{R}/pulls").respond(json=PULLS)
    for number, files in FILES.items():
        respx_mock.get(f"{R}/pulls/{number}/files").respond(json=files)
    for number, detail in DETAILS.items():
        respx_mock.get(f"{R}/pulls/{number}").respond(json=detail)
    for number, c in COMMITS.items():
        respx_mock.get(f"{R}/commits/merge{number}").respond(json=c)
    async with GitHubClient(SecretStr(FAKE_TOKEN)) as client:
        yield client


async def test_counts_every_rejection_reason(
    gh: GitHubClient, respx_mock: respx.MockRouter
) -> None:
    result = await list_candidate_tasks(gh, REPO, since=SINCE, limit=10, max_file_checks=200)

    assert [c.pr_number for c in result.candidates] == [108, 110]
    assert result.inspected == 9  # 101..108 and 110; 109 outside window; 111 stops
    assert result.stop_reason == "exhausted"
    assert result.rejections == {
        RejectionReason.NOT_MERGED: 1,
        RejectionReason.NO_CLOSING_REFERENCE: 1,
        RejectionReason.TOUCHES_MIGRATIONS: 1,
        RejectionReason.NO_TEST_FILES: 1,
        RejectionReason.TESTS_OUTSIDE_PACKAGES: 1,
        RejectionReason.TESTS_IN_MULTIPLE_PACKAGES: 1,
        RejectionReason.REBASE_MERGE: 1,
    }
    assert result.inspected == len(result.candidates) + sum(result.rejections.values())
    assert result.file_checks == 7  # 103..108 and 110; cheap rejections 101/102 are free
    assert result.max_file_checks == 200
    assert result.rejected_prs[RejectionReason.NOT_MERGED] == [101]
    assert result.rejected_prs[RejectionReason.REBASE_MERGE] == [107]
    assert all(
        len(result.rejected_prs[reason]) == count for reason, count in result.rejections.items()
    )

    first = result.candidates[0]
    assert first.linked_issues == [8]
    assert first.package == "twenty-front"
    assert first.test_files == ["packages/twenty-front/src/modules/foo/__tests__/Foo.test.tsx"]
    assert first.additions == 42
    assert first.changed_files == 2


async def test_cheap_rejections_make_no_extra_calls(
    gh: GitHubClient, respx_mock: respx.MockRouter
) -> None:
    # Any call for 101/102/109 files would hit an unmocked route and raise.
    await list_candidate_tasks(gh, REPO, since=SINCE, limit=10, max_file_checks=200)
    called = {str(call.request.url.path) for call in respx_mock.calls}
    for number in (101, 102, 109, 111):
        assert f"/repos/{REPO}/pulls/{number}/files" not in called
    # Commit lookups only for PRs that passed every file rule.
    commit_paths = {p for p in called if "/commits/" in p}
    assert commit_paths == {f"/repos/{REPO}/commits/merge{n}" for n in (107, 108, 110)}


async def test_stops_at_limit(gh: GitHubClient) -> None:
    result = await list_candidate_tasks(gh, REPO, since=SINCE, limit=1, max_file_checks=200)
    assert [c.pr_number for c in result.candidates] == [108]
    assert result.stop_reason == "limit_reached"
    assert result.inspected == 8
    assert result.file_checks == 6


async def test_cap_counts_only_prs_that_needed_the_files_call(
    gh: GitHubClient, respx_mock: respx.MockRouter
) -> None:
    result = await list_candidate_tasks(gh, REPO, since=SINCE, limit=10, max_file_checks=3)
    assert result.stop_reason == "file_check_cap"
    assert result.file_checks == 3  # 103, 104, 105
    assert result.inspected == 5  # plus the free rejections 101 and 102
    assert result.candidates == []
    assert sum(result.rejections.values()) == 5
    called = {str(call.request.url.path) for call in respx_mock.calls}
    assert f"/repos/{REPO}/pulls/106/files" not in called  # the PR that hit the cap


async def test_cheap_rejections_do_not_consume_the_cap(gh: GitHubClient) -> None:
    result = await list_candidate_tasks(gh, REPO, since=SINCE, limit=10, max_file_checks=1)
    assert result.file_checks == 1
    assert result.inspected == 3  # 101 and 102 (free) plus 103
    assert result.rejected_prs[RejectionReason.NOT_MERGED] == [101]
    assert result.rejected_prs[RejectionReason.NO_CLOSING_REFERENCE] == [102]


async def test_paginates_pull_list(respx_mock: respx.MockRouter) -> None:
    link = {"Link": f'<{R}/pulls?state=closed&page=2>; rel="next"'}
    route = respx_mock.get(f"{R}/pulls")
    route.side_effect = [
        respx.MockResponse(json=PULLS[:2], headers=link),
        respx.MockResponse(json=PULLS[10:]),
    ]
    async with GitHubClient(SecretStr(FAKE_TOKEN)) as gh:
        result = await list_candidate_tasks(gh, REPO, since=SINCE, limit=5, max_file_checks=200)
    assert route.call_count == 2
    assert result.inspected == 2
    assert result.file_checks == 0
    assert result.stop_reason == "exhausted"
