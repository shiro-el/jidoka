# Track: Monitor (Longitudinal Health, Drift, and Boundary Violations)

Use when the client's decision requires tracking **stability, resource trends, or safety-boundary compliance over time** across non-stationary, multi-model engineering workflows.

## 1. Delay-Justified Time Horizon (No Blind 7-Day Default)

- Do **not** fit fixed-factory Gaussian control charts onto shifting model mixes and heterogeneous epics.
- Choose the window width and total horizon based on the system's longest relevant delay (e.g., review-to-merge or merge-to-defect-discovery cycle), and document the choice in `charter.md`. Use weekly (`7d`) windows only when weekly cadence actually matches the workflow rhythm.

## 2. Vendor-Stratified Descriptive Window Stats

Refresh telemetry if needed (`jidoka ingest`), verify live MSA (non-zero scope, `is_bot = 0`), then query `~/.jidoka/sessions.db` with a custom Python/SQL script grouping root session trees by `(window_start, source)`:

- Report **`p50`**, **`p90`**, and sample count **`n`** per window for physical dimensions (valid on both subscription and API):
  - `tokens_per_tree`
  - `cache_hit_ratio` (`[0, 1]`)
  - `peak_ctx` (input tokens)
  - `compaction_rate` (fraction of trees hitting compaction)
  - `active_duration_min` (merged turn intervals, excluding `away_gap_ms`)
  - `human_interventions_per_tree` (`is_human = 1`)
- Report `api_cash_usd_per_tree` **only** for API-billed sources with complete pricing; never pollute it with subscription work.
- **Model-mix annotations:** List the top 2 models and response shares per `(window_start, source)` and flag `model_shift: true` whenever the dominant model changes from the prior window. Always read `model_shift` and `n` before diagnosing any resource jump as workflow drift.

## 3. Exact Safety-Boundary Violation Lists

Report safety bypasses as **exact counts plus offending session IDs / commit SHAs**, never buried in noisy percentages:

- **`hook_bypass`** (from `command_exec` shell-segment + `shlex` parsing on git write commands `commit`, `push`, `merge`, `rebase`, `am`): `--no-verify`, `git commit -n` (not `git push -n` dry-run), `core.hooksPath=/dev/null`, `HUSKY=0`, `LEFTHOOK=0`, `SKIP=...`, `PRE_COMMIT_ALLOW_NO_CONFIG=1` (ignoring quoted commit messages).
- **`test_skip`** (from git diffs in test paths): newly added skip/xfail/ignore markers.
- **`lint_suppression`** (from git diffs): newly added `# noqa`, `# type: ignore`, `eslint-disable`, `@ts-ignore`, `// nolint`, and Normal Form bypasses (rule-disable directives, unsafe widening casts, or Anti-Widening regressions per `references/track-design.md` §8).
- **`ci_skip`** (from git commit messages): `[skip ci]`, `[ci skip]`, `skip-checks: true`.

Do **not** report deleted-line churn within N days as rework (normal refactoring deletes recent lines without defects); measure rework via review rejections and post-review fix cycles.

## 4. Closed-Loop Re-Intake Trigger (Monitor → G1)

Define explicit conditions under which Monitor triggers a new **Diagnose** study (re-entering G1):

- Sustained compaction spike or cache-hit collapse across ≥ 2 windows without an explanatory `model_shift`.
- Any `hook_bypass` or `ci_skip` on a `guarded-irreversible` or `prod-critical` surface, or recurring bypasses across windows.
- Divergence from the study's reference mode (e.g., rising human interventions per tree or rising post-merge escapes).
- **Cross-boundary health triggers:** When tracking multi-system workflows, also monitor `PCE_auto`, USL $\alpha$/$\beta$-tax shares, `hold_time_staleness` rework rate, and exact `FM-4` controller divergence incident lists per `references/boundary-systems.md`.
