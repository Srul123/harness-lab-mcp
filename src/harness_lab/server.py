"""MCP server: tool registration and the stdio entry point.

Every tool is registered as `expose_errors(audited(log)(impl))`:
- `audited` records the call (with the original error type) in the audit log;
- `expose_errors` turns expected failures (GitHub errors, unusable tasks, bad
  input) into `ToolError`, whose message MCPServer forwards to the client.
  Anything else reaches the client only as a generic "Error executing tool".
"""

from __future__ import annotations

import functools
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from harness_lab import tasks
from harness_lab.audit import AuditLog, audited
from harness_lab.github_client import GitHubClient, GitHubError
from harness_lab.models import CandidateSearchResult, TaskDetails
from harness_lab.settings import Settings, SettingsError, load_settings

SERVER_NAME = "harness-lab"
MAX_LIMIT = 100

INSTRUCTIONS = (
    "Measuring instrument for a context-engineering experiment on twentyhq/twenty. "
    "Read-only: finds already-fixed issues usable as tasks and describes them. "
    "Validate every task with get_task_details before use."
)


class InputError(ValueError):
    """Invalid tool input. Shown to the client."""


def expose_errors[**P, R](fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Map expected failures to ToolError so the client sees a useful message."""

    @functools.wraps(fn)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await fn(*args, **kwargs)
        except (GitHubError, tasks.TaskError, InputError) as exc:
            raise ToolError(str(exc)) from exc

    return wrapper


def parse_since(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        raise InputError(f"since must be an ISO date like 2026-09-01, got {value!r}") from None


def create_server(settings: Settings, gh: GitHubClient | None = None) -> MCPServer[Any]:
    """Build the server. Pass `gh` to inject a client (tests); it is then not closed here."""
    owns_client = gh is None
    client = gh or GitHubClient(settings.github_token, timeout=settings.github_timeout_s)
    log = AuditLog(
        settings.audit_log_dir,
        secrets=[settings.github_token.get_secret_value()],
        run_id=settings.harness_run_id,
    )
    repo = settings.target_repo

    async def list_candidate_tasks(
        since: Annotated[str, Field(description="ISO date; PRs merged on/after it (UTC)")],
        limit: Annotated[int, Field(description=f"Max candidates to return (1-{MAX_LIMIT})")] = 20,
    ) -> CandidateSearchResult:
        """Find merged PRs in the target repo that are suitable experiment tasks.

        A candidate closes an issue with a closing keyword, adds or modifies tests
        inside a single packages/<name>, touches no migrations and was not
        multi-commit rebase-merged. The result reports how many PRs were inspected
        and how many were rejected per reason.
        """
        if not 1 <= limit <= MAX_LIMIT:
            raise InputError(f"limit must be between 1 and {MAX_LIMIT}, got {limit}")
        return await tasks.list_candidate_tasks(
            client,
            repo,
            since=parse_since(since),
            limit=limit,
            max_file_checks=settings.max_pr_file_checks,
        )

    async def get_task_details(
        pr_number: Annotated[int, Field(description="Merged pull request number")],
    ) -> TaskDetails:
        """Details of one task: PR, linked issues, pre-fix commit and changed files.

        The pre-fix commit is the first parent of the PR's merge commit. Also reports
        whether context files (AGENTS.md, CLAUDE.md) exist at that commit.
        """
        if pr_number < 1:
            raise InputError(f"pr_number must be positive, got {pr_number}")
        return await tasks.get_task_details(client, repo, pr_number)

    @asynccontextmanager
    async def lifespan(_server: MCPServer[Any]) -> AsyncIterator[None]:
        try:
            yield None
        finally:
            if owns_client:
                await client.aclose()

    server: MCPServer[Any] = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS, lifespan=lifespan)
    for impl in (list_candidate_tasks, get_task_details):
        server.add_tool(expose_errors(audited(log)(impl)), structured_output=True)
    return server


def main() -> None:
    """Console entry point: validate config, then serve over stdio."""
    try:
        settings = load_settings()
    except SettingsError as exc:
        sys.stderr.write(f"harness-lab-mcp: configuration error: {exc}\n")
        raise SystemExit(2) from None
    create_server(settings).run()


if __name__ == "__main__":
    main()
