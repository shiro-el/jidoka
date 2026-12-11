# jidoka

Read this in [한국어](README.ko.md).

`jidoka` pairs a single **Industrial Engineering research lab skill (`ie-lab`)** with a thin, zero-dependency Python 3.11+ telemetry ingestion CLI (`~/.jidoka/sessions.db`).

Instead of locking agents into rigid analysis schemas or forcing them to run every metric blindly, `ie-lab` acts as an interactive IE lab: it frames the client's decision, constraints, and current system first, applies adaptive tollgates, routes only to the needed research track(s), and writes tailored Python/SQL analysis scripts directly against the repo, git/CI, and normalized SQLite telemetry.

## Architecture

### 1. Unified Agent Skill (`skills/ie-lab/`)

`ie-lab` handles software engineering research requests spanning agentic workflows, codebase architecture, CI/CD, review processes, and team delivery:

- **Adaptive Two-Gear Intake & Tollgates:**
  - *Light Gear:* 1-round conversational intake for quick checks and reversible explorations.
  - *Formal Gear:* 3-stage tollgates (`G1 Define` → `G2 Measure/As-Is` → `G3 Assumptions Walk-through`) with explicit client sign-off for architectural redesigns, irreversible changes, cross-epic audits, and experiments.
- **Evidence Hierarchy (Closed 7-Tag Set):** `[measured: <file>]` (inline study artifact required, telemetry/git/CI), `[derived]` (computed from measured inputs), `[cited: <source>]` (verified textbook/literature citation), `[observed-in-repo]` (code/config/hooks), `[user-reported]`, and `[inferred]`/`[hypothesis]`. Telemetry is optional; structural MSA witnesses (JSON with positive numeric scope counts) are required whenever citing telemetry-backed numbers.
- **Five Internal Research Tracks + Lens Index (1-hop `references/`):**
  - `Diagnose` — root-cause bottleneck, rework, KPI (K1–K5), MAST 14-mode Pareto, and L1–L4 prescriptions
  - `Design` — Need→Req→TPM, ≥ 2 alternatives, scoped DSM overlap, STPA/Bowtie, 3-tier risk authority, evidence-first handoff
  - `Validate` — G3 walk-through, seeded-defect Clopper-Pearson calibration, paired McNemar replay, cluster-aware DOE, SimPy CRN
  - `Monitor` — delay-justified longitudinal trends, model-mix shift annotations, exact safety-boundary violation lists, G1 re-intake triggers
  - `Instrument` — telemetry bootstrap, billing/pricing setup, operating context, unknown-harness discovery
  - `IE Lenses` (`references/ie-lenses.md`) — optional symptom→lens index (VOI/Decision Analysis, System Dynamics, Engineering Economics, FMECA, Markov/PERT, EWMA/CUSUM, Human–Automation) + 2-hop textbook verification via `[references].books_text_cache` / `books_dir`
- **Orthogonal Cross-Boundary Systems Lens (`references/boundary-systems.md`):** Loaded alongside any track for coupled multi-system studies — `Flow / Sharing / Fit` dependency map, dual-clock VSM PCE (`PCE_auto` + `hold_time_staleness`), operational USL ($\alpha$-tax vs $\beta$-tax), multi-controller process-model divergence (STPA matrix + MAST `FM-4`), and non-scalarized Transaction-vs-Holding cost frontiers.

### 2. Thin Data-Layer CLI (`jidoka`)

The CLI handles only what is tedious and error-prone to re-implement per session:

| Command | Purpose |
|---|---|
| `jidoka ingest` | Incrementally load Claude Code, Codex, Antigravity, T3 logs + T3 approval/dispatch waits, auto-discovered local git diffs, and opt-in GitHub PR/CI sync (`--github` / `[telemetry.github].repos`) into `~/.jidoka/sessions.db` with canonical views (`v_canonical_*`) |
| `jidoka path` | Print `~/.jidoka` home, database paths, and `last_sync` freshness timestamps |
| `jidoka sql "<query>"` | Run read-only SQL queries against `~/.jidoka/sessions.db` |
| `jidoka quota` | Probe or read live subscription quota remaining and reset windows (Claude, Codex, Antigravity) into `quota_snapshot` |
| `jidoka allocate` | Optimize model & cross-vendor reviewer allocation via OR-Tools (`--extra opt`): Mode A batch CP-SAT + Mode B reset-boundary pacing LP |
| `jidoka config` | Validate and print merged operator config + qualitative contexts (`operator.md`, `context.md`) |
| `jidoka workspace` / `jidoka init` | Resolve or opt-in (`--in-repo`) the project study workspace |
| `jidoka validate-study <dir>` | Stateless study artifact validation (`[measured: <file>]` & `[cited: <source>]` grounding, closed 7-tag evidence enum, structural telemetry MSA witness, Formal Gear structure) |
| `jidoka install-skills` / `validate-skills` | Install and validate Agent Skills (`~/.agents/skills`, `~/.claude/skills`), including static reference and CLI/SQL/config symbol parity |

## Installation

Python 3.11+ is required. The core CLI uses only the Python standard library.

```bash
uv pip install -e .
```

Optional extras for ad-hoc statistical analysis (`stats`), discrete-event simulation (`sim`), constraint/LP optimization (`opt`), and local development (`dev`):

```bash
uv sync --extra dev --extra stats --extra sim --extra opt
```

### Install the `ie-lab` Skill

```bash
jidoka install-skills --dry-run
jidoka install-skills
```

Use `--copy` instead of symlinks, `--target <dir>` for custom directories, or load the repo directly as a Claude Code plugin via `.claude-plugin/plugin.json`.

## Storage Layout (`~/.jidoka/`)

All state lives under `~/.jidoka/` (override with `JIDOKA_HOME`), with optional per-repo overrides in `<repo>/.jidoka/`:

```text
~/.jidoka/
  config.toml                  # operator-owned billing, pricing, telemetry, schedule
  operator.md                  # qualitative operator context
  sessions.db (+ raw.db)       # normalized multi-vendor telemetry & canonical views
  projects/<repo-slug>/
    context.md                 # repo operating context
    studies/<YYYY-MM-DD>-<slug>/
      charter.md               # Intake Packet, G1/G2 sign-off, routing & excluded tracks
      assumptions.md           # G3 assumptions document & walk-through log
      ...                      # custom Python/SQL scripts and study deliverables
```

## Quick Start

```bash
# 1. Load local agent logs into ~/.jidoka/sessions.db
jidoka ingest

# 2. Optional: enrich with git diff classes and GitHub metadata
jidoka ingest --git /path/to/repo --github-jobs jobs.json --github-prs prs.json

# 3. Inspect canonical views directly with read-only SQL
jidoka sql "SELECT source, count(*) FROM v_canonical_run WHERE is_bot = 0 GROUP BY source"

# 4. Invoke $ie-lab in your coding agent with your engineering question or decision
```

## Development

```bash
uv run pytest
uv run ruff check src tests
uv run jidoka validate-skills .
```
