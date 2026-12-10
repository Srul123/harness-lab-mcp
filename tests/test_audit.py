from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel

from harness_lab.audit import PROCESS_SESSION_ID, REDACTED, AuditLog, audited
from tests.conftest import FAKE_TOKEN

pytestmark = pytest.mark.anyio


class Echo(BaseModel):
    text: str
    count: int


async def echo(text: str, count: int = 2) -> Echo:
    """Echo the text back."""
    return Echo(text=text, count=count)


async def explode(reason: str) -> Echo:
    """Always fails."""
    raise ValueError(f"boom: {reason}")


async def login(user: str, api_key: str, Password: str, options: dict[str, str]) -> str:
    """Takes sensitive arguments."""
    return "ok"


def read_lines(directory: Path) -> list[dict[str, Any]]:
    files = sorted(directory.glob("audit-*.jsonl"))
    lines = [line for f in files for line in f.read_text(encoding="utf-8").splitlines()]
    return [json.loads(line) for line in lines]


@pytest.fixture
def audit_dir(tmp_path: Path) -> Path:
    return tmp_path / "audit"


async def test_success_writes_one_line(audit_dir: Path) -> None:
    log = AuditLog(audit_dir, run_id="run-1")
    result = await audited(log)(echo)("hi")
    assert result == Echo(text="hi", count=2)

    [entry] = read_lines(audit_dir)
    assert entry["tool"] == "echo"
    assert entry["arguments"] == {"text": "hi", "count": 2}
    assert entry["status"] == "ok"
    assert entry["result_bytes"] == len(result.model_dump_json().encode())
    assert entry["duration_ms"] >= 0
    assert entry["run_id"] == "run-1"
    assert entry["session_id"] == PROCESS_SESSION_ID
    assert "error_type" not in entry
    parsed = datetime.fromisoformat(entry["timestamp"])
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == UTC.utcoffset(None)


async def test_daily_file_name(audit_dir: Path) -> None:
    log = AuditLog(audit_dir)
    await audited(log)(echo)("hi")
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    assert (audit_dir / f"audit-{today}.jsonl").is_file()
    assert log.path_for(datetime(2026, 12, 10, 23, 59, tzinfo=UTC)).name == "audit-2026-12-10.jsonl"


async def test_error_writes_line_and_reraises(audit_dir: Path) -> None:
    log = AuditLog(audit_dir)
    with pytest.raises(ValueError, match="boom: x"):
        await audited(log)(explode)("x")

    [entry] = read_lines(audit_dir)
    assert entry["status"] == "error"
    assert entry["error_type"] == "ValueError"
    assert entry["error_message"] == "boom: x"
    assert "result_bytes" not in entry


async def test_run_id_defaults_to_null_and_session_is_stable(audit_dir: Path) -> None:
    log = AuditLog(audit_dir)
    tool = audited(log)(echo)
    await tool("a")
    await tool("b")
    first, second = read_lines(audit_dir)
    assert first["run_id"] is None
    assert first["session_id"] == second["session_id"] == PROCESS_SESSION_ID


async def test_sensitive_arguments_are_redacted(audit_dir: Path) -> None:
    log = AuditLog(audit_dir)
    await audited(log)(login)(
        "alice", "k-123", "hunter2", {"mode": "x", "Auth_Token": "t-1", "nested": "y"}
    )
    [entry] = read_lines(audit_dir)
    assert entry["arguments"] == {
        "user": "alice",
        "api_key": REDACTED,
        "Password": REDACTED,
        "options": {"mode": "x", "Auth_Token": REDACTED, "nested": "y"},
    }
    raw = next(audit_dir.glob("*.jsonl")).read_text(encoding="utf-8")
    for value in ("k-123", "hunter2", "t-1"):
        assert value not in raw


async def test_known_secret_values_are_scrubbed_everywhere(audit_dir: Path) -> None:
    async def leaky(query: str) -> str:
        raise RuntimeError(f"request failed with header Bearer {FAKE_TOKEN}")

    log = AuditLog(audit_dir, secrets=[FAKE_TOKEN])
    with pytest.raises(RuntimeError):
        await audited(log)(leaky)(f"q={FAKE_TOKEN}")
    raw = next(audit_dir.glob("*.jsonl")).read_text(encoding="utf-8")
    assert FAKE_TOKEN not in raw
    assert REDACTED in raw


async def test_write_failure_does_not_break_the_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")  # a file where the directory should be
    log = AuditLog(blocker / "audit", secrets=[FAKE_TOKEN])

    result = await audited(log)(echo)("still works")

    assert result.text == "still works"
    captured = capsys.readouterr()
    assert "audit log write failed" in captured.err
    assert captured.out == ""


async def test_rejects_sync_functions(audit_dir: Path) -> None:
    def sync_tool(x: int) -> int:
        return x

    with pytest.raises(TypeError, match="async"):
        audited(AuditLog(audit_dir))(sync_tool)  # type: ignore[arg-type]


@pytest.mark.parametrize("fn", [echo, explode, login])
async def test_tool_schema_is_unchanged(audit_dir: Path, fn: Any) -> None:
    plain = MCPServer("plain")
    plain.add_tool(fn, structured_output=True)
    wrapped = MCPServer("wrapped")
    wrapped.add_tool(audited(AuditLog(audit_dir))(fn), structured_output=True)

    [a] = await plain.list_tools()
    [b] = await wrapped.list_tools()
    assert b.name == a.name == fn.__name__
    assert b.description == a.description
    assert b.input_schema == a.input_schema
    assert b.output_schema == a.output_schema
    assert b.input_schema["properties"]  # sanity: schema is not empty
