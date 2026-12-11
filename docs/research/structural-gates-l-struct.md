# Software-Factory Structural Gates ($\mathcal{L}_{\text{struct}}$ & Normal Form)

> Operator-specific software-architecture / type-system design note extracted from `skills/ie-lab/references/track-design.md` so the core IE skill stays focused on generalizable Industrial Engineering methods.

When designing code architecture, contracts, or verification pipelines for high-throughput agentic delivery, treat static structural invariants as zero-latency factory gates before investing in slower runtime or probabilistic checks:

1. **Kingman × Normal Form Placement Rule:** Before adding slow $t_{\text{CI}} > 0$ integration/E2E tests or probabilistic LLM review rounds (which raise variance $c_e^2$ and queue wait), determine whether the defect class is a discrete structural invariant and lower it to a $t_{\text{local}} \approx 0$ deterministic Normal Form check (type system, AST lint, or schema compiler) first.
2. **Six-Component $\mathcal{L}_{\text{struct}}(S) = 0$ Closure & Over-Constraint Boundaries** (require vector closure per component; never collapse into a weighted scalar score that invites Goodhart gaming):

| Component | Target Invariant ($\mathcal{L} = 0$) | Over-Constraint Boundary (Do Not Force) |
|---|---|---|
| **$\mathcal{L}_{\text{topo}}$** | Acyclic module dependency Poset (`SCC = 0`) and parametricity of core abstractions | Split layers only where change rate, trust boundary (PII/DB), or runtime boundary actually diverges |
| **$\mathcal{L}_{\text{state}}$** | State cardinality alignment (`\|T\| = \|D\|`): sum types + boundary refinement `parse: A -> B + E` | Keep product types for genuinely independent attributes (e.g., width × height, independent search filters) |
| **$\mathcal{L}_{\text{elim}}$** | Positive inclusion $I' \hookrightarrow I$ on owned closed unions; forbid `Exclude` subtraction and catch-all `default:` | Exempt external open code sets (HTTP status codes, third-party enums) and pure null-narrowing |
| **$\mathcal{L}_{\text{inj}}$** | Failure-cause → reason injectivity; forbid compound negative guard walls and collapsed generic errors that hide false-green tests | Permit intentional quotient only at outermost security/privacy edges (e.g., preventing account enumeration) |
| **$\mathcal{L}_{\text{kleisli}}$** | Single effect carrier (`Result<T, E>`) closed under composition; forbid mixing `throw` / out-of-band side channels | Do not wrap unrecoverable fatal process panics or framework-mandated top-level exception hooks |
| **$\mathcal{L}_{\text{comm}}$** | Unique factorization through one canonical generator $f$; eliminate dual-implementation drift | Do not introduce a generator when a simple `--check` parity verifier over one source of truth suffices |

3. **Rice's Theorem Decision Matrix:** Reject heuristic static detectors over arbitrary unrestricted code (typical 5–80% precision causes MSA collapse and rework amplification). Either:
   - **(a) Narrow syntax to a Normal Form $\mathcal{N} \subset \mathcal{C}$** where $P_{\text{syn}}(\mathrm{AST}) \implies P_{\text{sem}}$ is decidable at $t \approx 0$ with zero false negatives inside $\mathcal{N}$, or
   - **(b) Leave semantic/product judgments** whose syntactic restriction would over-constrain the domain to $t_{\text{CI}} > 0$ behavioral tests and reviews.
4. **Cross-Boundary Constraint Compilation & Anti-Widening:** When $\mathcal{L}_{\text{state}}$ crosses single-file AST boundaries, compile exact sum-type projections at every external edge (audit DB `CHECK` constraints for SQL 3VL `UNKNOWN` pass-through; validate HTTP/RPC with exact discriminated unions) and statically block **Anti-Widening** ($S \not\subsetneq T$) so internal code cannot flatten a refined sum type back into an unrefined product type.
