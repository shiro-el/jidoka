# IE Lens Index & 2-Hop Textbook Verification

Use this index during framing or track selection so problem-structuring IE methods outside the core track checklists are not overlooked. **Never force-fit a lens**—pick only what matches the client's decision and symptom.

## 1. Symptom → Lens → Textbook Reference

| Symptom / Decision Question | IE Lens | Primary Textbook Ref | Applicability Condition | Common Misuse |
|---|---|---|---|---|
| Should we buy more evidence (benchmark, trial, audit) before deciding? | **Decision Analysis & Value of Information (VOI)** | Clemen & Reilly Ch.3, Ch.12 (also Ch.16–17 MAU) | Discrete decision under uncertainty with actionable downside | Computing EVPI/EVSI when no option actually changes with the data |
| Conflicting multi-objective trade-offs (speed vs safety vs attention) | **Fundamental Objectives & Multi-Attribute Trade-offs** | Clemen & Reilly Ch.16–17; Blanchard & Fabrycky Ch.7 | Multiple non-commensurable objectives with priority order | Collapsing physical dimensions into fake linear USD weights |
| Policy fixes bounce back, oscillate, or worsen after a lag | **System Dynamics (Feedback Loops & Delays)** | Sterman Ch.5, Ch.11, Ch.17, Ch.21 | Endogenous feedback with material delays and accumulations | Treating symptoms as static independent regressions |
| Build vs buy, irreversible capex, deferral/staging value | **Engineering Economics & Real Options** | Park Ch.8, Ch.12–13; Clemen & Reilly Ch.13 | Sunk vs incremental costs, staged option value under uncertainty | Including sunk costs or ignoring option value of delaying commitment |
| Queue spikes, utilization cliffs, WIP cap sizing | **Factory Physics (Little's Law, Kingman VUT, CONWIP)** | Hopp & Spearman Ch.7–10, Ch.14 | Stable bottleneck with variability and explicit WIP boundary | Applying open-queue M/M/1 steady-state to short episodic bursts |
| Serial ramp-up/tail in multi-task DAGs or release plans | **PERT/CPM & Critical-Path Scheduling** | Hillier & Lieberman Ch.22; Hopp & Spearman Ch.15 | Precedence DAG with measurable duration/variance per node | Optimizing off-critical-path slack instead of critical-path span |
| Parallel merge conflicts, hidden module coupling | **Design Structure Matrix (DSM / MDM)** | Eppinger & Browning Ch.2, Ch.4, Ch.6, Ch.8 | Scoped target modules/processes with import or co-change edges | Building an unscoped whole-monorepo graph without lane boundaries |
| Unsafe autonomous action or multi-controller race | **STPA / STAMP & CAST** | Leveson Ch.8 (STPA), Ch.11 (CAST) | Feedback-controlled socio-technical loops with stale process models | Listing component failures while missing unsafe control actions |
| Component failure prioritization / fault trees | **FMECA & Reliability / FTA** | Blanchard & Fabrycky Ch.12; Hillier & Lieberman Ch.25 | Hardware/infra/pipeline components with countable failure modes | Multiplying ordinal RPN scores as if they were interval-scaled |
| Subtle drift detection in non-stationary streams | **EWMA / CUSUM & MSA Capability** | Montgomery SQC Ch.8–9 | Autocorrelation & model-shift breakpoints explicitly checked | Fitting Gaussian Shewhart charts onto shifting model mixes |
| Multi-step rework / retry state transitions | **Discrete/Continuous-Time Markov Chains & MDPs** | Hillier & Lieberman Ch.19, Ch.28; Ross Ch.4, Ch.6 | Memoryless or explicitly state-augmented transition probabilities | Assuming Markov property when context bloat depends on history |
| Nested/clustered or restricted-randomization experiments | **DOE (Blocking, Fractional Factorial, Split-Plot)** | Lawson Ch.4, Ch.6, Ch.8–9; Montgomery Ch.13–14 | Controlled factor manipulation with matched randomization unit | Treating clustered PRs from one agent cell as i.i.d. observations |
| Stochastic policy comparison (WIP, pools, retries) | **Discrete-Event Simulation & CRN** | Law Ch.5–6, Ch.9–11 | Verified input distributions and baseline reference mode | Skipping reference-mode validation or comparing independent seeds |
| Operator overload, alert fatigue, automation bias | **Signal Detection, Mental Workload & Human–Automation** | Wickens Ch.3, Ch.12–13; Niebel Ch.7 | Human-in-the-loop review, approval, or monitoring bottlenecks | Measuring human cost only as clock minutes while ignoring fatigue |
| End-to-end handoff bottlenecks & process redesign | **Qualitative & Quantitative BPM** | Dumas Ch.6–8 | Repeating multi-actor workflows with measurable cycle/wait split | Optimizing local step efficiency while expanding handoff queues |

## 2. Two-Hop Textbook Verification Protocol

**Trigger:** Do **not** read textbooks to "study" in the main context. Open the original text **only when a conclusion or recommendation depends on a specific formula, theorem, or applicability condition** you need to verify.

1. Read `[references].books_text_cache` (preferred) and `[references].books_dir` from `jidoka config`.
2. **If configured:**
   - Search `books_text_cache` with `rg` for the exact concept/section, then inspect only the matching excerpt (or delegate a read-only subagent so the main context stays clean).
   - Because `pdftotext` can drop math layout/ligatures, inspect the corresponding PDF page in `books_dir` as an image whenever exact equation symbols matter.
   - Cite verified derivations inline with `[cited: <Author> Ch.<n> p.<p>]`.
3. **If not configured (or book absent):** Continue without blocking; explicitly mark the derivation as unverified against the primary text (or tag `[inferred]` with falsification criteria).
