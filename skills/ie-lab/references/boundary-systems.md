# Cross-Boundary Systems Lens (Coupled Execution, Coordination & Multi-Controller Analysis)

Load this reference alongside one or more lifecycle tracks (`Diagnose`, `Design`, `Validate`, `Monitor`, `Instrument`) whenever the client's problem spans interactions **across** multiple execution systems — parallel agents, orchestrator/harness, background daemons/GC, shared CI or DB slots, external queues, or intermittent human operator gaps (`away_gap`). Treat isolated single-agent self-work as one black-box block inside this lens; focus on **seams, shared resources, and cross-system delays**.

## 1. Coordination Dependency Map (`Flow / Sharing / Fit`)

Classify every cross-boundary symptom, delay, or failure into Malone & Crowston's three orthogonal dependency types so diagnosis maps directly to structural L1–L4 prescriptions:

| Dependency | Structure | Primary Diagnostic Signals | Preferred L1–L2 Coordination Mechanisms |
|---|---|---|---|
| **Flow** (Producer → Consumer) | Output of system A is an input or prerequisite for system B (`prerequisite`, `accessibility`, `usability`) | Distributed critical-path wait, dual-clock PCE, boundary asymmetry ($\rho$), hold-time staleness | Async decoupling buffer (staging/integration branch), evidence-first handoff, batch right-sizing, fail-closed precondition gate |
| **Sharing** (Multiple Actors → 1 Scarce Resource) | Competing subsystems share bounded capacity (DB/test slots, runners, WIP cap, quota pools, workspace dirs) | USL contention ($\alpha$-tax: `ci`/`lock`/`dispatch`/quota queue waits), multi-controller divergence | Single-owner lease + generation/fencing token, explicit CONWIP cap, quota-aware allocation (`jidoka allocate`), fast local pre-filter before shared pools |
| **Fit** (Multiple Actors → 1 Shared Artifact/State) | Concurrent activities produce parts that must cohere into one valid state (branch, schema, contract, repo) | USL coherency ($\beta$-tax: rebase/conflict rework, invalidated CI/warm-cache churn), scoped DSM overlap | Pre-land shared hubs/contracts sequentially (DSM `pre_land_targets`), vertical domain slicing, frozen seam types/contracts, serialized integration/merge queue |

## 2. Distributed Critical Path & Dual-Clock VSM PCE (Heterogeneous Timescales)

Mixing fast autonomous cycles (seconds–minutes: agent turns, hooks, CI) with intermittent human gaps (`away_gap`: tens of minutes to hours+) in one Value Stream Map collapses Process Cycle Efficiency ($\text{PCE}$) near zero and hides internal bottlenecks. Conversely, dropping `away_gap` hides real staleness damage that accrues while work sits held. Always split end-to-end work-item timelines (`item_kind = 'pr'` or root deliverable) into **two clocks**:

1. **Autonomous Envelope Clock (`away_gap` excluded):** Trace the unbroken critical-path DAG from task start/trigger to handoff-ready (e.g., PR ready for human merge or staging merge). Compute `PCE_auto = self_work_active_ms / autonomous_e2e_ms` and decompose boundary waits (`dispatch`, `delegation_straggler`, `ci_queue`, `ci_exec`, `lock`/slot wait, `review`, `coherency_rework`).
2. **Operator-Coupled Clock (`away_gap` included — Hold-Time Staleness):** Measure `hold_time_ms` across operator gaps, and quantify **staleness damage** rather than raw idle hours:
   - `base_drift_commits`: commits landed on the target base branch while the work item waited.
   - `stale_rework_rate(hold_bucket)`: empirical rate per hold-time band (e.g., `<30m`, `30m–2h`, `2h–8h`, `8h+`) that holding triggers a rebase/conflict, redundant CI rerun, context compaction, warm-pool eviction, or premature GC failure.
   - `held_wip_slot_hours`: worktrees, slots, or CONWIP capacity kept occupied while awaiting human action.

## 3. Operational USL Contention ($\alpha$) vs Coherency ($\beta$) Decomposition

- **Anti-pattern to reject:** Fitting parametric Universal Scalability Law $C(N) = \frac{N}{1 + \alpha(N-1) + \beta N(N-1)}$ via naive nonlinear regression on non-stationary episodic PR throughput vs concurrency $N$ is severely confounded by `diff_class`, `away_gap`, and model shifts.
- **Diagnose protocol (direct operational tax split):** Stratify work items by concurrent active WIP band $N(t)$ and `diff_class`, then directly measure wall time and rework tokens spent on:
  - **$\alpha$-tax (Sharing / Contention):** Queueing and serialization waits over shared capacity (`ci` queue wait, `lock`/slot wait, `dispatch`, rate-limit/quota throttling, review queue depth).
  - **$\beta$-tax (Fit / Coherency & Crosstalk):** Work that would not exist at $N = 1$ — rebase/conflict fix commits and turns, redundant CI/merge-gate reruns after peer merges advance base HEAD, warm-slot/cache evictions from concurrent schema churn, colliding edits across active worktrees, and cross-controller recovery retries.
