"""Start the real server process over stdio and list its tools.

Listing tools makes no GitHub calls, so this needs no network.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from tests.conftest import FAKE_TOKEN

pytestmark = pytest.mark.anyio


async def test_stdio_server_lists_exactly_two_tools(tmp_path: Path) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "harness_lab.server"],
        env={"GITHUB_TOKEN": FAKE_TOKEN, "AUDIT_LOG_DIR": str(tmp_path / "audit")},
        cwd=tmp_path,
    )
    async with Client(params) as client:
        result = await client.list_tools()
    assert sorted(t.name for t in result.tools) == ["get_task_details", "list_candidate_tasks"]
