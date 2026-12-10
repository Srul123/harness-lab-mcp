"""Audit log for every MCP tool call.

`audited(log)` wraps an async tool function and writes one JSON line per call to
`<AUDIT_LOG_DIR>/audit-YYYY-MM-DD.jsonl` (UTC date). It is the single
interception point for tool calls: Stage 4 will open an OpenTelemetry span here,
so tools never need to change for observability.

Guarantees:
- The wrapper keeps the wrapped function's signature, name and docstring
  (`functools.wraps` sets `__wrapped__`, which `inspect.signature` follows), so
  MCPServer derives the same tool schema as for the undecorated function.
- Arguments whose name contains a sensitive substring are redacted, and every
  known secret value is scrubbed from the line before it is written.
- A failure to write the log never breaks the tool call; it is reported on stderr.
"""

from __future__ import annotations

import functools
import inspect
import json
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

REDACT_SUBSTRINGS: tuple[str, ...] = ("token", "secret", "password", "key")
REDACTED = "***"

#: One id per server process, generated at import (i.e. startup). Joins all audit
#: entries written by the same process.
PROCESS_SESSION_ID: str = uuid.uuid4().hex


def is_sensitive_name(name: str) -> bool:
    lowered = name.lower()
    return any(part in lowered for part in REDACT_SUBSTRINGS)


def redact(value: Any) -> Any:
    """Recursively redact mapping entries whose key looks sensitive."""
    if isinstance(value, Mapping):
        return {
            str(k): (REDACTED if is_sensitive_name(str(k)) else redact(v)) for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    return value


def result_size(result: Any) -> int:
    """Size in bytes of the result serialized as JSON (UTF-8)."""
    if isinstance(result, BaseModel):
        text = result.model_dump_json()
    else:
        text = json.dumps(result, default=str, ensure_ascii=False)
    return len(text.encode("utf-8"))


def utc_timestamp(when: datetime) -> str:
    return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class AuditLog:
    """Append-only JSONL writer, one file per UTC day."""

    def __init__(
        self,
        directory: Path,
        *,
        secrets: Sequence[str] = (),
        run_id: str | None = None,
        session_id: str = PROCESS_SESSION_ID,
    ) -> None:
        self.directory = directory
        self.run_id = run_id
        self.session_id = session_id
        self._secrets = tuple(s for s in secrets if s)

    def path_for(self, when: datetime) -> Path:
        return self.directory / f"audit-{when.astimezone(UTC):%Y-%m-%d}.jsonl"

    def scrub(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, REDACTED)
        return text

    def record(self, entry: Mapping[str, Any], *, when: datetime | None = None) -> None:
        """Write one entry. Never raises: failures are reported on stderr."""
        try:
            when = when or datetime.now(UTC)
            full = {**entry, "session_id": self.session_id, "run_id": self.run_id}
            line = self.scrub(json.dumps(full, default=str, ensure_ascii=False))
            self.directory.mkdir(parents=True, exist_ok=True)
            with self.path_for(when).open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except Exception as exc:
            # stderr, never stdout: stdout is the MCP stdio channel.
            sys.stderr.write(
                f"harness-lab-mcp: audit log write failed: "
                f"{type(exc).__name__}: {self.scrub(str(exc))}\n"
            )


def _bound_arguments(sig: inspect.Signature, args: Any, kwargs: Any) -> dict[str, Any]:
    try:
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        arguments = dict(bound.arguments)
    except TypeError:
        arguments = {**{f"arg{i}": a for i, a in enumerate(args)}, **kwargs}
    return {
        name: (REDACTED if is_sensitive_name(name) else redact(value))
        for name, value in arguments.items()
    }


def audited[**P, R](
    log: AuditLog,
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Decorator factory: audit every call of an async tool function."""

    def decorator(fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        if not inspect.iscoroutinefunction(fn):
            raise TypeError(f"audited() supports async functions only, got {fn!r}")
        sig = inspect.signature(fn)
        tool_name = getattr(fn, "__name__", repr(fn))

        @functools.wraps(fn)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            started_at = datetime.now(UTC)
            started = time.perf_counter()
            entry: dict[str, Any] = {
                "timestamp": utc_timestamp(started_at),
                "tool": tool_name,
                "arguments": _bound_arguments(sig, args, kwargs),
            }
            try:
                result = await fn(*args, **kwargs)
            except BaseException as exc:
                entry |= {
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                    "status": "error",
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                }
                log.record(entry, when=started_at)
                raise
            entry |= {
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                "status": "ok",
                "result_bytes": _safe_size(result),
            }
            log.record(entry, when=started_at)
            return result

        return wrapper

    return decorator


def _safe_size(result: Any) -> int | None:
    try:
        return result_size(result)
    except Exception:
        return None
