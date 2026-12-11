# Telemetry Schema, CLI Commands, and Measurement Traps

Load this reference whenever a study queries `~/.jidoka/sessions.db`, reads `~/.jidoka/config.toml`, or uses Netdata host metrics.

## 1. Thin Data-Layer CLI Commands

All commands emit JSON on stdout and diagnostics on stderr (`JIDOKA_HOME` overrides `~/.jidoka/`):

- `jidoka path` — Print `home`, `data_dir`, `sessions`, `raw` DB paths, and `last_sync` freshness timestamps from `meta`.
- `jidoka workspace --repo <path>` — Resolve/create `~/.jidoka/projects/<repo-slug>/` (or `<repo>/.jidoka/` if opted in).
- `jidoka init --in-repo --repo <path>` — Opt a repo into `<repo>/.jidoka/`.
- `jidoka config --repo <path>` — Print merged config (`default` < `~/.jidoka/config.toml` < `<repo>/.jidoka/config.toml`) plus `contexts` (`~/.jidoka/operator.md`, repo `context.md`) with `stale` flags.
- `jidoka ingest [--repo <path>] [--t3-db <path>] [--if-idle] [--no-git] [--no-github]` — Incrementally load Claude Code, Codex, and Antigravity logs, extract T3 `approval`/`dispatch` waits, incrementally enrich discovered local git repos, and (when `[telemetry.github].repos` is configured) incrementally sync GitHub PRs and Actions `?filter=all` jobs via `gh`. `--if-idle` exits `0` with `{"skipped": "locked"}` if another ingest holds the lock. Never pass `--full` casually (it deletes and rebuilds the DB).
- `jidoka ingest --git <repo> | --github | --github-repo <owner/repo> | --github-jobs <path> | --github-prs <path> | --boundary-events <path> [--with-logs]` — Run targeted git, GitHub, or Tier 1 boundary JSONL enrichment (pass `--with-logs` to also ingest agent logs in the same run).
- `jidoka sql "<query>"` — Execute a read-only SQL query against `sessions.db` (or open `file:<path>?mode=ro` from Python `sqlite3`).
- `jidoka netdata` — List charts and dimensions from the Netdata Agent at `127.0.0.1:19999`. Add `--chart <id>` to read a series.
- `jidoka quota [--source claude|codex|agy] [--cached] [--no-store] [--calibrate]` — Probe live subscription quota remaining and reset windows from Claude (`stream-json` `get_usage`), Codex (`app-server` `account/rateLimits/read`), and Antigravity (`agy -p "/usage"`), store snapshots in `quota_snapshot`, and optionally estimate current-window burn rates.
- `jidoka allocate --plan <path> [--mode auto|batch|pacing|both] [--live|--cached] [--reset-event TARGET=ISO]` — Solve Mode A batch assignment (CP-SAT) and/or Mode B multi-period reset-boundary pacing (GLOP LP, supporting announced extra resets) with optional `--extra opt` (`ortools`).
- `jidoka validate-study <study-dir>` — Stateless validation of a study directory: verifies inline artifact grounding for `[measured: <file>]` and `[cited: <source>]`, closed 7-tag evidence enum (`measured`, `derived`, `cited`, `observed-in-repo`, `user-reported`, `inferred`, `hypothesis`), structural telemetry MSA witness JSON with positive numeric in-scope counts, and Formal Gear `assumptions.md` / excluded tracks.

### Netdata Host Metrics

Netdata retains all series its collectors produce in its own time-series database. Choose the charts, dimensions, and aggregation when analyzing a study. Read chart units, available dimensions, and retention bounds from the catalog. Large results return an `output` file path. Use `--output` to save the query result directly in the study directory.

```sh
jidoka netdata --chart system.cpu --after=-300 --points=300 --tier=0
```

For a reproducible join, use absolute Unix seconds in `--after` and `--before` and convert Netdata sample timestamps to the millisecond time base of `sessions.db`. Confirm the execution host from independent evidence before joining by host and overlapping time. The current session schema has no execution-host key. Record unmatched runs and uncovered intervals, including null samples and retention gaps.

Check the returned `view_update_every` and `db_points_per_tier` before interpreting short waits or spikes. Host-wide measurements show conditions during a run. Attributing resource consumption to an individual run requires process or cgroup measurements linked to that run.

## 2. Canonical SQLite Views & Tables (`sessions.db`)

Query the canonical views rather than raw vendor columns:

- **`v_canonical_run`**: `session_id`, `root_session_id`, `depth`, `source` (`claude`|`codex`|`agy`), `external_id`, `relation`, `parent_session_id`, `t3_thread_id`, `provider`, `model`, `workdir`, `repo`, `git_branch`, `is_bot`, `started_at`, `ended_at`, `spawned_by_tool_call_id` (the `Agent`/`Task`/`delegate_task` call that spawned this session; T3 children are linked via the call output's `childThreadId`), `spawn_tool`, `spawn_role` (`delegate_task` input `role` such as `implementation`/`review`/`research`, else the Claude `agent_type`).
- **`v_canonical_turn_interval`**: `turn_id`, `session_id`, `start_ms`, `end_ms` (falls back to latest model response), `end_source` (`explicit`|`inferred_response`), `status`, `trigger`, `is_human` (`1` for `human`/`sdk`, `0` for automated notifications/peer/parent messages).
- **`v_canonical_model_response`**: `response_id`, `session_id`, `turn_id`, `source`, `provider`, `model`, `created_at`, `uncached_in`, `cache_read`, `cw5m`, `cw1h`, `out`, `reasoning`, `native_cost_usd` (always `NULL` by design), `is_api_error`.
- **`v_canonical_session_coverage`**: `session_id`, `root_session_id`, `source`, `pr_link_count`, `file_edit_count`, `compaction_count`.
- **`v_canonical_work_item`**: `id`, `repo`, `repo_key`, `pr_number`, `item_kind` (`pr` if `pr_number > 0`, else `commit`), `diff_class` (`db`|`logic`|`mechanical`|`unknown`), `files`, `additions`, `deletions`, `merged_at`, `head_branch`, `head_sha`.
- **`v_canonical_session_work_item`**: `session_id`, `work_item_id` (links sessions to work items via `pr_link` and `wait_interval`).
- **`v_canonical_quota_latest`**: latest `quota_snapshot` per (`source`, `scope`, `window_id`) with `id`, `captured_at_ms`, `source`, `scope`, `window_id`, `kind`, `window_mins`, `used_pct`, `remaining_pct`, `resets_at_ms`, `plan_type`, `reset_credits`.
- **`v_canonical_pr_agent_actions`**: agent-executed PR review/comment actions across CLI (`gh pr comment`, `gh pr review`, `gh api .../pulls/.../(comments|reviews)`) and MCP tools (`pull_request_review`, `pull_request_respond`, `pull_request_comment`), with `channel`, `session_id`, `action_id`, `tool_call_id`, `ts_ms`, `repo`, `action_kind`, `payload` (used to separate agent-authored comments posted under the human GitHub token from true human reviews; remaining unmatched comments give an upper bound on human review volume).
- **Base enrichment & action tables**: `work_item`, `work_item_file(work_item_id, path)`, `work_item_commit(repo_key, sha, work_item_id, subject, committed_at_ms)`, `wait_interval(session_id, work_item_id, start_ms, end_ms, bucket)` (`ci`|`review`|`approval`|`dispatch`|`lock`|`unknown`; note `approval` waits are nested inside `v_canonical_turn_interval` and must not be added on top of turn wall time), `boundary_event(ts_ms, controller, event, resource_kind, resource_id, session_id, work_item_id, workdir, branch, pr_number, head_sha, wait_ms, outcome, reason)`, `verdict(work_item_id, reviewer_model, round, verdict, p_level)` (populated from both GitHub reviews and ingested review/audit session verdicts), `defect_escape(work_item_id, detected_at, severity, source, discovery_delay_ms)` (`integration`|`hotfix`|`incident`|`post_merge_fix`), `quota_snapshot`, `command_exec`, `action`, `compaction`, `pr_link`.

## 3. Mandatory MSA Checks Before Trusting Telemetry

Before citing any telemetry number in a study, run a quick Python/SQL MSA check on your locked scope, persist the witness in a study JSON artifact (e.g. `"msa": {"zero_item_gate": "PASS", "sessions": ..., "bot_runs": 0, "unknown_diff_class_share": ..., "unknown_wait_bucket_share": ...}` so `jidoka validate-study` can check structural presence and positive numeric scope counts), and report the results:

1. **Zero-item gate & `unknown` classification share:** Verify `count(*) > 0` for the requested repo/time/root filter (never report zero defects, zero cost, or zero waits from an empty filter) and disclose the fraction of in-scope items falling into `diff_class = 'unknown'` or `wait_interval.bucket = 'unknown'`.
2. **Bot & notification hygiene:** Filter `is_bot = 0` for delivery studies (unless explicitly auditing bots) and count real human interventions using `is_human = 1`.
3. **Billing & pricing coverage:** Read `[billing]` and `[pricing]` from `jidoka config`. Unconfigured sources are `unknown` (never assume API). Never compute cross-vendor USD totals or dollar deltas if any non-zero API token bucket is unpriced (`unpriced_resp > 0`). Keep subscription sources separate from API cash.
4. **Known telemetry traps to guard against:**
   - **5m vs 1h cache writes:** `v_canonical_model_response` already splits `cw5m` and `cw1h`. Price them separately; never double-count `cw1h`.
   - **Reasoning tokens:** Where reported, `out` already includes `reasoning`; never add `reasoning` on top of `out`.
   - **Cross-vendor cache volume:** Never compare raw `cache_write` volumes across vendors; accounting rules differ.
   - **Turn overlaps & planner inflation:** Merge overlapping `[start_ms, end_ms]` turn intervals per session. Never sum Antigravity `tool_call.duration_ms` for wall time (parallel planner calls overlap).
   - **GitHub Actions rerun illusion:** Workflow-level `created_at` stays stuck at attempt 1 on reruns; always ingest Jobs API `?filter=all`.
   - **Push-echo decoy:** Never substring-grep tool payloads for `git push` or lock names (matches prompts, `grep`, and echoes). Inspect executed `command_exec` rows or structured lock logs.
   - **PR vs commit cohorts:** Separate `item_kind = 'pr'` from `item_kind = 'commit'` in escape denominators.
   - **`NO_VERDICT` separation:** Never fold `NO_VERDICT` into `PASS`. Report `PASS / (PASS + FAIL)` alongside `decided_rate`.
5. **Cross-boundary correlation & MSA (when joining multiple execution systems):**
   - **Tier 0 (Natural Composite Join Keys — use first):** Enable `[telemetry.github].repos` for `ci`/`review` waits, then correlate via three existing natural keys instead of requiring a global `trace_id`: (a) **Work-Item Key** `(repo_key, pr_number, head_sha)` linking `pr_link`, `work_item`, `work_item_commit`, GitHub Jobs, and `defect_escape`; (b) **Workspace Key** `(workdir, git_branch, [start_ms, end_ms])` linking `session`, T3 `worktreePath`, GC, and slot leases; (c) **Lineage Key** `(root_session_id, t3_thread_id, run_id)` linking coordinator, delegated children, and `approval`/`dispatch` waits.
   - **Tier 1 (Ephemeral Daemon Boundary JSONL):** For controllers absent from agent/GitHub logs (e.g., worktree GC, DB slot pools, hook failures), emit minimal append-only JSONL rows (`ts_ms`, `controller`, `event`, `resource_kind`, `resource_id`, `workdir`, `branch`, `pr_number`, `head_sha`, `wait_ms`, `outcome`, `reason`) and map positive lock/slot waits to `wait_interval(bucket='lock')`.
   - **Tier 2 (Explicit Correlation Propagation):** Introduce cross-tool env `correlation_id` propagation only when Tier 0+1 leaves unmatched boundary coverage too high for the study decision.
   - **Required Boundary MSA Gates:** Always report **`join_coverage_rate`** (fraction of in-scope work items linked across all relevant subsystems) and **`clock_skew_check`** (local host timestamps vs remote CI/PR UTC timestamps) before claiming a cross-boundary bottleneck; fail closed if coverage is insufficient.

## 4. Operator Config Schema (`~/.jidoka/config.toml`)

```toml
[telemetry]
bot_markers = []
t3_state_db = ""

[telemetry.git]
auto = true
lookback_days = 0                # 0 = full history on initial scan

[telemetry.github]
repos = []                       # opt-in "owner/repo" slugs synced via `gh`
lookback_days = 30               # initial backfill window
overlap_days = 7                 # CI rerun overlap window
max_runs = 200                   # max completed workflow runs checked per sync

[telemetry.boundary]
files = []                       # optional append-only boundary JSONL paths ingested automatically

[operator]
timezone = ""
quiet_hours = []
away_gap_minutes = 0             # separates offline/sleep gaps from workflow idle

[billing.sources.claude]
mode = "subscription"            # "api" | "subscription" | "unknown"
effective_from = "2026-01-01"    # optional ISO date
weekly_usd = 50.0                # optional (or monthly_usd)

[pricing."<api-model-id>"]
# USD per 1M tokens. Unknown keys are rejected by `jidoka config`.
input = 0.0
cache_read = 0.0
cache_write_5m = 0.0
cache_write_1h = 0.0
output = 0.0

[pricing_meta."<api-model-id>"]
source_url = "https://vendor.example/pricing"
updated_at = "2026-01-01"
tier = "standard"
context_band = "<=200k"

[quota."<subscription-model-id>"]
weekly_quota_pct_per_1m = 0.0    # or per-bucket rates, not both

[budgets]
# Optional physical caps per resource dimension (never USD-scalarized).

[gate_profiles]
# Optional operator-defined gate profile defaults.

[diff_classes]
# Optional per-repo custom path globs evaluated against work_item_file.

[references]
books_dir = ""                   # optional local textbook PDF root (for 2-hop equation page checks)
books_text_cache = ""            # optional extracted .txt cache for fast rg search
```
