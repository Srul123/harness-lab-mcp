"""Shared fixtures. No test may reach the real network."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import respx

FAKE_TOKEN = "ghp_FAKE_TEST_TOKEN_DO_NOT_USE_0123456789"

_SETTINGS_ENV = (
    "GITHUB_TOKEN",
    "TARGET_REPO",
    "TARGET_REPO_PATH",
    "AUDIT_LOG_DIR",
    "MAX_PR_FILE_CHECKS",
    "MAX_PRS_INSPECTED",
    "GITHUB_TIMEOUT_S",
    "HARNESS_RUN_ID",
)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Clear settings env vars and run in a temp dir so a real .env is never read."""
    for name in _SETTINGS_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    yield


@pytest.fixture
def fake_token_env(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_TOKEN)
    return FAKE_TOKEN


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def respx_mock() -> Iterator[respx.MockRouter]:
    """Every test runs with httpx mocked: an unmocked request raises instead of
    reaching the network. Overrides respx's own fixture of the same name."""
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        yield router
