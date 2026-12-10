"""Live check against the real GitHub API, through the real MCP server.

Run from the repository root (so `.env` and `data/audit/` resolve there):

    uv run python scripts/live_check.py [--since 2026-09-01] [--limit 3]

Calls `list_candidate_tasks`, then `get_task_details` on the first candidate,
through an in-process MCP client, and prints a summary. Afterwards it checks that
the token does not appear anywhere under the audit log directory.

Never prints the token: all output passes through a filter that masks it.

Exit codes: 0 = ok; 1 = a tool failed, or the token was found in the audit log;
2 = configuration error.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mcp import Client
from mcp.types import CallToolResult

from harness_lab.server import create_server
from harness_lab.settings import Settings, SettingsError, load_settings

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 2


class Output:
    """Prints to stdout with every known secret masked."""

    def __init__(self, secrets: Sequence[str] = ()) -> None:
        self._secrets = [s for s in secrets if s]

    def __call__(self, text: str = "") -> None:
        for secret in self._secrets:
            text = text.replace(secret, "***")
        sys.stdout.write(text + "\n")


def _error_text(result: CallToolResult) -> str:
    return " ".join(getattr(block, "text", "") for block in result.content) or "unknown error"


def _token_in_audit_files(settings: Settings) -> list[Path]:
    token = settings.github_token.get_secret_value()
    directory = Path(settings.audit_log_dir)
    if not directory.is_dir():
        return []
    return [
        path
        for path in sorted(directory.rglob("*"))
        if path.is_file() and token in path.read_text(encoding="utf-8", errors="replace")
    ]


def _print_search(out: Output, data: dict[str, Any]) -> None:
    out(f"repo: {data['repo']}  since: {data['since']}  limit: {data['limit']}")
    out(f"inspected: {data['inspected']}")
    out(f"cap usage: {data['file_checks']} / {data['max_file_checks']} file checks")
    out(f"stop_reason: {data['stop_reason']}")
    out("rejections:")
    for reason, count in data["rejections"].items():
        prs = data["rejected_prs"].get(reason, [])
        shown = ", ".join(f"#{n}" for n in prs[:10]) + (" ..." if len(prs) > 10 else "")
        out(f"  {reason:<28} {count:>4}  {shown}")
    out(f"candidates: {len(data['candidates'])}")
    for c in data["candidates"]:
        out(
            f"  #{c['pr_number']}  merged {c['merged_at']}  package={c['package']}  "
            f"issues={c['linked_issues']}  tests={len(c['test_files'])}  "
            f"+{c['additions']}/-{c['deletions']} in {c['changed_files']} files"
        )
        out(f"      {c['title'][:100]}")


def _print_details(out: Output, d: dict[str, Any]) -> None:
    out(f"PR #{d['pr_number']}: {d['title'][:100]}")
    out(f"url: {d['url']}")
    out(f"merge_commit_sha:   {d['merge_commit_sha']}")
    out(f"pre_fix_commit_sha: {d['pre_fix_commit_sha']}")
    out(f"context_files_at_pre_fix: {d['context_files_at_pre_fix']}")
    for issue in d["linked_issues"]:
        out(f"linked issue #{issue['number']}: {issue['title'][:90]}")
    out(f"test files ({len(d['test_files'])}):")
    for f in d["test_files"]:
        out(f"  {f['status']:<9} {f['path']}")
    out(f"other files: {len(d['other_files'])}")
    out(f"warnings: {d['warnings'] or 'none'}")


async def run(settings: Settings, since: str, limit: int) -> int:
    out = Output([settings.github_token.get_secret_value()])
    status = EXIT_OK
    async with Client(create_server(settings)) as client:
        out(f"== list_candidate_tasks(since={since!r}, limit={limit})")
        search = await client.call_tool("list_candidate_tasks", {"since": since, "limit": limit})
        if search.is_error:
            out(f"FAILED: {_error_text(search)}")
            return EXIT_FAILED
        data: dict[str, Any] = search.structured_content or {}
        _print_search(out, data)

        if data["candidates"]:
            first = data["candidates"][0]["pr_number"]
            out()
            out(f"== get_task_details(pr_number={first})")
            details = await client.call_tool("get_task_details", {"pr_number": first})
            if details.is_error:
                out(f"FAILED: {_error_text(details)}")
                status = EXIT_FAILED
            else:
                _print_details(out, details.structured_content or {})
        else:
            out("no candidates: get_task_details skipped")

    leaks = _token_in_audit_files(settings)
    out()
    if leaks:
        out(f"FAILED: token found in audit files: {[str(p) for p in leaks]}")
        return EXIT_FAILED
    out(f"token in audit files under {settings.audit_log_dir}: none")
    return status


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--since", default="2026-09-01", help="ISO date (default 2026-09-01)")
    parser.add_argument("--limit", type=int, default=3, help="max candidates (default 3)")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
    except SettingsError as exc:
        sys.stderr.write(f"live_check: configuration error: {exc}\n")
        return EXIT_CONFIG
    return asyncio.run(run(settings, args.since, args.limit))


if __name__ == "__main__":
    sys.exit(main())
