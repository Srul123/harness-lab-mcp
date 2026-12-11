# Design decisions

Newest first. Each entry gives the date, the decision, the reason, and the alternatives considered.

---

## 2026-12-11: Live verification findings. Keep the 2022-11-28 pin; plan for symlinked context files
- **Decision:**
  - Keep `X-GitHub-Api-Version: 2022-11-28`. It is now known to be required.
  - Stage 2 must handle context files that are symlinks, and must include `.claude/` among the context files.
  - The `rebase_merge` heuristic stays unchanged for now. It is still unvalidated.
  - Results are in [live-check-2026-12-11.md](live-check-2026-12-11.md).
- **What was surprising:**
  - **API version.** The unauthenticated probe of 2026-12-10 was served 2022-11-28 even when it asked for 2026-03-10. With the token, GitHub does serve 2026-03-10, and in that version `merge_commit_sha` is **absent** from `GET /pulls/{n}`. The pin is therefore what keeps pre-fix resolution working, and the issue-event fallback is the only path if the pin is ever lifted.
  - **`AGENTS.md` is a symlink to `CLAUDE.md`** in twenty (mode `120000` at the pre-fix commit of #33025). The `/contents` check reports it as present, which is correct. But a Windows clone with `core.symlinks=false` would check it out as a text file containing `CLAUDE.md`, so a worktree on this machine would give config A a different `AGENTS.md` from upstream.
  - **91% of inspected PRs have no closing keyword** (60 of 66). The free rejections and the file-check cap did what they were meant to: only 5 files calls were needed for 3 candidates. But this share makes open question 1 (manually linked issues) matter more.
  - **No `rebase_merge` rejections**, so the heuristic could not be checked against real data.
- **Alternatives:** Moving to 2026-03-10 now and always using issue events. Rejected for the same reason as before: it costs one extra call per PR, and nothing gained from the new version is needed.

## 2026-12-10: Cap counts only PRs that needed the files call; `MAX_PRS_INSPECTED` renamed to `MAX_PR_FILE_CHECKS`
- **Decision:**
  - The cap now bounds API cost. It counts only PRs that needed the per-PR `/pulls/{n}/files` call.
  - PRs rejected from list data alone (`not_merged`, `no_closing_reference`) are free. They are still counted in `inspected` and in `rejections`.
  - The result reports `file_checks` (cap usage) next to `max_file_checks`.
  - The stop reason `inspection_cap` is now `file_check_cap`.
  - The setting was renamed to `MAX_PR_FILE_CHECKS` because its meaning changed.
  - If the old `MAX_PRS_INSPECTED` is still set (env or `.env`, non-empty), startup fails with an error that names the new variable. The value is never printed.
- **Reason:**
  - The cap exists to bound API calls. Free rejections were using it up, which shortened the search window.
  - `extra="ignore"` would otherwise silently ignore a stale variable, and with it the experimenter's intended cap.
- **Alternatives:**
  - Keeping the old name as an alias. Rejected because the semantics changed, and a silent alias would hide that.
  - Silently ignoring the old name. Rejected because the experiment would run with a different cap than intended.

## 2026-12-10: Report rejected PR numbers per reason (`rejected_prs`)
- **Decision:** `CandidateSearchResult.rejected_prs` lists the PR numbers behind each rejection count.
- **Reason:** The thesis must show why PRs were excluded, and individual exclusions need to be checkable by hand. An example is sampling `rebase_merge` rejections to validate the heuristic. The cost is a few hundred integers at most.
- **Alternatives:** Counts only, which can't be audited, or a separate debug tool, which goes against the brief's two-tool scope.

## 2026-12-10: Pin GitHub REST API version 2022-11-28, with a fallback for `merge_commit_sha`
- **Decision:** Send `X-GitHub-Api-Version: 2022-11-28`, set once as a constant in `github_client.py`. If `merge_commit_sha` is ever missing, take the merge commit from the PR's `merged` issue event (`commit_id`) instead.
- **Reason:** API version 2026-03-10 removed `merge_commit_sha` from pull request responses, and pre-fix commit resolution depends on it. Version 2022-11-28 is supported until 2028-03-10, which covers the thesis. With the fallback in place, upgrading the API version means changing only the constant.
- **Alternatives:** Moving to 2026-03-10 and always using issue events would cost one extra call per PR. Using GraphQL `mergeCommit` would add a second API style for a single field.

## 2026-12-10: Use mcp SDK v2 (`MCPServer`), not the `FastMCP` import
- **Decision:** Depend on `mcp>=2.3,<3` and use `mcp.server.mcpserver.MCPServer`.
- **Reason:** In SDK v2, FastMCP was renamed to `MCPServer`, and `mcp.server.fastmcp` now raises an error. The API is otherwise the same as FastMCP's: tool decorators, schemas derived from signatures, structured output, and stdio as the default transport.
- **Alternatives:** Pinning `mcp<2` to keep the old name. Rejected because it starts a new project on the superseded line.

## 2026-12-10: Pre-fix commit = first parent of the merge commit
- **Decision:** `GET /pulls/{n}` gives `merge_commit_sha`. Then `GET /commits/{sha}` gives `parents[0].sha`, which is the pre-fix commit.
- **Reason:**
  - For a squash merge, GitHub creates one commit on the base branch whose only parent is the base tip at merge time.
  - For a merge commit, git's first-parent convention makes `parents[0]` the base branch and `parents[1]` the PR head.
  - In both cases `parents[0]` is the code just before the fix.
- **Alternatives:**
  - Using `base.sha` from the PR. Rejected because it is the base at PR creation or last update, which can be older than the actual merge point.
  - Using the parent of the PR's first commit. Rejected because it ignores how the base moved before the merge.

## 2026-12-10: Exclude multi-commit rebase merges; keep single-commit rebases
- **Decision:** Add the rejection reason `rebase_merge`. A PR is flagged when it has more than one commit, its merge commit has exactly one parent, and the commit message lacks the `(#N)` suffix that GitHub adds to squash titles. `get_task_details` also adds a warning for such PRs. The check runs only for PRs that pass every other rule, because it costs two calls.
- **Reason:** In a rebase merge, `merge_commit_sha` is the last commit replayed, so its first parent is an earlier commit from the PR and not the pre-fix base. The task would start halfway through the fix. A single-commit rebase is kept, because its only commit applies the whole PR onto the base, so its parent is the correct pre-fix commit, just as with a squash.
- **Alternatives:**
  - Only warning. Rejected because the user decided exclusion is safer for the experiment.
  - Walking back the PR's commits to find the base. Possible, but it adds complexity and calls for a merge style that twenty rarely uses.

## 2026-12-10: Check context files at the pre-fix commit in `get_task_details` only
- **Decision:** For each path in `CandidateCriteria.context_file_paths` (currently `AGENTS.md` and `CLAUDE.md`), call `GET /contents/{path}?ref={pre_fix_sha}`. A 404 means the file is absent. Report the result as `context_files_at_pre_fix`, and add a warning if all of them are absent. The check is not run in `list_candidate_tasks`.
- **Reason:** If a task has no context files at its pre-fix commit, configs A and B are identical, so the task tells us nothing. Running the check per PR during discovery would add 2+ calls to every PR. Instead, tasks must be validated with `get_task_details` before use (see SPEC §4). The paths live in one place so `.claude/` and skills directories can be added later.
- **Alternatives:** Checking during discovery (more API calls). Checking against the local clone (that needs Stage 2's checkout logic, and `TARGET_REPO_PATH` is optional).

## 2026-12-10: Add `run_id` and `session_id` to the audit log; `audited()` is the single interception point
- **Decision:**
  - Every audit entry carries `session_id`, a uuid4 generated once per process at startup.
  - It also carries `run_id`, taken from `HARNESS_RUN_ID` and null if that is unset.
  - Every tool is registered through `audited()`, and Stage 4's OpenTelemetry span will be added there.
- **Reason:** Stage 4 will join audit entries to per-run traces. Having one interception point means observability is added without touching the tools. See SPEC §3, Stage 4.
- **Alternatives:** Adding OTel now. Rejected because it is out of scope and the conventions are still in Development status.

## 2026-12-10: Discover candidates from the `/pulls` list, not the Search API
- **Decision:** Page through `GET /pulls?state=closed&sort=updated&direction=desc` and stop once `updated_at < since`. That is safe because `updated_at` is never before `merged_at`. Closed PRs updated in the window count as inspected. PRs merged before `since` are skipped without being counted.
- **Reason:**
  - The Search API has a separate limit of 30 requests per minute and returns at most 1,000 results.
  - The list endpoint includes `merged_at` and `body`, so the cheap rejections need no extra call.
- **Alternatives:** Search with `is:merged merged:>=DATE`, which gives an exact window but has the limits above.

## 2026-12-10: Test-file detection and rejection order
- **Decision:**
  - A test file matches `*.test.ts`, `*.test.tsx`, `*.spec.ts` or `*.spec.tsx`, or has a `__tests__` directory segment.
  - Only the statuses added, modified, renamed and changed count. Removed tests do not.
  - A migration is any path, or rename source, with a `migrations` directory segment.
  - Each PR gets one reason, checked in this order: not merged, no closing reference, touches migrations, no test files, tests outside packages, tests in multiple packages, rebase merge.
  - All patterns live in `CandidateCriteria`.
- **Reason:** Each PR is counted once, so the rejection counts reported for the thesis are well defined, and the rules run cheapest first. GitHub paths are POSIX on every OS, so `PurePosixPath` is used.
- **Alternatives:** Counting every failing reason per PR, which makes the counts overlap and harder to report.

## 2026-12-10: Exclude PRs whose tests span several packages
- **Decision:** Reject them as `tests_in_multiple_packages`. This is settled, not an open question.
- **Reason:** The eval runner runs one package's tests, type check and lint. A task that crosses packages would need different tooling and makes the comparison noisier.

## 2026-12-10: Keeping secrets out of logs, errors and output
- **Decision:** Use several layers:
  - `SecretStr` for the token.
  - pydantic `hide_input_in_errors`.
  - A custom formatter that turns validation errors into `FIELD: message` and never includes the input. The chained exception is suppressed.
  - GitHub errors built from the method, path and GitHub's message only.
  - httpx logging at WARNING.
  - The audit writer scrubs known secret values.
  - Name-based redaction of arguments (token, secret, password, key).
- **Reason:** The brief requires that the token never appear in logs, exceptions, `repr` or tool output. Each layer covers a different way it could leak, and tests check each one.

## 2026-12-10: GET-only, enforced twice
- **Decision:**
  - `GitHubClient` has no method that takes an HTTP method, and it only ever calls `httpx.AsyncClient.get`.
  - A request event hook raises `ReadOnlyViolation` for any other method.
- **Reason:** It is a hard requirement. The hook still protects if someone later reaches into `_http`.

## 2026-12-10: Validate tool inputs inside the tool, not in the schema
- **Decision:**
  - Range checks (`limit` 1–100, `pr_number` ≥ 1) and the `since` date format are checked in the tool body, which raises `InputError`.
  - `expose_errors` wraps `audited`, so the audit log keeps the original error type, and turns expected errors into `ToolError` for the client.
- **Reason:** Schema constraints are enforced by MCPServer before the function runs, which means rejected calls would never reach the audit log. The thesis needs every call recorded.

## 2026-12-10: Relative paths resolve against the working directory
- **Decision:** `AUDIT_LOG_DIR` defaults to `data/audit`, and `.env` is read from the working directory. The Claude Code configuration uses `uv --directory <repo> run harness-lab-mcp`.
- **Reason:** It's simple and predictable, and `--directory` fixes the working directory for the MCP client.
- **Alternatives:** Resolving relative to the package location. Rejected because it is fragile with installed packages.

## 2026-12-10: Inspection cap is configured by environment variable
- **Decision:** The cap is set with an environment variable (now `MAX_PR_FILE_CHECKS`, see the newer entry above). The tool signature stays `list_candidate_tasks(since, limit)`.
- **Reason:** This keeps the tool contract the brief specified, and the cap is set by the experimenter, not chosen per call.

## 2026-12-10: Audit writes are synchronous appends
- **Decision:** `AuditLog.record` appends one line with a normal blocking `open()`/`write()`.
- **Reason:** It is one small write per tool call, next to multi-second GitHub calls, and keeps the order of entries simple. If that ever matters, it can move to `anyio.to_thread`.
