# harness-lab-mcp: Specification

This specification covers the whole system and is updated at the end of every task (see AGENTS.md). Last updated 2026-12-10, at the end of Stage 1.

## 1. Purpose

This server supports an M.Sc. thesis on **context engineering for coding agents**. The thesis asks whether repository context files make a coding agent better at real tasks. Context files here means `AGENTS.md`, `CLAUDE.md`, skills, MCP configuration and hooks.

**Experiment.** Each task is a real issue that has already been fixed in [twentyhq/twenty](https://github.com/twentyhq/twenty). For each task the repository is checked out at the commit just before the fix. A coding agent then attempts the task in two configurations:

- **A**: the repository as it is, including its context files.
- **B**: the same repository with those context files removed.

The tests that the original fix added serve as a hidden answer key. The agent never sees them.

**Why the server is the instrument.** This server finds tasks, prepares working copies, runs evaluations and records metrics. It belongs to the experimenter's tooling and is **never connected to the agent under evaluation**. If the agent could see it, the agent would have extra context that differs from both A and B, so the comparison would be invalid. To prevent that:

- The server is registered in local scope in this repository only, never at user scope.
- Agent runs (Stage 3) launch Claude Code with an explicit, minimal MCP configuration.

## 2. Architecture

```
Claude Code (experimenter session)
        │  MCP over stdio
        ▼
server.py ── create_server(): MCPServer + tool registration
   │   each tool = expose_errors( audited(log)( impl ) )
   │                    │             │
   │                    │             └── audit.py: AuditLog → data/audit/audit-YYYY-MM-DD.jsonl
   │                    └── maps GitHubError / TaskError / InputError → ToolError
   ▼
tasks.py ── rules (CandidateCriteria, parse_closing_issues, evaluate_files,
   │        looks_like_rebase_merge) + list_candidate_tasks / get_task_details
   ▼
github_client.py ── GitHubClient: GET-only REST, pagination, rate-limit errors
   ▼
api.github.com
```

| Module | Responsibility |
| --- | --- |
| `settings.py` | Loads configuration from env and `.env`, validates it and fails fast. The token is kept as a `SecretStr`. |
| `audit.py` | The `audited()` decorator, the single interception point for tool calls. Writes JSONL entries with `session_id` and `run_id`. |
| `github_client.py` | Read-only GitHub REST client. Enforces GET with a request hook. Has typed errors. |
| `tasks.py` | Task-selection rules (pure functions) and the async orchestration for both tools. |
| `models.py` | Pydantic models returned by the tools. |
| `server.py` | MCPServer setup, tool registration and the `harness-lab-mcp` entry point. |

**Data flow for `list_candidate_tasks`:**
1. Page through `GET /pulls?state=closed&sort=updated&direction=desc` and stop once `updated_at < since`.
2. For each PR in the window, apply the rules cheapest first:
   1. Not merged, or no closing reference. Both checks use the list data, so no API call.
   2. Fetch `/pulls/{n}/files` (one or more calls) and apply the file rules.
   3. Only for PRs that would otherwise be candidates: fetch `/pulls/{n}` and `/commits/{merge_sha}` and check for a rebase merge.
3. Stop when `limit` candidates are found, or when `MAX_PR_FILE_CHECKS` PRs have needed the files call (step 2.2). PRs rejected in step 2.1 cost no API call and never use up the cap.

**Data flow for `get_task_details`:**
1. Fetch `/pulls/{n}` and `/commits/{merge_sha}`. The pre-fix commit is `parents[0]`.
2. Fetch `/contents/{path}?ref={pre_fix}` for each context file.
3. Fetch `/issues/{k}` for each linked issue.
4. Fetch `/pulls/{n}/files`.

## 3. Stages

| # | Stage | Status |
| --- | --- | --- |
| 1 | Read-only GitHub tools and audit log | **done** (2026-12-10). Live verification still pending, see below |
| 2 | Worktree management | planned |
| 3 | Eval runner | planned |
| 4 | Metrics, A/B comparison and observability | planned |
| 5 | RAG over the thesis papers | planned (later) |

### Stage 1: Read-only GitHub tools and audit log (done)
Delivered:
- Settings and the audit log.
- The GET-only GitHub client.
- The tools `list_candidate_tasks` and `get_task_details`.
- 131 offline tests, including a stdio smoke test that starts the real server process.
- `scripts/live_check.py`, a live check against the real API. It never prints the token and exits non-zero on failure.

**Pending: live verification (the last step of Stage 1).** These have not run yet. The task is not closed until the results are recorded here and in DECISIONS.md.
1. Run `uv run python scripts/live_check.py`, which uses since=2026-09-01 and limit=3. Record:
   - `inspected`
   - cap usage (`file_checks` / `max_file_checks`)
   - `stop_reason`
   - the rejection counts for each reason
   - the first candidate's `pre_fix_commit_sha` and `context_files_at_pre_fix`
2. Check the `rebase_merge` heuristic. Take 2 PRs from `rejected_prs.rebase_merge` and verify on GitHub whether each was really rebase-merged. If they were in fact squash merges, the heuristic is too aggressive: fix it, and add a regression test.
3. Repeat the API-version probe with the token (open question 2).

### Stage 2: Worktree management (planned)
- Create a git worktree of `TARGET_REPO_PATH` under `twenty-runs/` at a task's `pre_fix_commit_sha`. The original clone is never modified.
- For config B, strip the context files: `AGENTS.md`, `CLAUDE.md`, skills directories, MCP config and hooks. The list will extend `CandidateCriteria.context_file_paths`.
- Remove the fix's test files from the worktree so the answer key stays hidden.
- Clean up worktrees.

### Stage 3: Eval runner (planned)
- Run only commands from an allowlist, each with a timeout.
- For one package, run the PR's tests, then the type check and the lint.
- Launch headless agent runs (`claude -p`) with an explicit MCP config that does not include this server, for example via `--strict-mcp-config`.

### Stage 4: Metrics, A/B comparison and observability (planned)
**Metrics** for each run and configuration:
- pass rate on the hidden tests
- diff size
- duplicated helpers
- whether docs were updated
- turns, tokens and cost

**Observability design**, not yet implemented:
- **Agent telemetry.** Turn on Claude Code's built-in OpenTelemetry export with `CLAUDE_CODE_ENABLE_TELEMETRY=1` and the OTLP exporter env vars.
- **One trace per run.** The runner starts a root span for each run and passes `TRACEPARENT` (W3C trace context) and `OTEL_RESOURCE_ATTRIBUTES` to the headless `claude -p` process. The resource attributes are `config=A|B`, `task_id=<pr_number>` and `run=<run_id>`. That makes each agent run one end-to-end trace that can be joined to its task and configuration.
- **Backend.** A local, self-hosted Langfuse receiving OTLP.
- **Conventions.** Follow the OpenTelemetry GenAI and MCP semantic conventions for span and attribute names. These conventions are still in **Development** status and may change, so pin the version used and record it with the results.
- **Server side.**
  - `audited()` is the only interception point for tool calls, so it gets an OTel span. The tools themselves don't change.
  - Audit entries already carry `run_id` (from `HARNESS_RUN_ID`) and `session_id`, so audit lines can be joined to traces.

### Stage 5: RAG over thesis papers (planned, later)
An extra tool that answers questions from the thesis papers' corpus.

## 4. Tool contracts

### `list_candidate_tasks`
**Inputs**
- `since`: string. An ISO date (or datetime). PRs merged on or after it count (UTC, start of day).
- `limit`: integer, 1–100, default 20. The maximum number of candidates to return.
- API cost is capped by the `MAX_PR_FILE_CHECKS` setting (default 200), not by a tool argument. The cap counts only PRs that needed the per-PR files call. PRs rejected from list data alone (`not_merged`, `no_closing_reference`) are free and do not count against it.

**Candidate rules.** A PR is a candidate only if all of these hold:
1. It is merged.
2. Its body references an issue in the same repo with a closing keyword: close, closes, closed, fix, fixes, fixed, resolve, resolves or resolved, case-insensitive, optionally followed by a colon. Accepted reference forms are `#N`, `owner/repo#N` and the issue URL.
3. It adds, modifies or renames at least one test file. Test files are `*.test.ts`, `*.test.tsx`, `*.spec.ts`, `*.spec.tsx`, or anything under a `__tests__/` directory. These patterns are configured in `CandidateCriteria`.
4. All of those test files are inside one `packages/<name>/`.
5. No changed path, including a rename's previous path, has a `migrations` directory segment.
6. It is not a multi-commit rebase merge.

**Output**: `CandidateSearchResult`
- `repo`, `since`, `limit`, `max_file_checks`
- `inspected`: every PR in the time window that was evaluated, free rejections included. This always equals the number of candidates plus the sum of the rejections.
- `file_checks`: how many of those PRs needed the files call, i.e. cap usage. It is never more than `max_file_checks`.
- `candidates[]`: each with `pr_number`, `title`, `merged_at`, `linked_issues[]`, `package`, `test_files[]`, `changed_files`, `additions`, `deletions`.
- `rejections`: a count per reason, with every reason present. The reasons are `not_merged`, `no_closing_reference`, `touches_migrations`, `no_test_files`, `tests_outside_packages`, `tests_in_multiple_packages` and `rebase_merge`. Each PR counts once, under the first rule it fails, in that order.
- `rejected_prs`: the PR numbers behind each count, per reason, in inspection order. They let every exclusion be audited by hand.
- `stop_reason`: `limit_reached`, `file_check_cap` (the next PR would have needed a files call beyond the cap; it is not counted as inspected) or `exhausted`.

**Errors**: the tool result has `is_error` set, with the message:
- an invalid `since` or `limit` (`InputError`)
- a rate limit, with the reset time in UTC and the minutes remaining (`RateLimitError`)
- a timeout, network error or other GitHub HTTP error

**Important.** Candidates are not checked for context files, because that would cost extra API calls per PR. **Validate every task with `get_task_details` before using it**, and discard tasks whose `context_files_at_pre_fix` are all false.

### `get_task_details`
**Inputs**: `pr_number`, a positive integer.

**Output**: `TaskDetails`
- `pr_number`, `title`, `body`, `url`, `merged_at`
- `merge_commit_sha`
- `pre_fix_commit_sha`: the first parent of the merge commit
- `linked_issues[]`: each with `number`, `title`, `body`, `url`, `is_pull_request`
- `test_files[]` and `other_files[]`: each with `path`, `status`, `additions`, `deletions`, `previous_path`
- `context_files_at_pre_fix`: maps each path in `CandidateCriteria.context_file_paths` (currently `AGENTS.md` and `CLAUDE.md` at the repo root) to whether it exists at the pre-fix commit
- `warnings[]`: added when:
  - the PR looks rebase-merged
  - no context file exists at the pre-fix commit, so the task cannot distinguish A from B
  - a linked issue is not found, or is actually a PR
  - no linked issue could be resolved

**Errors**: the tool result has `is_error` set when:
- the PR is not merged
- the merge commit can't be determined, or has no parents
- GitHub returns 404 for the PR
- there is a rate limit, timeout or other GitHub error
- `pr_number` is not positive

## 5. Security model

**Read-only GitHub.**
- `GitHubClient` exposes only `get_json`, `exists` and `paginate`. No method takes an HTTP method as a parameter.
- An httpx request hook rejects any non-GET request before it is sent.
- Pagination refuses `Link` URLs that point to another host, so the token is never sent anywhere else.

**Least-privilege token.**
- The token is fine-grained, with "Public repositories" (read-only) access and no extra permissions.
- It is supplied only through `GITHUB_TOKEN` (env or `.env`, which is gitignored).

**Secrets handling.** The token never appears in output:
- It is held as a `SecretStr`, so it is masked in `repr`, `str` and dumps.
- Settings use `hide_input_in_errors`, and configuration errors are rebuilt from location and message only, never the input value.
- GitHub errors carry the method, the path and GitHub's message, never headers. httpx logging is kept at WARNING.
- The audit writer replaces known secret values with `***` as a last line of defence.
- Tests check every one of these paths.

**Audit log.**
- Every tool call writes one JSONL line containing:
  - `timestamp` (UTC), `tool`, `arguments`
  - `duration_ms`, `status`
  - on error: `error_type`, `error_message`
  - `result_bytes`
  - `session_id` (one per process) and `run_id` (from `HARNESS_RUN_ID`, null if unset)
- Arguments whose names contain token, secret, password or key are redacted.
- A failure to write the log is reported on stderr and never fails the call.

**Isolation from the agent under test.** See §1. The server is never registered at user scope or inside `twenty/` or `twenty-runs/`.

**Command allowlist (future, Stage 3).** The eval runner will run only allowlisted commands, with timeouts, inside the run's worktree.

## 6. Open questions

1. **Manually linked issues.** The REST API only shows closing keywords in the PR body. Issues linked by hand in the GitHub sidebar are visible only through GraphQL `closingIssuesReferences`. Should a GraphQL lookup be added so such PRs are not rejected as `no_closing_reference`?
2. **Was `merge_commit_sha` really removed in API version 2026-03-10?** On 2026-12-10, two unauthenticated GETs were sent for `/pulls/33039`, one with `X-GitHub-Api-Version: 2022-11-28` and one with `2026-03-10`. In both responses:
   - The `x-github-api-version-selected` header said `2022-11-28`, so GitHub ignored the 2026-03-10 request.
   - The payload still included `merge_commit_sha`.

   The probe is therefore inconclusive. It may be that 2026-03-10 is served only to authenticated requests. The next step is to repeat the GET with the token. The fallback (the merged issue event) and the 2022-11-28 pin already cover both outcomes, so only DECISIONS.md may need to change.
