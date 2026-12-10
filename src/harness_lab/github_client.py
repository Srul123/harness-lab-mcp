"""Thin, read-only wrapper over the GitHub REST API.

Read-only is enforced twice:
1. The public surface only offers GET-based helpers; no method takes an HTTP
   method as a parameter, and the only internal call is `httpx.AsyncClient.get`.
2. A request event hook rejects any non-GET request before it is sent, in case
   someone reaches into the underlying client.

The token lives only in the client's default headers. Requests and headers are
never logged; error messages carry the method, the URL path and GitHub's error
message only.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta
from types import TracebackType
from typing import Any, Self

import httpx
from pydantic import SecretStr

GITHUB_API_URL = "https://api.github.com"
# 2026-03-10 removed `merge_commit_sha` from pull request responses, which the
# pre-fix commit resolution relies on. 2022-11-28 is supported until 2028-03-10.
# See docs/DECISIONS.md. tasks.py has a fallback if the field is missing.
GITHUB_API_VERSION = "2022-11-28"
USER_AGENT = "harness-lab-mcp"
DEFAULT_SECONDARY_WAIT = timedelta(seconds=60)

# httpx logs one INFO line per request (URL only); keep it quiet anyway.
logging.getLogger("httpx").setLevel(logging.WARNING)


class GitHubError(Exception):
    """Base class for GitHub client errors. Messages are safe to show."""


class ReadOnlyViolation(GitHubError):
    """A non-GET request was attempted."""


class GitHubNotFound(GitHubError):
    """404 from GitHub."""


class GitHubTimeout(GitHubError):
    """The request timed out."""


class GitHubHTTPError(GitHubError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class RateLimitError(GitHubError):
    def __init__(self, message: str, reset_at: datetime) -> None:
        super().__init__(message)
        self.reset_at = reset_at


async def _enforce_read_only(request: httpx.Request) -> None:
    if request.method != "GET":
        raise ReadOnlyViolation(f"read-only client: refusing {request.method} {request.url.path}")


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.reason_phrase or "unknown error"
    if isinstance(body, dict) and isinstance(body.get("message"), str):
        return str(body["message"])
    return response.reason_phrase or "unknown error"


def _rate_limit_reset(response: httpx.Response, now: datetime) -> datetime | None:
    """Return the reset time if this response is a rate-limit response, else None."""
    if response.status_code not in (403, 429):
        return None
    headers = response.headers
    retry_after = headers.get("retry-after")
    remaining = headers.get("x-ratelimit-remaining")
    if retry_after is not None and retry_after.strip().isdigit():
        return now + timedelta(seconds=int(retry_after))
    if remaining == "0":
        reset = headers.get("x-ratelimit-reset")
        if reset is not None and reset.strip().isdigit():
            return datetime.fromtimestamp(int(reset), tz=UTC)
        return now + DEFAULT_SECONDARY_WAIT
    if "rate limit" in _error_message(response).lower():
        return now + DEFAULT_SECONDARY_WAIT
    return None


class GitHubClient:
    """Async, GET-only GitHub REST client."""

    def __init__(
        self,
        token: SecretStr,
        *,
        base_url: str = GITHUB_API_URL,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base = httpx.URL(base_url)
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={
                "Authorization": f"Bearer {token.get_secret_value()}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": GITHUB_API_VERSION,
                "User-Agent": USER_AGENT,
            },
            timeout=httpx.Timeout(timeout),
            transport=transport,
            follow_redirects=True,
            event_hooks={"request": [_enforce_read_only]},
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get_json(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        """GET one resource and return the decoded JSON body."""
        response = await self._get(path, params)
        return response.json()

    async def exists(self, path: str, params: Mapping[str, Any] | None = None) -> bool:
        """True if GET succeeds, False on 404. Other errors propagate."""
        try:
            await self._get(path, params)
        except GitHubNotFound:
            return False
        return True

    async def paginate(
        self, path: str, params: Mapping[str, Any] | None = None, *, per_page: int = 100
    ) -> AsyncIterator[Any]:
        """Yield items from a list endpoint, following `Link: rel="next"`.

        Pages are fetched lazily, so a caller that stops iterating stops fetching.
        """
        url: str | None = path
        query: Mapping[str, Any] | None = {**(params or {}), "per_page": per_page}
        while url is not None:
            response = await self._get(url, query)
            page = response.json()
            if not isinstance(page, list):
                raise GitHubError(f"expected a list from GET {response.url.path}")
            for item in page:
                yield item
            next_url = response.links.get("next", {}).get("url")
            if next_url is not None and httpx.URL(next_url).host != self._base.host:
                # Never send the token to another host.
                raise GitHubError(f"refusing pagination link to another host: {next_url}")
            url, query = next_url, None  # the next link already carries the query

    async def _get(self, url: str, params: Mapping[str, Any] | None) -> httpx.Response:
        try:
            response = await self._http.get(url, params=dict(params) if params else None)
        except httpx.TimeoutException:
            raise GitHubTimeout(f"GitHub request timed out: GET {_path(url)}") from None
        except httpx.TransportError as exc:
            raise GitHubError(
                f"network error calling GitHub: GET {_path(url)} ({type(exc).__name__})"
            ) from None
        self._check(response)
        return response

    @staticmethod
    def _check(response: httpx.Response) -> None:
        if response.is_success:
            return
        path = response.request.url.path
        now = datetime.now(UTC)
        reset_at = _rate_limit_reset(response, now)
        if reset_at is not None:
            minutes = max(0, round((reset_at - now).total_seconds() / 60))
            raise RateLimitError(
                f"GitHub rate limit exceeded (HTTP {response.status_code}) for GET {path}; "
                f"resets at {reset_at.isoformat(timespec='seconds')} (in ~{minutes} min). "
                "Do not retry before then.",
                reset_at,
            )
        message = _error_message(response)
        if response.status_code == 404:
            raise GitHubNotFound(f"not found: GET {path}")
        raise GitHubHTTPError(
            response.status_code, f"GitHub error {response.status_code} for GET {path}: {message}"
        )


def _path(url: str) -> str:
    return httpx.URL(url).path
