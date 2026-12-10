# AGENTS.md

harness-lab-mcp is a Python MCP server (stdio) that is the measuring instrument for an M.Sc. experiment. The experiment runs coding agents on twentyhq/twenty with and without context files. The server finds tasks and will later prepare runs and measure them. It is never connected to the agent under evaluation.

- Spec, stages and tool contracts: [docs/SPEC.md](docs/SPEC.md)
- Design decisions: [docs/DECISIONS.md](docs/DECISIONS.md)

## Commands

```
uv sync                    # install
uv run pytest              # test (no network)
uv run ruff check .        # lint
uv run ruff format .       # format
uv run mypy                # type check (strict)
uv run harness-lab-mcp     # run over stdio (needs GITHUB_TOKEN, see .env.example)
uv run python scripts/live_check.py   # real-API smoke check (uses the network; not part of the tests)
```

## Rules

- **GitHub is read-only.** Only `GitHubClient` talks to GitHub, and it is GET-only. Never add another method or a write path.
- **Never log or return secrets.** Keep the token in `SecretStr`. Never print it, put it in an exception or write it to the audit log. Write logs to stderr only, never `print()`, because stdout is the MCP channel.
- **Every tool goes through the audit decorator.** Register tools as `expose_errors(audited(log)(impl))` in `server.py`. Future cross-cutting concerns, such as OTel spans, go in `audited()`.
- **No network in tests.** An autouse respx router rejects any unmocked HTTP request. Use the small hand-made payloads in `tests/factories.py`.
- **Paths:** use `pathlib` for local paths. GitHub paths are POSIX, so use `PurePosixPath` for them.
- Run tests, ruff and mypy after every change. Fix everything they report.
- **A task is not done until the docs match the code.** Every task ends by updating `docs/SPEC.md` (stage status, tool contracts) and adding an entry to `docs/DECISIONS.md` for each new decision.

## Where things live

```
src/harness_lab/
  server.py         MCPServer, tool registration, main()
  settings.py       env/.env config, validation, safe error messages
  audit.py          audited() decorator, JSONL audit log
  github_client.py  GET-only GitHub REST client, rate-limit and timeout errors
  tasks.py          candidate rules (CandidateCriteria) and task details
  models.py         pydantic tool results
scripts/live_check.py  live check against the real API (exit 0/1/2)
tests/              one test module per source module; factories.py holds the fixtures
data/audit/         runtime audit logs (gitignored)
```
