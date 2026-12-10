"""scripts/live_check.py, run offline against mocked GitHub."""

from __future__ import annotations

import importlib.util
import time
from pathlib import Path
from types import ModuleType

import pytest
import respx

from tests.conftest import FAKE_TOKEN
from tests.factories import API, GOOD_FILES, commit, issue, pr

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "live_check.py"
R = f"{API}/repos/twentyhq/twenty"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("live_check", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("AUDIT_LOG_DIR", str(tmp_path / "audit"))
    return tmp_path / "audit"


def mock_happy_path(router: respx.MockRouter) -> None:
    body = f"Fixes #9. Debug header was Bearer {FAKE_TOKEN}"  # must be masked if echoed
    pulls = [pr(5, updated="2026-11-02T00:00:00Z", merged="2026-11-01T00:00:00Z", body=body)]
    router.get(f"{R}/pulls").respond(json=pulls)
    router.get(f"{R}/pulls/5").respond(json=pulls[0])
    router.get(f"{R}/pulls/5/files").respond(json=GOOD_FILES)
    router.get(f"{R}/commits/merge5").respond(json=commit("merge5", ["base5"], "Fix (#5)"))
    router.get(f"{R}/contents/AGENTS.md", params={"ref": "base5"}).respond(json={})
    router.get(f"{R}/contents/CLAUDE.md", params={"ref": "base5"}).respond(404)
    router.get(f"{R}/issues/9").respond(json={**issue(9), "title": f"Leak {FAKE_TOKEN}"})


def test_happy_path_exits_zero_and_never_prints_token(
    env: Path, respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    mock_happy_path(respx_mock)
    assert load_script().main([]) == 0
    captured = capsys.readouterr()
    assert FAKE_TOKEN not in captured.out + captured.err
    assert "pre_fix_commit_sha: base5" in captured.out
    assert "context_files_at_pre_fix: {'AGENTS.md': True, 'CLAUDE.md': False}" in captured.out
    assert "cap usage: 1 / 200 file checks" in captured.out
    assert "token in audit files" in captured.out


def test_tool_failure_exits_one(
    env: Path, respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    respx_mock.get(f"{R}/pulls").respond(
        403,
        json={"message": "API rate limit exceeded"},
        headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 60)},
    )
    assert load_script().main([]) == 1
    out = capsys.readouterr().out
    assert "FAILED: " in out
    assert "rate limit" in out


def test_config_error_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    assert load_script().main([]) == 2
    assert "GITHUB_TOKEN: Field required" in capsys.readouterr().err


def test_token_in_audit_log_exits_one(
    env: Path, respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    mock_happy_path(respx_mock)
    env.mkdir(parents=True)
    (env / "planted.jsonl").write_text(f"oops {FAKE_TOKEN}\n", encoding="utf-8")
    assert load_script().main([]) == 1
    out = capsys.readouterr().out
    assert "token found in audit files" in out
    assert FAKE_TOKEN not in out
