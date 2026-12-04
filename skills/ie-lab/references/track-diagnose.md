# Track: Diagnose (Root-Cause Audit & Bottleneck Analysis)

Use when the client's decision requires explaining **why** an existing engineering workflow, architecture, or agentic delivery pipeline is slow, costly, flaky, or leaking defects.

## 1. Gemba First (Repo, CI, Git, and Telemetry)

Match your investigation to the client's symptom instead of running every metric blindly:

- **Architecture / codebase symptoms:** Inspect module boundaries, build/test scripts, CI workflow YAML, hooks, and recent git history (`git log --stat`, revert commits, hotfixes).
- **Telemetry-backed symptoms:** Refresh with `jidoka ingest` (and `--git` / `--github-jobs` / `--github-prs` if needed), run the live MSA check first, then write a study-specific Python/SQL script inside the study folder to compute only the metrics that answer the client's question.

## 2. Confounder-Free KPIs (Select Only What Fits the Problem)

- **K1 — Billing-Aware Resource Vector:** Keep physical dimensions separate (`uncached_in`, `cache_read`, `cw5m`, `cw1h`, `out`, `reasoning`, `cache_hit_ratio`, `human_interventions`). Compute priced API USD only when `unpriced_resp == 0` on API-billed sources; never mix subscription quota or human time into USD.
- **K2 — Fixed-Instrument Round-1 First-Pass Yield (R1 FPY):** Deduplicate by unique Round-1 work item (`PASS / (PASS + FAIL)`), report `decided_rate` and `NO_VERDICT` separately, stratify by `diff_class` (`db`, `logic`, `mechanical`, `unknown`), and check reviewer × diff-class overlap before comparing reviewers. When reviews happen via agent delegations rather than GitHub verdicts, inspect delegated review sessions directly.
- **K3 — Post-Review Defect Escape Rate:** Separate `pr` vs `commit` cohorts (`escaped_p0_p1 / observed_items`), and always state the observation window `[merged_at, observed_until]`.
- **K4 — Active Share & Away-Gap Separation:** Merge overlapping turn intervals per session; partition inter-turn pauses `>= operator.away_gap_minutes` into `away_gap_ms`. Remember active turn time still contains in-turn waits (long tools, hooks, synchronous CI watches).
- **K5 — Context Load & Compaction:** `peak_ctx` (p50/p90/max), `compaction_rate`, `cache_hit_ratio`, context growth slope across multi-PR reuse. Never drop low-token sessions with an arbitrary token floor.

### Anti-Metrics to Reject (Cite Only in Refuted Assumptions)

- Per-PR ratios (`$/PR`, `sessions/PR`, `tokens/PR`) — confounded by batch size and diff mix.
- Raw tool error rate (`tc_err_pct`) or tool calls per response — streetlight proxies, not defect yield.
- Wave/epic labels as task classes — waves mix DB migrations, logic edits, and mechanical renames.
- Single-vendor native cost across vendor shifts — unpriced share changes masquerade as savings.

## 3. Critical Path, Fork-Join, and Wait Decomposition

- **Critical path vs cumulative cell idle:** Only waits on the unbroken chain from start to merge lengthen delivery. Do not optimize off-critical-path idle first.
- **Parent-scoped Fork-Join stragglers:** Group parallel child waves strictly within `(root_session_id, parent_session_id)`. Wave completion equals `max_i T_i`. High `straggler_delay_ms` means adding more parallel workers will not speed up delivery—split the straggler slice or reduce its variance.
- **Empirical rework loops:** Measure actual extra rounds, tokens, and waits from `FAIL` verdicts; do not extrapolate steady-state `1/(1-p)` queueing curves onto finite episodic work.
- **5-bucket wait split:** `ci`, `review`, `approval`, `dispatch`, `lock` (plus `unattributed_idle_ms` disclosed in Coverage Notes).
- **Cross-boundary coupling:** When delays span agents, harness/daemons, CI/DB slots, or operator `away_gap`, pair this section with `references/boundary-systems.md` for dual-clock VSM PCE (`PCE_auto` + `hold_time_staleness`) and operational USL ($\alpha$-tax vs $\beta$-tax) decomposition.

## 4. MAST 14-Mode Failure Pareto (For Failed / Retried / Escalated Runs)

Classify each failure incident by its earliest causal structural mode (not anecdotal model blame):

- **FM-1 (Design & Spec):** `FM-1.1` Disobey task spec, `FM-1.2` Disobey role spec, `FM-1.3` Step repetition/polling, `FM-1.4` Loss of history/compaction, `FM-1.5` Unaware of termination.
- **FM-2 (Inter-Agent Misalignment):** `FM-2.1` Conversation reset, `FM-2.2` Fail to clarify, `FM-2.3` Task derailment, `FM-2.4` Information withholding in brief, `FM-2.5` Ignored other agent's input, `FM-2.6` Reasoning-action mismatch.
- **FM-3 (Verification & Termination):** `FM-3.1` Premature termination, `FM-3.2` No/incorrect verification, `FM-3.3` Weak verification.
- **FM-4 (Cross-Controller & Environment Divergence):** For failures at the agent↔harness/daemon/infra seam (premature reclamation, external head/state mutation, broken feedback loops), apply `FM-4.1`–`FM-4.3` in `references/boundary-systems.md`.

Quantify by both **incident count share** and **rework token / critical-path time share** to target the vital few (~80% of impact).

## 5. Attack the Premise & L1–L4 Prescriptions

- Before prescribing fixes, write the **strongest counter-argument** against each diagnosis (confounders, small `n`, missing telemetry). For disputed or high-stakes audits, dispatch isolated cross-vendor adversarial reviewers grounded on a frozen `grounding.md` (withhold independence credit if fewer than 3 distinct vendors or shared context).
- **Self-referential verification limit ($T3.2$):** Same-session/same-model self-verification reuses the same cognitive projection $P$; falsify conclusions only via external deterministic oracles (`jidoka validate-study`, executable tests/linters) or isolated cross-vendor review.
- When auditing maintainability ($V''$) or verification-gate closure, apply the $\mathcal{L}_{\text{struct}}$ table and Rice decision matrix in `references/track-design.md` §8 to identify defect classes that lower to $t \approx 0$ Normal Form gates.
- Rank fixes by the highest viable enforcement level and **impact × effort**:
  - **L1 Structure** (make the error unrepresentable; single owner; fresh context boundary; pre-staged setup)
  - **L2 Lint / Hook / Gate** (fail-closed deterministic check locally and in CI; prove it fails on the real past mistake)
  - **L3 Behavior Test** (regression test covering runtime behavior)
  - **L4 Written Rule** (last resort for pure judgment calls; state why L1–L3 cannot hold it)
- When observational logs lack `model × diff_class` overlap to settle a causal question, hand off to the **Validate** track rather than guessing.
