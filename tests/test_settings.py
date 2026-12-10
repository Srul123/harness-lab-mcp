from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from harness_lab.settings import Settings, SettingsError, load_settings
from tests.conftest import FAKE_TOKEN


def test_missing_token_is_a_readable_error() -> None:
    with pytest.raises(SettingsError) as exc_info:
        load_settings()
    assert str(exc_info.value) == "GITHUB_TOKEN: Field required"


def test_defaults(fake_token_env: str) -> None:
    settings = load_settings()
    assert settings.target_repo == "twentyhq/twenty"
    assert settings.repo_owner == "twentyhq"
    assert settings.repo_name == "twenty"
    assert settings.audit_log_dir == Path("data/audit")
    assert settings.max_pr_file_checks == 200
    assert settings.target_repo_path is None
    assert settings.harness_run_id is None
    assert settings.github_token.get_secret_value() == FAKE_TOKEN


def test_reads_dotenv_file(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(f"GITHUB_TOKEN={FAKE_TOKEN}\nHARNESS_RUN_ID=run-7\n")
    settings = load_settings()
    assert settings.harness_run_id == "run-7"


def test_empty_values_count_as_unset(monkeypatch: pytest.MonkeyPatch, fake_token_env: str) -> None:
    # A copied .env.example has blank optional values; they must not fail validation.
    monkeypatch.setenv("TARGET_REPO_PATH", "")
    monkeypatch.setenv("HARNESS_RUN_ID", "")
    settings = load_settings()
    assert settings.target_repo_path is None
    assert settings.harness_run_id is None


@pytest.mark.parametrize(
    "repo",
    ["twenty", "twentyhq/", "/twenty", "a/b/c", "owner name/repo", "-bad/repo", "own@r/repo"],
)
def test_invalid_target_repo(
    monkeypatch: pytest.MonkeyPatch, fake_token_env: str, repo: str
) -> None:
    monkeypatch.setenv("TARGET_REPO", repo)
    with pytest.raises(SettingsError, match=r"^TARGET_REPO: must be in owner/name form"):
        load_settings()


@pytest.mark.parametrize("repo", ["twentyhq/twenty", "a/b", "Some-Org/repo.name_x"])
def test_valid_target_repo(monkeypatch: pytest.MonkeyPatch, fake_token_env: str, repo: str) -> None:
    monkeypatch.setenv("TARGET_REPO", repo)
    assert load_settings().target_repo == repo


def test_target_repo_path_must_exist(
    monkeypatch: pytest.MonkeyPatch, fake_token_env: str, tmp_path: Path
) -> None:
    monkeypatch.setenv("TARGET_REPO_PATH", str(tmp_path / "missing"))
    with pytest.raises(SettingsError, match="TARGET_REPO_PATH: directory does not exist"):
        load_settings()

    monkeypatch.setenv("TARGET_REPO_PATH", str(tmp_path))
    assert load_settings().target_repo_path == tmp_path


def test_max_pr_file_checks_must_be_positive(
    monkeypatch: pytest.MonkeyPatch, fake_token_env: str
) -> None:
    monkeypatch.setenv("MAX_PR_FILE_CHECKS", "0")
    with pytest.raises(SettingsError, match="MAX_PR_FILE_CHECKS"):
        load_settings()


def test_renamed_variable_in_env_is_an_error(
    monkeypatch: pytest.MonkeyPatch, fake_token_env: str
) -> None:
    monkeypatch.setenv("MAX_PRS_INSPECTED", "150")
    with pytest.raises(SettingsError) as exc_info:
        load_settings()
    message = str(exc_info.value)
    assert message.startswith("MAX_PRS_INSPECTED was renamed to MAX_PR_FILE_CHECKS")
    assert "150" not in message


def test_renamed_variable_in_dotenv_is_an_error(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(f"GITHUB_TOKEN={FAKE_TOKEN}\nMAX_PRS_INSPECTED=200\n")
    with pytest.raises(SettingsError, match="renamed to MAX_PR_FILE_CHECKS") as exc_info:
        load_settings()
    assert FAKE_TOKEN not in str(exc_info.value)


def test_blank_renamed_variable_is_ignored(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(f"GITHUB_TOKEN={FAKE_TOKEN}\nMAX_PRS_INSPECTED=\n")
    assert load_settings().max_pr_file_checks == 200


def test_token_not_in_repr_str_or_dump(fake_token_env: str) -> None:
    settings = load_settings()
    assert FAKE_TOKEN not in repr(settings)
    assert FAKE_TOKEN not in str(settings)
    assert FAKE_TOKEN not in str(settings.model_dump())
    assert FAKE_TOKEN not in settings.model_dump_json()


def test_token_not_in_error_when_other_field_fails(
    monkeypatch: pytest.MonkeyPatch, fake_token_env: str
) -> None:
    monkeypatch.setenv("TARGET_REPO", "not-valid")
    with pytest.raises(SettingsError) as exc_info:
        load_settings()
    assert FAKE_TOKEN not in str(exc_info.value)
    assert exc_info.value.__cause__ is None  # chained ValidationError suppressed


@pytest.mark.parametrize("bad", [f"{FAKE_TOKEN} trailing", f" {FAKE_TOKEN}", "abc\tdef"])
def test_invalid_token_is_not_echoed(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", bad)
    with pytest.raises(SettingsError) as exc_info:
        load_settings()
    message = str(exc_info.value)
    assert message == "GITHUB_TOKEN: must be a non-empty token without whitespace"
    assert bad.strip() not in message


def test_direct_validation_error_hides_input(monkeypatch: pytest.MonkeyPatch) -> None:
    # Even the raw pydantic error (if it ever escaped) must not show the token.
    monkeypatch.setenv("GITHUB_TOKEN", f"{FAKE_TOKEN} x")
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None)
    assert FAKE_TOKEN not in str(exc_info.value)
