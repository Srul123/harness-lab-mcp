from __future__ import annotations

import inspect
import time
from collections.abc import AsyncIterator

import httpx
import pytest
import respx
from pydantic import SecretStr

from harness_lab.github_client import (
    GITHUB_API_VERSION,
    GitHubClient,
    GitHubError,
    GitHubHTTPError,
    GitHubNotFound,
    GitHubTimeout,
    RateLimitError,
    ReadOnlyViolation,
)
from tests.conftest import FAKE_TOKEN

pytestmark = pytest.mark.anyio

API = "https://api.github.com"


@pytest.fixture
async def gh() -> AsyncIterator[GitHubClient]:
    async with GitHubClient(SecretStr(FAKE_TOKEN), timeout=5) as client:
        yield client


# --- read-only enforcement -------------------------------------------------


def test_public_surface_has_no_write_or_generic_request_method() -> None:
    public = {name for name, _ in inspect.getmembers(GitHubClient) if not name.startswith("_")}
    assert public == {"aclose", "exists", "get_json", "paginate"}
    for name in public:
        params = inspect.signature(getattr(GitHubClient, name)).parameters
        assert "method" not in params


async def test_hook_blocks_non_get_requests(gh: GitHubClient, respx_mock: respx.MockRouter) -> None:
    route = respx_mock.route(host="api.github.com")
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        with pytest.raises(ReadOnlyViolation, match=method):
            await gh._http.request(method, "/repos/a/b/issues")
    assert not route.called


async def test_get_sends_recommended_headers(
    gh: GitHubClient, respx_mock: respx.MockRouter
) -> None:
    route = respx_mock.get(f"{API}/repos/a/b").respond(json={"id": 1})
    assert await gh.get_json("/repos/a/b") == {"id": 1}
    request = route.calls.last.request
    assert request.method == "GET"
    assert request.headers["Authorization"] == f"Bearer {FAKE_TOKEN}"
    assert request.headers["Accept"] == "application/vnd.github+json"
    assert request.headers["X-GitHub-Api-Version"] == GITHUB_API_VERSION
    assert request.headers["User-Agent"] == "harness-lab-mcp"


# --- pagination --------------------------------------------------------------


def _link(page: int) -> dict[str, str]:
    return {"Link": f'<{API}/repos/a/b/pulls?state=closed&per_page=2&page={page}>; rel="next"'}


async def test_pagination_follows_link_headers(
    gh: GitHubClient, respx_mock: respx.MockRouter
) -> None:
    route = respx_mock.get(f"{API}/repos/a/b/pulls")
    route.side_effect = [
        httpx.Response(200, json=[1, 2], headers=_link(2)),
        httpx.Response(200, json=[3, 4], headers=_link(3)),
        httpx.Response(200, json=[5]),
    ]
    items = [i async for i in gh.paginate("/repos/a/b/pulls", {"state": "closed"}, per_page=2)]
    assert items == [1, 2, 3, 4, 5]
    assert route.call_count == 3
    first = route.calls[0].request.url
    assert first.params["state"] == "closed"
    assert first.params["per_page"] == "2"
    assert route.calls[2].request.url.params["page"] == "3"


async def test_pagination_is_lazy(gh: GitHubClient, respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(f"{API}/repos/a/b/pulls")
    route.side_effect = [
        httpx.Response(200, json=[1, 2], headers=_link(2)),
        httpx.Response(200, json=[3, 4]),
    ]
    async for item in gh.paginate("/repos/a/b/pulls", per_page=2):
        if item == 2:
            break
    assert route.call_count == 1


async def test_pagination_refuses_foreign_host(
    gh: GitHubClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(f"{API}/x").respond(
        json=[1], headers={"Link": '<https://evil.example/x?page=2>; rel="next"'}
    )
    with pytest.raises(GitHubError, match="another host"):
        _ = [i async for i in gh.paginate("/x")]


# --- errors ------------------------------------------------------------------


@pytest.mark.parametrize("status", [403, 429])
async def test_primary_rate_limit(
    gh: GitHubClient, respx_mock: respx.MockRouter, status: int
) -> None:
    reset = int(time.time()) + 600
    respx_mock.get(f"{API}/repos/a/b").respond(
        status,
        json={"message": "API rate limit exceeded"},
        headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)},
    )
    with pytest.raises(RateLimitError) as exc_info:
        await gh.get_json("/repos/a/b")
    err = exc_info.value
    assert int(err.reset_at.timestamp()) == reset
    assert err.reset_at.isoformat(timespec="seconds") in str(err)
    assert "in ~10 min" in str(err)
    assert FAKE_TOKEN not in str(err)


async def test_secondary_rate_limit_retry_after(
    gh: GitHubClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(f"{API}/repos/a/b").respond(
        403,
        json={"message": "You have exceeded a secondary rate limit."},
        headers={"retry-after": "120", "x-ratelimit-remaining": "4000"},
    )
    with pytest.raises(RateLimitError, match="in ~2 min"):
        await gh.get_json("/repos/a/b")


async def test_forbidden_without_rate_limit_is_http_error(
    gh: GitHubClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(f"{API}/repos/a/b").respond(
        403,
        json={"message": "Resource not accessible by personal access token"},
        headers={"x-ratelimit-remaining": "4999"},
    )
    with pytest.raises(GitHubHTTPError) as exc_info:
        await gh.get_json("/repos/a/b")
    assert exc_info.value.status == 403
    assert "not accessible" in str(exc_info.value)
    assert not isinstance(exc_info.value, RateLimitError)


async def test_not_found(gh: GitHubClient, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(f"{API}/repos/a/b/issues/9").respond(404, json={"message": "Not Found"})
    with pytest.raises(GitHubNotFound):
        await gh.get_json("/repos/a/b/issues/9")


async def test_timeout(gh: GitHubClient, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(f"{API}/repos/a/b").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(GitHubTimeout, match="timed out: GET /repos/a/b"):
        await gh.get_json("/repos/a/b")


async def test_exists(gh: GitHubClient, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(f"{API}/repos/a/b/contents/AGENTS.md", params={"ref": "abc"}).respond(
        json={"type": "file"}
    )
    respx_mock.get(f"{API}/repos/a/b/contents/CLAUDE.md", params={"ref": "abc"}).respond(404)
    assert await gh.exists("/repos/a/b/contents/AGENTS.md", {"ref": "abc"}) is True
    assert await gh.exists("/repos/a/b/contents/CLAUDE.md", {"ref": "abc"}) is False


async def test_error_messages_never_contain_headers(
    gh: GitHubClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(f"{API}/boom").respond(500, json={"message": "Server Error"})
    with pytest.raises(GitHubHTTPError) as exc_info:
        await gh.get_json("/boom")
    text = str(exc_info.value) + repr(exc_info.value)
    assert FAKE_TOKEN not in text
    assert "Bearer" not in text
