# Live check, 2026-12-11

The results of the Stage 1 live verification (see [SPEC.md](SPEC.md), Stage 1). The live check called the real GitHub REST API through the real MCP server, using an in-process client. No write requests were made. The token does not appear in this file, in the script output or in the audit log.

## Parameters

| Parameter | Value |
| --- | --- |
| Date | 2026-12-11 |
| Command | `uv run python scripts/live_check.py` (defaults) |
| Repository | `twentyhq/twenty` |
| `since` | `2026-09-01` |
| `limit` | 3 |
| `MAX_PR_FILE_CHECKS` | 200 |
| API version | `X-GitHub-Api-Version: 2022-11-28` (pinned) |
| Exit code | 0 |

## `list_candidate_tasks` results

| Measure | Value |
| --- | --- |
| `inspected` | 66 |
| Cap usage (`file_checks` / `max_file_checks`) | 5 / 200 |
| `stop_reason` | `limit_reached` |
| Candidates | 3 |

The search stopped once it had 3 candidates, which happened after 66 PRs, all among the most recently updated ones. **These counts therefore describe a sample of the most recently updated closed PRs. They are not a census of the whole window since 2026-09-01.**

Only 5 of the 66 PRs needed the per-PR files call, because 61 were rejected from list data alone.

### Rejections

Each PR counts once, under the first rule it fails. The PR numbers are in inspection order. For `no_closing_reference`, the first 10 of 60 are shown.

| Reason | Count | PR numbers |
| --- | ---: | --- |
| `not_merged` | 1 | #32843 |
| `no_closing_reference` | 60 | #32938, #32939, #33004, #32431, #33072, #33039, #33068, #33009, #32603, #33066, ... |
| `touches_migrations` | 0 | none |
| `no_test_files` | 2 | #32785, #33003 |
| `tests_outside_packages` | 0 | none |
| `tests_in_multiple_packages` | 0 | none |
| `rebase_merge` | 0 | none |

Check: 3 candidates + 63 rejections = 66 inspected.

### Candidates

| PR | Merged (UTC) | Package | Linked issue | Test files | Size |
| --- | --- | --- | --- | ---: | --- |
| #33025 | 2026-12-10 15:30 | twenty-server | #32675 | 2 | +223/−3 in 4 files |
| #32999 | 2026-12-10 14:13 | twenty-server | #32368 | 3 | +30/−2 in 6 files |
| #32998 | 2026-12-10 13:58 | twenty-server | #32714 | 1 | +46/−2 in 3 files |

## `get_task_details` on the first candidate (#33025)

PR #33025 is "fix(file-storage): send Content-MD5 on S3 DeleteObjects".

| Field | Value |
| --- | --- |
| `merge_commit_sha` | `a621efa805b9539d8155d05474948236b2c9bc9e` |
| `pre_fix_commit_sha` | `41d2596e551d841eb4aff71f2f15526adea73854` |
| `context_files_at_pre_fix` | `AGENTS.md`: true, `CLAUDE.md`: true |
| Linked issue | #32675, "S3 storage: bulk deletes fail on S3-compatible storage that requires Content-MD5" |
| Test files | 1 modified, 1 added (below) |
| Other files | 2 |
| Warnings | none |

Test files, both under `packages/twenty-server/src/engine/core-modules/file-storage/`:
- modified: `drivers/__tests__/s3.driver.spec.ts`
- added: `utils/__tests__/add-s3-content-md5-middleware.util.spec.ts`

## Rebase-merge heuristic

There was nothing to check by hand, because `rejected_prs.rebase_merge` was empty. The heuristic is still unvalidated against a real rebase merge.

## Pre-fix commit in the local clone

The check used the local clone `../twenty` (origin `twentyhq/twenty`). `TARGET_REPO_PATH` is not set in `.env`. Only read-only commands were used (`git cat-file`, `git ls-tree`, `git show`, `git diff-tree`). Nothing was checked out and no worktree was created.

| Check | Result |
| --- | --- |
| Merge commit's parents | exactly one, `41d2596e…`, the reported `pre_fix_commit_sha`. Its subject ends in `(#33025)`, as squash merges do |
| Added test `add-s3-content-md5-middleware.util.spec.ts` | absent at pre-fix, present at merge ✔ |
| Modified test `s3.driver.spec.ts` | blob `9abec8dd…` at pre-fix and `b6d1d27f…` at merge, so it differs ✔ |
| Pre-fix → merge diff | exactly the 4 files the API reported (2 tests, 2 sources) ✔ |

Observations that matter for Stage 2:
- At the pre-fix commit, `AGENTS.md` is a **symlink** (mode `120000`) to `CLAUDE.md`. `CLAUDE.md` is a regular file.
- This clone has `core.symlinks=false` (Windows). A checkout here would therefore write `AGENTS.md` as a small text file containing the string `CLAUDE.md`, not as a link.
- The pre-fix tree also contains a `.claude/` directory. It is not in `CandidateCriteria.context_file_paths` yet.

## API-version probe, authenticated (open question 2)

The probe sent `GET /repos/twentyhq/twenty/pulls/33025` with the token. `x-ratelimit-limit: 5000` confirms that the request was authenticated.

| Requested version | Status | `x-github-api-version-selected` | `merge_commit_sha` in payload |
| --- | --- | --- | --- |
| `2022-11-28` | 200 | `2022-11-28` | yes (`a621efa8…`) |
| `2026-03-10` | 200 | `2026-03-10` | **no** |

Without a token on 2026-12-10, GitHub served 2022-11-28 even when 2026-03-10 was requested. With the token it serves 2026-03-10, and that version does not include `merge_commit_sha`. The 2022-11-28 pin is therefore required, not just a precaution.
