"""Configuration loading and validation.

Settings come from environment variables, optionally from a `.env` file in the
working directory. Validation fails fast with a readable message. The GitHub
token is a `SecretStr` and is never echoed: pydantic is told to hide inputs in
errors, and `format_validation_error` uses only each error's location and
message, never its input value.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import dotenv_values
from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]*)/[A-Za-z0-9._-]+$")

#: Old env var name -> (new name, why). A renamed variable is an error rather than
#: silently ignored, because a stale value would change experiment behaviour unseen.
RENAMED_SETTINGS: dict[str, tuple[str, str]] = {
    "MAX_PRS_INSPECTED": (
        "MAX_PR_FILE_CHECKS",
        "the cap now counts only PRs that needed the per-PR files call",
    ),
}


class SettingsError(Exception):
    """Configuration is missing or invalid. The message is safe to print."""


class Settings(BaseSettings):
    """Runtime configuration. Field names map to upper-case env vars."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
        frozen=True,
    )

    github_token: SecretStr = Field(description="Read-only fine-grained GitHub token.")
    target_repo: str = Field(default="twentyhq/twenty", description="owner/name")
    target_repo_path: Path | None = Field(default=None, description="Local clone of the repo.")
    audit_log_dir: Path = Field(default=Path("data/audit"))
    max_pr_file_checks: int = Field(
        default=200, ge=1, description="Cap on PRs that need the per-PR files call."
    )
    github_timeout_s: float = Field(default=30.0, gt=0)
    harness_run_id: str | None = Field(default=None, description="Experiment run id.")

    @field_validator("github_token")
    @classmethod
    def _check_token(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if not raw or raw != raw.strip() or any(ch.isspace() for ch in raw):
            # Never include the value in the message.
            raise ValueError("must be a non-empty token without whitespace")
        return value

    @field_validator("target_repo")
    @classmethod
    def _check_repo(cls, value: str) -> str:
        if not REPO_PATTERN.fullmatch(value):
            raise ValueError(f"must be in owner/name form, got {value!r}")
        return value

    @field_validator("target_repo_path")
    @classmethod
    def _check_repo_path(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_dir():
            raise ValueError(f"directory does not exist: {value}")
        return value

    @property
    def repo_owner(self) -> str:
        return self.target_repo.split("/", 1)[0]

    @property
    def repo_name(self) -> str:
        return self.target_repo.split("/", 1)[1]


def format_validation_error(error: ValidationError) -> str:
    """Turn a ValidationError into one readable line per problem.

    Uses only `loc` and `msg`, never `input`, so secrets cannot leak.
    """
    lines = []
    for item in error.errors(include_input=False, include_url=False):
        field = ".".join(str(part) for part in item["loc"]).upper() or "settings"
        message = item["msg"].removeprefix("Value error, ")
        lines.append(f"{field}: {message}")
    return "; ".join(lines)


def load_settings(env_file: Path | None = Path(".env")) -> Settings:
    """Load and validate settings, raising `SettingsError` with a safe message."""
    _reject_renamed_settings(env_file)
    try:
        return Settings(_env_file=env_file)
    except ValidationError as exc:
        raise SettingsError(format_validation_error(exc)) from None


def _reject_renamed_settings(env_file: Path | None) -> None:
    """Fail if a renamed variable is still set (env or .env). Values are never shown."""
    present = {name.upper() for name, value in os.environ.items() if value.strip()}
    if env_file is not None and env_file.is_file():
        present |= {
            name.upper() for name, value in dotenv_values(env_file).items() if (value or "").strip()
        }
    problems = [
        f"{old} was renamed to {new} ({why})"
        for old, (new, why) in RENAMED_SETTINGS.items()
        if old in present
    ]
    if problems:
        raise SettingsError("; ".join(problems))
