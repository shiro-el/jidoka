# Track: Design (Pre-Execution Systems & Architecture Design)

Use when the system, epic, architecture, or autonomous workflow is **not yet executed** (planning or redesign), especially before spawning parallel worktrees, changing DB/auth/infra, or enabling a new autonomous loop.

## 1. Requirements & Alternatives (WHATs First, HOWs Later)

Before proposing a single design:

1. **Need → Operational Requirements → TPMs:** Express the functional need, derive concrete operational requirements (mission, performance, deployment, lifecycle/rollback, availability), and define measurable Technical Performance Measures (TPMs) with priority order when TPMs conflict.
2. **At least 2 genuine alternatives:** Compare status quo / sequential baseline against candidate architectures or execution topologies. Do not smuggle a single preferred implementation in as the only option.
3. **Assumptions Document (Formal Gear):** Write `assumptions.md` (system boundaries, simplifying assumptions + rationale, dependencies, limitations) and walk through it with the client (G3) before finalizing the design.

## 2. Scoped Dependency & Overlap Analysis (DSM)

Before parallelizing work across lanes or worktrees, write a small Python script in the study folder to build a **scoped Dependency Structure Matrix (DSM)** over the epic's actual target paths (never an unscoped whole-monorepo graph):

- Extract static `import` edges (AST/regex) and recent git `cochange` edges (filtering out bulk commits).
- Identify:
  - **`import_cycles`**: strongly connected components in static imports.
  - **`shared_import_hubs`**: files imported by two or more candidate lanes (high merge-conflict surface).
  - **`cross_lane_cochange`**: file pairs in different lanes that frequently change together.
  - **`pre_land_targets`**: shared hubs, contracts, or cycle bridges that must land sequentially **before** fanning out parallel lanes.
- Keep high `cross_lane_cochange` files in the same lane unless their interface contract is frozen first.

## 3. STPA & Bowtie Pre-Mortem (For Irreversible Actions or New Autonomous Loops)

1. **Control structure:** List each controller (operator, coordinator, worker, CI, reviewer), its control actions, the feedback it relies on, and its process model (stale process models cause most unsafe actions).
2. **Unsafe Control Actions (UCA):** Check every control action across all 4 STPA classes: *Not provided*, *Provided unsafely*, *Wrong timing or order*, *Wrong duration*.
3. **Bowtie per hazard:**
   - Left side: minimal cut sets (smallest combinations of threat events causing the hazard) + preventive barriers (prefer L1 → L2 → L3).
   - Right side: mitigative barriers (canary, feature flag, tested backup/restore, down-migration).
   - Barrier degradation: what silently disables each barrier, and what check detects degradation.
4. **No single-point failures on irreversible hazards:** Every minimal cut set on an irreversible hazard must have effective order ≥ 2 (events + blocking preventive barriers + mitigative barriers).
5. **Multi-controller & cross-boundary seams:** When multiple asynchronous controllers share mutable resources (worktrees, branches, slots, PR heads) or cadences diverge across boundaries, extend STPA with the Shared-Resource Multi-Controller Matrix, `Flow / Sharing / Fit` dependency map, and non-scalarized Transaction-vs-Holding frontier in `references/boundary-systems.md`.

## 4. Three-Tier Risk Authority & Repository-Verified Barriers

Assign every hazard an enforceable risk tier and authority boundary:

| Risk Tier | Scope | Allowed Authority | Required Barriers |
|---|---|---|---|
| `reversible` | Local/branch changes easily reverted without data or external loss | `autonomous`, `gate-before-apply`, `human-only` | Deterministic `lint` / `test` |
| `guarded-irreversible` | Hard-to-undo state changes (schema migrations, cutovers, bulk writes) | `gate-before-apply`, `human-only` (`autonomous` forbidden) | Concrete, executable `verify_cmd`, `rollback_cmd`, or `hook_ref` verified to exist in the repo |
| `prod-critical` | Production deploys, destructive DDL, auth/security boundaries, external messages | `gate-before-apply`, `human-only` (`autonomous` forbidden) | Concrete repo-verified barriers + mandatory `human_approval: true` |

Reject generic prose barriers (`"git revert"`, `"manual rollback"`). Verify every referenced script, Makefile/justfile target, package script, or hook actually exists in the target repo.

## 5. Gate Sensitivity Without USD Scalarization

When comparing verification/review gate sequences with calibrated error rates `(alpha, beta)`:

- Never collapse human attention, wall-clock time, API cash, and rolling subscription quota into linear USD weights. Keep physical resource vectors separate.
- Under shared reviewer blind spots (`marginal` calibration), `prod(beta_i)` is only an optimistic independent benchmark; always report exact **Fréchet escape bounds** (`[max(0, sum(beta_i) - (k - 1)), min(beta_i)]`) alongside `beta_independent`.
- Use single-unit break-even sensitivity only when all costs genuinely share one natural unit.

## 6. Evidence-First Handoff

When handing off to workers/reviewers, require PRs to present **evidence before diff** to reduce automation bias: acceptance criteria + proving commands, gate outputs (including passing ones), barrier dry-run/rollback proof for touched hazards, and out-of-slice file changes.

## 7. Quota-Aware Model & Reviewer Allocation (OR-Tools `--extra opt`)

When allocating subscription quota pools across models and cross-vendor reviewers (considering remaining weekly `%`, reset deadlines, and active hours via `operator.quiet_hours`), use `jidoka quota` + `jidoka allocate` (`uv sync --extra opt`):

- **Two complementary modes:**
  - **Mode A (`batch`, CP-SAT):** Assigns a concrete set of tasks to `(impl_model, review_models)` under hard cross-vendor, distinct-reviewer, multi-pool weekly cap (e.g., shared `claude:all` + scoped `claude:fable`), 5-hour exhaustion, and per-vendor CONWIP constraints. On `INFEASIBLE`, report `infeasible_assumptions` (unsat core) directly rather than silently relaxing constraints.
  - **Mode B (`pacing`, GLOP LP):** Partitions `[now, horizon_end]` across exact vendor reset timestamps (including announced bonus resets via `--reset-event TARGET=ISO` or `plan.reset_events`) so pools resetting sooner are spent before spoilage while scarce far-from-reset pools are conserved. Emits per-segment routing shares, multi-cycle capacities, target daily burn rates, projected spoilage, and **shadow/bid prices** per pool.
- **Guardrails:**
  - Never collapse physical dimensions into USD weights; compare `quality_first` vs `balanced_pacing` Pareto profiles (`--quality-slack`) instead.
  - Supply burn rates (`pool_burn`) from `config.toml` `[quota.*]`, `jidoka quota --calibrate` (checking `stale_warning`), or G3-approved `assumptions.md`—never invent hidden numbers.
  - Pair static allocation with `Validate` track's **SimPy CRN** (`Optimize → Simulate`) when stochastic stragglers or rework risk matter.
