# Intake Packet, Problem Framing, and Tollgates (G1–G3)

Load this reference when starting a new study. Intake is an **iterative conversation**, not a one-shot form: client problem statements usually start vague or disguised as a preferred solution.

## 1. Conversational Framing Techniques

- **Check observable facts before asking:** Before sending intake questions, run fast read-only probes for anything directly observable — e.g. `jidoka quota` (remaining subscription quota and regular reset windows), `jidoka config --repo <path>`, or repo/git status — and state those observed numbers up front. Only ask the client for unobservable context (such as an externally announced bonus reset, priorities, or human attention limits).
- **Symptom, not cause or solution:** If the client says *"We need to downgrade our reviewer"* or *"We need to split into 4 worktrees"*, treat that as a candidate alternative, not the problem statement. Ask what observable symptom triggered it.
- **Fundamental vs Means Objectives:** For every metric or goal the client mentions, ask *"Why is that important?"* until you separate **fundamental objectives** (what truly matters in this decision context) from **means objectives** (levers that affect them).
- **WHATs first, HOWs later:** Define the operational need and technical performance measures (TPMs) before debating implementation mechanisms.
- **Time Horizon & Reference Mode:** When the problem evolves over time, sketch the **reference mode** (historical behavior of key variables) and set the observation horizon to **several times the longest relevant delay** (e.g., review-fix-merge-escape cycle), rather than defaulting blindly to 7 days.
- **Explicit Boundary Cut:** Ask what is endogenous (we can change), exogenous (fixed constraint), and excluded (out of scope).

## 2. The 9-Item Intake Packet (`charter.md`)

For **Light Gear**, confirm items #1, #2, #4, #5, and #7–#8 concisely in one round.
For **Formal Gear**, complete all 9 items in `<workspace>/studies/<YYYY-MM-DD>-<slug>/charter.md` and get explicit client sign-off before analysis:

1. **Client & Decision Maker:** Who makes the decision, and whose behavior/workflow will actually change?
2. **Symptom-Based Problem Statement:** One quantitative sentence describing the observable symptom (no assumed root cause or prescribed solution).
3. **Objectives (Fundamental vs Means):** Fundamental objectives hierarchy + means levers + trade-off priority when objectives conflict.
4. **Decision Context & Alternatives:** What exact decision is being made, by when, and across which alternatives (at least 2, including status quo)?
5. **Constraints & Boundaries:** In-scope vs out-of-scope, irreversible boundaries, budgets/time/attention limits, and cross-system dependencies.
6. **Reference Mode & Time Horizon:** Key variables' historical trajectory (or expected behavior) and delay-justified time horizon.
7. **Current System (As-Is):** How the workflow/architecture actually runs today (verified via repo/CI/git/telemetry Gemba, not memory alone).
8. **Data, Observability & Measurement Validity:** Available evidence across the closed 7-tag hierarchy, known gaps, and telemetry MSA status (if telemetry is used).
9. **Success Chain & Routing Plan:** Need → Operational Requirements → TPMs (targets & stopping criteria), deliverable format, **selected track(s)**, and **unselected tracks with reasons**.

## 3. Three-Stage Tollgates (Formal Gear)

| Gate | Pass Criteria |
|---|---|
| **G1 — Define** | Intake #1–#6 drafted and confirmed by client: symptom-based statement, real decision maker, ≥ 2 alternatives, bounded scope, clear fundamental objectives. |
| **G2 — Measure / As-Is** | Intake #7–#8 verified from real repo/git/telemetry inspection. If telemetry is used, live MSA checks pass (non-zero scope, bot exclusion, billing/pricing coverage documented). Re-check charter scope against reality. |
| **G3 — Assumptions Walk-through** | Before running high-stakes designs, experiments, or simulations, write `assumptions.md` (system overview, process flow, simplifying assumptions + rationale, known limitations, data summary/sources) and **walk through it item-by-item with the client**. Pre-reading does not replace walk-through; fix omissions before executing. |

Gates are non-strict: discovering a data gap at G2 or a wrong boundary at G3 sends you back to update `charter.md`.

In `assumptions.md`, classify every assumption explicitly as either **`Unconditional`** (grounded directly in observed/measured facts or mathematics) or **`Conditional-on-H`** (held tentatively under an adopted premise $H$ — `Hold`, never truth assertion `Asr`), and require downstream recommendations to name every `Conditional-on-H` premise they depend on.

## 4. `charter.md` Template

```markdown
# Study Charter: <title>

- **Date:** YYYY-MM-DD
- **Gear:** Light | Formal
- **Client / Decision Maker:** ...
- **Decision & Deadline:** ...

## 1. Problem Statement (Symptom)
...

## 2. Objectives (Fundamental vs Means)
- **Fundamental:** ...
- **Means:** ...

## 3. Alternatives (≥ 2)
1. Status quo: ...
2. Candidate: ...

## 4. Constraints & Scope Boundary
- **In scope (endogenous):** ...
- **Fixed constraints (exogenous):** ...
- **Out of scope (excluded):** ...

## 5. Reference Mode & Time Horizon
...

## 6. As-Is & Evidence Sources
- Repo/CI observed: ...
- Git/GitHub: ...
- Telemetry (`sessions.db`): ...
- User-reported: ...

## 7. Success Criteria (Need → Requirements → TPMs)
...

## 8. Routing Plan
- **Selected tracks (in order):** ...
- **Not selected (and why):** ...

## Gate Sign-off Log
- G1 Define: [pending / approved YYYY-MM-DD]
- G2 Measure/As-Is: [pending / approved YYYY-MM-DD]
- G3 Assumptions Walk-through: [n/a / pending / approved YYYY-MM-DD]
```
