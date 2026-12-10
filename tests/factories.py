"""Small hand-made GitHub API payloads for tests (only the fields we read)."""

from __future__ import annotations

from typing import Any

API = "https://api.github.com"
REPO = "o/r"


def pr(
    number: int,
    *,
    updated: str,
    merged: str | None,
    body: str | None = None,
    title: str | None = None,
    merge_sha: str | None = "default",
    commits: int = 1,
    additions: int = 10,
    deletions: int = 2,
    changed_files: int = 2,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "number": number,
        "title": title or f"PR {number}",
        "body": body,
        "html_url": f"https://github.com/{REPO}/pull/{number}",
        "updated_at": updated,
        "merged_at": merged,
        "commits": commits,
        "additions": additions,
        "deletions": deletions,
        "changed_files": changed_files,
    }
    if merge_sha is not None:
        payload["merge_commit_sha"] = f"merge{number}" if merge_sha == "default" else merge_sha
    return payload


def file(path: str, status: str = "modified", previous: str | None = None) -> dict[str, Any]:
    f: dict[str, Any] = {"filename": path, "status": status, "additions": 5, "deletions": 1}
    if previous:
        f["previous_filename"] = previous
    return f


def commit(sha: str, parents: list[str], message: str) -> dict[str, Any]:
    return {
        "sha": sha,
        "parents": [{"sha": p} for p in parents],
        "commit": {"message": message},
    }


def issue(number: int, *, is_pr: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "number": number,
        "title": f"Issue {number}",
        "body": f"Body of {number}",
        "html_url": f"https://github.com/{REPO}/issues/{number}",
    }
    if is_pr:
        data["pull_request"] = {"url": "x"}
    return data


GOOD_FILES = [
    file("packages/twenty-front/src/modules/foo/Foo.tsx"),
    file("packages/twenty-front/src/modules/foo/__tests__/Foo.test.tsx", "added"),
]
