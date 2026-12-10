"""get_task_details: pre-fix commit resolution, context files, issues, files."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import respx
from pydantic import SecretStr

from harness_lab.github_client import GitHubClient
from harness_lab.tasks import TaskError, get_task_details
from tests.conftest import FAKE_TOKEN
from tests.factories import API, GOOD_FILES, REPO, commit, issue, pr

pytestmark = pytest.mark.anyio

R = f"{API}/repos/{REPO}"
N = 200


@pytest.fixture
async def gh() -> AsyncIterator[GitHubClient]:
    async with GitHubClient(SecretStr(FAKE_TOKEN)) as client:
        yield client


def mock_task(
    router: respx.MockRouter,
    *,
    merge_commit: dict[str, Any],
    commits: int = 2,
    context: dict[str, bool] | None = None,
    body: str = "Fixes #7 and closes #8",
    merge_sha: str | None = "merge200",
) -> None:
    pre_fix = merge_commit["parents"][0]["sha"]
    router.get(f"{R}/pulls/{N}").respond(
        json=pr(N, updated="", merged="2026-11-01T00:00:00Z", body=body, commits=commits,
                merge_sha=merge_sha)
    )  # fmt: skip
    router.get(f"{R}/commits/merge200").respond(json=merge_commit)
    for path, exists in (context or {"AGENTS.md": True, "CLAUDE.md": True}).items():
        router.get(f"{R}/contents/{path}", params={"ref": pre_fix}).respond(
            200 if exists else 404, json={"type": "file"} if exists else {"message": "Not Found"}
        )
    router.get(f"{R}/issues/7").respond(json=issue(7))
    router.get(f"{R}/issues/8").respond(404, json={"message": "Not Found"})
    router.get(f"{R}/pulls/{N}/files").respond(json=GOOD_FILES)


async def test_squash_merge_pre_fix_is_only_parent(
    gh: GitHubClient, respx_mock: respx.MockRouter
) -> None:
    mock_task(respx_mock, merge_commit=commit("merge200", ["base-sha"], "Fix (#200)"))
    details = await get_task_details(gh, REPO, N)

    assert details.merge_commit_sha == "merge200"
    assert details.pre_fix_commit_sha == "base-sha"
    assert details.url == f"https://github.com/{REPO}/pull/{N}"
    assert details.context_files_at_pre_fix == {"AGENTS.md": True, "CLAUDE.md": True}
    assert [i.number for i in details.linked_issues] == [7]
    assert details.linked_issues[0].title == "Issue 7"
    assert "Linked issue #8 was not found." in details.warnings
    assert [f.path for f in details.test_files] == [
        "packages/twenty-front/src/modules/foo/__tests__/Foo.test.tsx"
    ]
    assert [f.path for f in details.other_files] == [
        "packages/twenty-front/src/modules/foo/Foo.tsx"
    ]
    assert not any("rebase" in w for w in details.warnings)


async def test_merge_commit_pre_fix_is_first_parent(
    gh: GitHubClient, respx_mock: respx.MockRouter
) -> None:
    mock_task(
        respx_mock,
        merge_commit=commit("merge200", ["base-sha", "pr-head"], "Merge pull request #200"),
    )
    details = await get_task_details(gh, REPO, N)
    assert details.pre_fix_commit_sha == "base-sha"


async def test_rebase_merge_warning(gh: GitHubClient, respx_mock: respx.MockRouter) -> None:
    mock_task(respx_mock, merge_commit=commit("merge200", ["pr-commit-1"], "Step 2"), commits=2)
    details = await get_task_details(gh, REPO, N)
    assert any("rebase-merged" in w for w in details.warnings)


async def test_context_files_partially_present(
    gh: GitHubClient, respx_mock: respx.MockRouter
) -> None:
    mock_task(
        respx_mock,
        merge_commit=commit("merge200", ["base-sha"], "Fix (#200)"),
        context={"AGENTS.md": True, "CLAUDE.md": False},
    )
    details = await get_task_details(gh, REPO, N)
    assert details.context_files_at_pre_fix == {"AGENTS.md": True, "CLAUDE.md": False}
    assert not any("cannot distinguish" in w for w in details.warnings)


async def test_no_context_files_warns(gh: GitHubClient, respx_mock: respx.MockRouter) -> None:
    mock_task(
        respx_mock,
        merge_commit=commit("merge200", ["base-sha"], "Fix (#200)"),
        context={"AGENTS.md": False, "CLAUDE.md": False},
    )
    details = await get_task_details(gh, REPO, N)
    assert details.context_files_at_pre_fix == {"AGENTS.md": False, "CLAUDE.md": False}
    assert any("cannot distinguish config A from config B" in w for w in details.warnings)


async def test_falls_back_to_merged_event_without_merge_commit_sha(
    gh: GitHubClient, respx_mock: respx.MockRouter
) -> None:
    mock_task(
        respx_mock, merge_commit=commit("merge200", ["base-sha"], "Fix (#200)"), merge_sha=None
    )
    respx_mock.get(f"{R}/issues/{N}/events").respond(
        json=[{"event": "labeled"}, {"event": "merged", "commit_id": "merge200"}]
    )
    details = await get_task_details(gh, REPO, N)
    assert details.merge_commit_sha == "merge200"
    assert details.pre_fix_commit_sha == "base-sha"


async def test_unmerged_pr_is_an_error(gh: GitHubClient, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(f"{R}/pulls/{N}").respond(json=pr(N, updated="", merged=None))
    with pytest.raises(TaskError, match="not merged"):
        await get_task_details(gh, REPO, N)
