# Telemetry Schema, CLI Commands, and Measurement Traps

Load this reference whenever a study queries `~/.jidoka/sessions.db` or reads `~/.jidoka/config.toml`.

## 1. Thin Data-Layer CLI Commands

All commands emit JSON on stdout and diagnostics on stderr (`JIDOKA_HOME` overrides `~/.jidoka/`):

- `jidoka path` — Print `home`, `data_dir`, `sessions`, and `raw` DB paths.
- `jidoka workspace --repo <path>` — Resolve/create `~/.jidoka/projects/<repo-slug>/` (or `<repo>/.jidoka/` if opted in).
- `jidoka init --in-repo --repo <path>` — Opt a repo into `<repo>/.jidoka/`.
- `jidoka config --repo <path>` — Print merged config (`default` < `~/.jidoka/config.toml` < `<repo>/.jidoka/config.toml`) plus `contexts` (`~/.jidoka/operator.md`, repo `context.md`) with `stale` flags.
- `jidoka ingest [--repo <path>] [--t3-db <path>]` — Incrementally load Claude Code, Codex, and Antigravity logs into `~/.jidoka/sessions.db`. Never pass `--full` casually (it deletes and rebuilds the DB).
- `jidoka ingest --git <repo> [--github-jobs <path>] [--github-prs <path>] [--with-logs]` — Enrich `work_item`, `work_item_file`, `verdict`, `wait_interval`, and `defect_escape`. Note: passing enrichment flags alone skips agent log ingestion unless `--with-logs` is also passed.
- `jidoka sql "<query>"` — Execute a read-only SQL query against `sessions.db` (or open `file:<path>?mode=ro` from Python `sqlite3`).

## 2. Canonical SQLite Views & Tables (`sessions.db`)

Query the canonical views rather than raw vendor columns:

- **`v_canonical_run`**: `session_id`, `root_session_id`, `depth`, `source` (`claude`|`codex`|`agy`), `external_id`, `relation`, `parent_session_id`, `t3_thread_id`, `provider`, `model`, `workdir`, `repo`, `git_branch`, `is_bot`, `started_at`, `ended_at`.
- **`v_canonical_turn_interval`**: `turn_id`, `session_id`, `start_ms`, `end_ms` (falls back to latest model response), `end_source` (`explicit`|`inferred_response`), `status`, `trigger`, `is_human` (`1` for `human`/`sdk`, `0` for automated notifications/peer/parent messages).
- **`v_canonical_model_response`**: `response_id`, `session_id`, `turn_id`, `source`, `provider`, `model`, `created_at`, `uncached_in`, `cache_read`, `cw5m`, `cw1h`, `out`, `reasoning`, `native_cost_usd` (always `NULL` by design), `is_api_error`.
- **`v_canonical_session_coverage`**: `session_id`, `root_session_id`, `source`, `pr_link_count`, `file_edit_count`, `compaction_count`.
- **`v_canonical_work_item`**: `id`, `repo`, `repo_key`, `pr_number`, `item_kind` (`pr` if `pr_number > 0`, else `commit`), `diff_class` (`db`|`logic`|`mechanical`|`unknown`), `files`, `additions`, `deletions`, `merged_at`.
- **`v_canonical_session_work_item`**: `session_id`, `work_item_id` (links sessions to work items via `pr_link` and `wait_interval`).
- **Base enrichment & action tables**: `work_item_file(work_item_id, path)`, `wait_interval(session_id, work_item_id, start_ms, end_ms, bucket)` (`ci`|`review`|`approval`|`dispatch`|`lock`|`unknown`), `verdict(work_item_id, reviewer_model, round, verdict, p_level)`, `defect_escape(work_item_id, detected_at, severity, source, discovery_delay_ms)`, `command_exec`, `action`, `compaction`, `pr_link`.

## 3. Mandatory MSA Checks Before Trusting Telemetry

Before citing any telemetry number in a study, run a quick Python/SQL MSA check on your locked scope and report the results:

1. **Zero-item gate:** Verify `count(*) > 0` for the requested repo/time/root filter. Never report zero defects, zero cost, or zero waits from an empty filter.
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

## 4. Operator Config Schema (`~/.jidoka/config.toml`)

```toml
[telemetry]
bot_markers = []
t3_state_db = ""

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

[diff_classes]
# Optional per-repo custom path globs evaluated against work_item_file.
```
