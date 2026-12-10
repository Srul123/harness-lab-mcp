"""The MCP server end to end (in-process client, mocked GitHub)."""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import respx
from mcp import Client
from pydantic import SecretStr

from harness_lab.github_client import GitHubClient
from harness_lab.server import create_server, main
from harness_lab.settings import Settings
from tests.conftest import FAKE_TOKEN
from tests.factories import API, GOOD_FILES, commit, issue, pr

pytestmark = pytest.mark.anyio

REPO = "o/r"
R = f"{API}/repos/{REPO}"


@pytest.fixture
def audit_dir(tmp_path: Path) -> Path:
    return tmp_path / "audit"


@pytest.fixture
def settings(audit_dir: Path) -> Settings:
    return Settings(
        _env_file=None,
        github_token=SecretStr(FAKE_TOKEN),
        target_repo=REPO,
        audit_log_dir=audit_dir,
        harness_run_id="run-42",
    )


@pytest.fixture
async def client(settings: Settings) -> AsyncIterator[Client]:
    async with (
        GitHubClient(settings.github_token) as gh,
        Client(create_server(settings, gh)) as c,
    ):
        yield c


def mock_github(router: respx.MockRouter) -> None:
    pulls = [
        pr(5, updated="2026-11-02T00:00:00Z", merged="2026-11-01T00:00:00Z", body="Fixes #9"),
        pr(4, updated="2026-11-01T00:00:00Z", merged=None, body="Fixes #8"),
        pr(3, updated="2026-08-01T00:00:00Z", merged="2026-08-01T00:00:00Z", body="Fixes #7"),
    ]
    router.get(f"{R}/pulls").respond(json=pulls)
    router.get(f"{R}/pulls/5").respond(json=pulls[0])
    router.get(f"{R}/pulls/5/files").respond(json=GOOD_FILES)
    router.get(f"{R}/commits/merge5").respond(json=commit("merge5", ["base5"], "Fix (#5)"))
    router.get(f"{R}/contents/AGENTS.md", params={"ref": "base5"}).respond(json={})
    router.get(f"{R}/contents/CLAUDE.md", params={"ref": "base5"}).respond(json={})
    router.get(f"{R}/issues/9").respond(json=issue(9))


async def test_lists_exactly_two_tools(client: Client) -> None:
    result = await client.list_tools()
    assert sorted(t.name for t in result.tools) == ["get_task_details", "list_candidate_tasks"]
    by_name = {t.name: t for t in result.tools}
    assert by_name["list_candidate_tasks"].input_schema["required"] == ["since"]
    assert by_name["get_task_details"].input_schema["required"] == ["pr_number"]
    assert all(t.output_schema for t in result.tools)


async def test_list_candidate_tasks_returns_structured_result(
    client: Client, respx_mock: respx.MockRouter, audit_dir: Path
) -> None:
    mock_github(respx_mock)
    result = await client.call_tool("list_candidate_tasks", {"since": "2026-09-01", "limit": 5})
    assert not result.is_error
    data: dict[str, Any] = result.structured_content or {}
    assert [c["pr_number"] for c in data["candidates"]] == [5]
    assert data["inspected"] == 2
    assert data["rejections"]["not_merged"] == 1
    assert data["stop_reason"] == "exhausted"


async def test_get_task_details_returns_structured_result(
    client: Client, respx_mock: respx.MockRouter
) -> None:
    mock_github(respx_mock)
    result = await client.call_tool("get_task_details", {"pr_number": 5})
    assert not result.is_error
    data: dict[str, Any] = result.structured_content or {}
    assert data["pre_fix_commit_sha"] == "base5"
    assert data["context_files_at_pre_fix"] == {"AGENTS.md": True, "CLAUDE.md": True}


async def test_rate_limit_is_reported_to_client(
    client: Client, respx_mock: respx.MockRouter, audit_dir: Path
) -> None:
    respx_mock.get(f"{R}/pulls/5").respond(
        403,
        json={"message": "API rate limit exceeded"},
        headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 300)},
    )
    result = await client.call_tool("get_task_details", {"pr_number": 5})
    assert result.is_error
    text = result.content[0].text  # type: ignore[union-attr]
    assert "rate limit exceeded" in text
    assert "resets at" in text


async def test_bad_input_is_reported_and_audited(client: Client, audit_dir: Path) -> None:
    result = await client.call_tool("list_candidate_tasks", {"since": "last tuesday"})
    assert result.is_error
    assert "ISO date" in result.content[0].text  # type: ignore[union-attr]

    result = await client.call_tool("list_candidate_tasks", {"since": "2026-09-01", "limit": 0})
    assert result.is_error

    log = next(audit_dir.glob("audit-*.jsonl")).read_text(encoding="utf-8")
    assert log.count('"status": "error"') == 2
    assert '"error_type": "InputError"' in log


async def test_audit_log_has_entries_and_no_token(
    client: Client, respx_mock: respx.MockRouter, audit_dir: Path
) -> None:
    mock_github(respx_mock)
    await client.call_tool("list_candidate_tasks", {"since": "2026-09-01"})
    await client.call_tool("get_task_details", {"pr_number": 5})
    await client.call_tool("get_task_details", {"pr_number": 999})  # unmocked -> error

    lines = [
        line
        for f in audit_dir.glob("audit-*.jsonl")
        for line in f.read_text(encoding="utf-8").splitlines()
    ]
    assert len(lines) == 3
    assert all('"run_id": "run-42"' in line for line in lines)
    for f in audit_dir.rglob("*"):
        if f.is_file():
            assert FAKE_TOKEN not in f.read_text(encoding="utf-8")


def test_main_without_token_exits_cleanly(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert err == "harness-lab-mcp: configuration error: GITHUB_TOKEN: Field required\n"


def test_process_without_token_has_no_traceback(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "harness_lab.server"],
        cwd=tmp_path,
        env={"SYSTEMROOT": "C:\\Windows", "PATH": ""} if sys.platform == "win32" else {},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 2
    assert "Traceback" not in proc.stderr
    assert "GITHUB_TOKEN: Field required" in proc.stderr
    assert proc.stdout == ""
