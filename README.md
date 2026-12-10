# harness-lab-mcp

An MCP server that serves as the measuring instrument for an M.Sc. experiment on context engineering for coding agents. It finds already-fixed issues in [twentyhq/twenty](https://github.com/twentyhq/twenty) that can serve as tasks. Later stages will prepare working copies, run evaluations and record metrics. The server is used by the researcher's own session to set up and grade runs. It is **never connected to the agent under evaluation**.

Stage 1, the current stage, provides two read-only GitHub tools and an audit log. See [docs/SPEC.md](docs/SPEC.md) for the whole system and [docs/DECISIONS.md](docs/DECISIONS.md) for the reasons behind it.

## Tools

| Tool | What it returns |
| --- | --- |
| `list_candidate_tasks(since, limit=20)` | Merged PRs since `since` that close an issue, add or modify tests in a single `packages/<name>`, touch no migrations and were not rebase-merged. Also reports how many PRs were inspected and how many were rejected for each reason. |
| `get_task_details(pr_number)` | The PR, its linked issues, the pre-fix commit (first parent of the merge commit), whether `AGENTS.md` and `CLAUDE.md` exist at that commit, and the changed files split into test and non-test files. |

Every call is written to `data/audit/audit-YYYY-MM-DD.jsonl`.

## Setup (Windows, uv)

Requires [uv](https://docs.astral.sh/uv/). uv installs Python 3.12 for you if it is missing.

```powershell
cd C:\path\to\thesis-lab\harness-lab-mcp
uv sync
copy .env.example .env      # then edit .env and set GITHUB_TOKEN
```

### Creating the GitHub token (read-only, public repositories only)

1. Open GitHub → **Settings** → **Developer settings** → **Personal access tokens** → **Fine-grained tokens** → **Generate new token**.
2. Fill in the basics:
   - Name: e.g. `harness-lab-mcp`.
   - Expiration: e.g. 90 days.
   - Resource owner: your own account.
3. Under **Repository access**, choose **Public repositories**. This grants read-only access to public repositories.
4. Add **no permissions**. The server only reads public pull requests, commits, issues and file contents.
5. Generate the token and paste it into `.env` as `GITHUB_TOKEN=...`. Never commit `.env`; it is gitignored.

The server enforces read-only access on its side as well: its GitHub client can only send GET requests.

## Development

```powershell
uv run pytest              # tests (no network access)
uv run ruff check .        # lint
uv run ruff format .       # format
uv run mypy                # type check (strict)
uv run harness-lab-mcp     # run the server over stdio
```

If configuration is missing or invalid, the server prints one line and exits with code 2, for example `harness-lab-mcp: configuration error: GITHUB_TOKEN: Field required`.

## Connecting to Claude Code

Register the server in **local scope from this directory**, in the session you use to drive the experiment:

```powershell
cd C:\path\to\thesis-lab\harness-lab-mcp
claude mcp add harness-lab --scope local -- uv --directory C:\path\to\thesis-lab\harness-lab-mcp run harness-lab-mcp
```

The equivalent `.mcp.json` entry:

```json
{
  "mcpServers": {
    "harness-lab": {
      "type": "stdio",
      "command": "uv",
      "args": ["--directory", "C:\\path\\to\\thesis-lab\\harness-lab-mcp", "run", "harness-lab-mcp"]
    }
  }
}
```

`--directory` makes the server run in this folder, so it finds `.env` and writes to `data/audit/` here.

**Do not add this server at user scope**, and do not add it to `twenty/` or `twenty-runs/`. A user-scope server is loaded in every project, so the agent under evaluation would see it too. That would contaminate the experiment. The server is the instrument, not part of the agent being measured.