- **Validate protocol:** Estimate parametric retrograde peak $N^* = \sqrt{(1 - \alpha)/\beta}$ only inside a controlled **SimPy CRN** WIP sweep calibrated from measured $\alpha$-tax and $\beta$-tax distributions, then confirm with a bounded live trial.

## 4. Multi-Controller Process-Model Divergence (STPA Extension & MAST `FM-4`)

When multiple asynchronous controllers read and mutate the same resource (workspace directory, git branch, DB/test slot, PR head, lockfile, quota pool), single-controller STPA misses races caused by **divergent state views and mismatched liveness signals**.

- **Design — Shared-Resource Multi-Controller Matrix:** Extend `references/track-design.md` §3 STPA by auditing every shared mutable resource across all acting controllers:
  - Required columns: `Resource` | `Controller` | `Read Signal (Process Model)` | `Write Action` | `Timescale` | `Blind-Spot Window` | `L1/L2 Fix`.
  - **Resolution priority:** Prefer **L1 Single Ownership + Explicit Lease / Generation Fencing Token** (never infer liveness indirectly from transient process working directories or stale caches when an owning controller exists; fence reused slots/resources with fresh generation IDs) plus **L2 Fail-Closed Precondition Checks** on both writer and reaper boundaries.
- **Diagnose — MAST `FM-4` (Cross-Controller & Environment Divergence):** Extend MAST (`FM-1`–`FM-3` in `references/track-diagnose.md`) for failures originating at the agent↔harness/daemon/infrastructure seam:
  - `FM-4.1` **Premature reclamation / stale liveness:** A GC, reaper, or cleanup controller deletes or recycles a live worktree, branch, or slot using an incomplete liveness signal.
  - `FM-4.2` **External state mutation / head mismatch:** Another controller mutates a shared branch, lock, schema, or PR head mid-flight, invalidating in-progress work or hooks.
  - `FM-4.3` **Unobserved side-effect / broken feedback loop:** A hook, daemon, CI job, or slot eviction fails or changes state without updating the parent controller's process model.

## 5. Boundary Asymmetry ($\rho$) & Non-Scalarized Transaction-vs-Holding Cost

- **Boundary Asymmetry Ratio ($\rho = \tau_{\text{consumer}} / \tau_{\text{producer}}$):** Quantify cadence mismatch across each seam:
  - $\rho \gg 1$ (fast producer → slow/intermittent consumer, e.g., minutes-scale agent → hours-scale operator `away_gap`): decouple with staging buffers, immutable evidence packs, and non-destructive lifecycle rules so held items do not block new work or trigger GC races.
  - $\rho \ll 1$ (slow holder → fast automated reaper/enforcer): replace heuristic grace timeouts with explicit L1 leases or fencing tokens.
- **Transaction vs Holding Cost Frontier (never scalarize into fake USD):** Compare candidate batch/handoff policies ($B_1$ vs $B_2$, e.g., single-PR direct merges vs batched integration merges) as **separate physical vectors**:
  - **Transaction vector $T$ (fixed per handoff/PR/batch):** gate/CI execution time, fixed review-round quota burn (tracking scarce pools separately), human context switches.
  - **Holding vector $H$ (grows with batch size × hold time):** conflict/rebase hazard (informed by DSM overlap), reviewer defect-escape risk on larger diffs (calibrated via `references/track-validate.md`), held WIP/slot saturation.
  - Choose on the Pareto frontier subject to hard safety floors (defect escape and irreversible risk tiers).

## 6. Cross-Boundary Validation, Monitoring & Correlation Guardrails

- **Validate (`references/track-validate.md` §5 SimPy CRN):** Parameterize shared-pool capacity (`lock`/slot count), operator `away_gap` service windows, and hold-time-dependent rebase/staleness hazard strictly from verified telemetry or G3-approved `assumptions.md`.
- **Monitor (`references/track-monitor.md`):** Track window `p50`/`p90` of `PCE_auto`, $\alpha$-tax share, $\beta$-tax share, `hold_time_staleness` rework rate, and **exact counts + offending IDs** of `FM-4` divergence incidents. Re-enter G1 Diagnose on any destructive `FM-4` incident against a live session or sustained $\beta$-tax rise across $\ge 2$ windows without an explanatory `model_shift`.
- **Instrument & MSA (`references/telemetry-schema.md`):** Prefer natural composite join keys (Tier 0) and minimal append-only boundary JSONL for ephemeral daemons (Tier 1) before introducing cross-tool `trace_id` propagation (Tier 2). Every cross-boundary telemetry study must report **`join_coverage_rate`** (fraction of in-scope work items linked across all relevant subsystems) and **`clock_skew_check`** (local host clock vs remote CI/PR UTC timestamps); fail closed when join coverage cannot support the claimed bottleneck. Alongside join keys, audit shared atomic schema alignment ($\mathrm{At}(\Sigma)$: e.g., `head_sha`, `diff_class`, `verdict`) and lossless faithful translation rules ($\tau, \Theta$) across joined boundaries so silently dropped or coarsened fields cannot corrupt cross-system conclusions.
