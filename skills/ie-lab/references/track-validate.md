# Track: Validate (Calibration, Paired Replay, DOE, and Simulation)

Use when the client's decision compares **A vs B**—such as downgrading a reviewer tier, changing a prompt/model/routing policy, reorganizing how agents are arranged (roles, phases, who sees whose output), or tuning WIP/retry caps—and observational data cannot settle causality.

## 1. Mandatory Entry Gate (G3 Walk-through & Purpose)

Before running fixtures, experiments, or simulations:

1. **Purpose-dependent validation:** State explicitly *which decision* this validation supports and what would flip the decision.
2. **As-Is baseline / reference mode:** Confirm you have an empirical baseline or reference mode from Diagnose/Monitor (or an operator-supplied target).
3. **Assumptions Document walk-through (G3):** Write `assumptions.md` covering fixture scope, blinding protocol, stopping rule, simplifying assumptions, and limitations, and walk through it with the client.
4. **Never fabricate parameters or thresholds:** Baseline rates, worst acceptable drop (`max_drop`), cluster size, ICC, and simulation distributions belong to the operator or verified telemetry.

## 2. Seeded-Defect Reviewer Calibration

Use before trusting a cheaper/faster reviewer with less oversight. Write a Python script (using `scipy.stats.beta` or exact binomial formulas; `uv run --extra stats` is available) inside the study folder:

- **Plan first:** Compute mathematically reachable **exact Clopper-Pearson intervals** (`two-sided alpha = 0.05` → 97.5% one-sided lower bound; `alpha = 0.10` → 95% one-sided lower bound) for 0–3 misses/FPs before building fixtures so the client picks a realistic sample budget.
- **Safety guard:** Keep seeded defects strictly on a local-only `doe/seed-*` branch behind a pre-push hook that refuses pushing `doe/seed-*`. Delete the branch after recording results.
- **Fixture hygiene:** Seed realistic P1 defects that pass formatting and typechecks across distinct failure modes; mix in clean diffs for false-positive rate; run reviewers blind with identical neutral prompts.
- **Honest scoring:**
  - On seeded `FAIL` items, record `defect_matched: true|false` (an unrelated nitpick `FAIL` counts as a miss + noise, not a catch).
  - Include `NO_VERDICT` in the seeded denominator (`overall_detection_rate = catches / seeded_total`).
  - Require at least **10 decided seeded items** across distinct failure modes before authorizing any tier downgrade (2/2 only has a ~16% 95% lower bound).
  - Calibration covers **only** the diff classes seeded; keep high-rigor review on uncovered classes (`db`, `auth`, cross-file invariants).

## 3. Paired Replay (Preferred for Prompts, Models, Reviewers, and Routing)

Unpaired live trials on PRs are dominated by task-difficulty variance. Whenever A and B can run on the exact same frozen tasks/diffs:

- Run both blind from fresh contexts, stratified by `diff_class`.
- Compute paired deltas (`candidate - baseline`), exact two-sided **McNemar p-value** on discordant pairs (`b`, `c`), and conservative paired CIs.
- **Small-`n` agreement trap:** Zero discordant pairs (`b = c = 0`) on a small fixture does **not** prove equivalence; report the sample-size-governed CI width alongside `max_drop`.
- **Organization-structure changes:** Hold models, prompts, and effort fixed in both arms so structure is the only factor. The unit of analysis is the root task (`root_session_id`), not child sessions. Before comparing outcomes, run a manipulation check per root: child counts by `spawn_role` and `depth` from `v_canonical_run`, and the spawning briefs (`spawned_by_tool_call_id` → `tool_call.input_blob_id`) to confirm each arm actually ran the intended structure (for example, independent judges were not given sibling outputs). Roots that ran the wrong structure are reported, not silently dropped.

## 4. Prospective Cluster-Aware 2-Arm Live Trial (DOE)

When inputs cannot be replayed identically:

- Restrict to one homogeneous stratum (block by `diff_class` and size), test one factor at a time, and hold the downstream reviewer/instrument fixed across both arms.
- **Match randomization unit to analysis unit:** PRs from the same agent cell share context. Inflate sample size by the **design effect `1 + (m - 1) * ICC`** (`m` = PRs per cell). Flag warnings when fewer than 6 clusters per arm (normal approximation unreliable) or fewer than 2 clusters per arm (cluster variance unestimable).
- **Pre-register one stopping rule** before data arrives: either a fixed sample tested once, or pre-registered Bayesian thresholds (`min_arm_samples`, `min_lift`, `stop_threshold`, `futility_threshold`). Repeated peeking on a fixed-sample test is invalid. Require zero regression in K3 Escape Rate.

## 5. Optional Discrete-Event Simulation (SimPy + CRN)

Use for explicit WIP cap (`CONWIP`), retry cap, or warm-pool comparisons (`uv run --extra sim` provides `simpy`):

- Fit service, CI, review, flake, and rework distributions strictly from verified telemetry (or explicit operator-supplied parameters documented in `assumptions.md`). Fail closed if required distributions are empty.
- Replay Policy A and Policy B on **Common Random Numbers (CRN)** so paired differences isolate policy effects.
- Check **reference mode reproduction** first (does the baseline twin reproduce observed lead times and rework?) and inspect `mean`/`p95` lead time, throughput, rework load, and `unresolved_items` together.
- Treat a simulated win as input to a bounded live trial, never as final proof (twins miss unmeasured contention like shared locks or context degradation at high WIP).
- For coupled multi-system sweeps (shared slot pools, operator `away_gap`, hold-time staleness rebase hazards, or parametric USL WIP sweeps), parameterize boundary contention and coherency strictly from measured telemetry or G3-approved `assumptions.md` per `references/boundary-systems.md`.
