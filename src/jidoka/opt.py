from __future__ import annotations

import datetime as dt
import json
import math
import sqlite3
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jidoka.errors import StorageError, UsageError
from jidoka.telemetry.base import ms
from jidoka.telemetry.quota import (
    WEEK_MINS,
    QuotaWindow,
    effective_hours_between,
    effective_hours_in_window,
)

PCT_SCALE = 1000
PENALTY_SCALE = 1000


def _import_ortools():
    try:
        from ortools.linear_solver import pywraplp
        from ortools.sat.python import cp_model
    except ImportError as e:
        raise UsageError(
            'OR-Tools is not installed; install optional optimization dependencies with `uv sync --extra opt`'
        ) from e
    return cp_model, pywraplp


def _iso_from_ms(ts_ms: int | None) -> str | None:
    if ts_ms is None:
        return None
    return dt.datetime.fromtimestamp(ts_ms / 1000.0, tz=dt.UTC).isoformat().replace('+00:00', 'Z')


@dataclass(frozen=True)
class ResetEvent:
    target: str
    at_ms: int
    refill_pct: float = 100.0
    reason: str | None = None


@dataclass(frozen=True)
class QuotaPool:
    pool_id: str
    source: str
    scope: str
    remaining_pct: float
    resets_at_ms: int | None
    effective_hours_left: float
    cycle_effective_hours: float
    protection_pct: float = 0.0
    five_hour_remaining_pct: float | None = None
    max_concurrency: int | None = None
    extra_resets: tuple[tuple[int, float], ...] = ()

    @property
    def usable_pct(self) -> float:
        return max(0.0, self.remaining_pct - self.protection_pct)

    def future_resets(self, now_ms: int) -> list[tuple[int, float]]:
        by_ts: dict[int, float] = {}
        if self.resets_at_ms is not None and self.resets_at_ms > now_ms:
            by_ts[self.resets_at_ms] = 100.0
        for at_ms, refill in self.extra_resets:
            if at_ms > now_ms:
                by_ts[at_ms] = max(by_ts.get(at_ms, 0.0), float(refill))
        return sorted(by_ts.items(), key=lambda kv: kv[0])


@dataclass(frozen=True)
class ModelSpec:
    id: str
    vendor: str
    tier: str = 'core'
    eligible_roles: frozenset[str] = field(default_factory=frozenset)
    role_penalty: dict[str, float] = field(default_factory=dict)
    pool_burn: dict[str, dict[str, float]] = field(default_factory=dict)
    five_hour_burn: dict[str, dict[str, float]] = field(default_factory=dict)
    latency_min: float | None = None

    def burn_for(self, role: str) -> dict[str, float]:
        if role in self.pool_burn:
            return self.pool_burn[role]
        return self.pool_burn.get('*', {})

    def five_hour_burn_for(self, role: str) -> dict[str, float]:
        if role in self.five_hour_burn:
            return self.five_hour_burn[role]
        return self.five_hour_burn.get('*', {})

    def penalty_for(self, role: str) -> float:
        if role in self.role_penalty:
            return float(self.role_penalty[role])
        return float(self.role_penalty.get('*', 0.0))

    def can_serve(self, role: str) -> bool:
        return not self.eligible_roles or role in self.eligible_roles


@dataclass(frozen=True)
class BatchTask:
    id: str
    impl_role: str
    review_role: str | None = None
    review_seats: int = 1
    size_weight: float = 1.0
    require_cross_vendor: bool = True
    require_distinct_review_vendors: bool = True
    fixed_impl: str | None = None
    fixed_reviews: tuple[str, ...] = ()
    concurrent: bool = True


@dataclass(frozen=True)
class WorkloadDemand:
    id: str
    impl_role: str
    tasks_per_active_day: float
    review_role: str | None = None
    review_seats: int = 1
    require_cross_vendor: bool = True


def pools_from_quota_windows(
    windows: list[QuotaWindow],
    now_ms: int,
    *,
    timezone: str | None = None,
    quiet_hours: list[str] | tuple[str, ...] = (),
    protection_by_pool: dict[str, float] | None = None,
    default_protection_pct: float = 0.0,
    max_concurrency_by_source: dict[str, int] | None = None,
) -> dict[str, QuotaPool]:
    """Build weekly QuotaPool objects from canonical QuotaWindow snapshots (with 5h overlay if present)."""
    prot = protection_by_pool or {}
    conc = max_concurrency_by_source or {}

    weekly_by_pool: dict[str, QuotaWindow] = {}
    session_by_pool: dict[str, QuotaWindow] = {}
    for w in windows:
        if w.kind == 'weekly':
            weekly_by_pool[w.pool_id] = w
        elif w.kind == 'session':
            session_by_pool[w.pool_id] = w

    pools: dict[str, QuotaPool] = {}
    for pid, w in sorted(weekly_by_pool.items()):
        cycle_eff = effective_hours_in_window(
            w.window_mins or WEEK_MINS, now_ms, timezone=timezone, quiet_hours=quiet_hours,
        )
        if w.resets_at_ms is not None and w.resets_at_ms > now_ms:
            eff_left = effective_hours_between(now_ms, w.resets_at_ms, timezone=timezone, quiet_hours=quiet_hours)
        elif w.resets_at_ms is None:
            eff_left = cycle_eff
        else:
            eff_left = 0.0
        sess = session_by_pool.get(pid)
        pools[pid] = QuotaPool(
            pool_id=pid,
            source=w.source,
            scope=w.scope,
            remaining_pct=w.remaining_pct,
            resets_at_ms=w.resets_at_ms,
            effective_hours_left=eff_left,
            cycle_effective_hours=max(cycle_eff, 1e-6),
            protection_pct=float(prot.get(pid, prot.get(w.source, default_protection_pct))),
            five_hour_remaining_pct=sess.remaining_pct if sess is not None else None,
            max_concurrency=conc.get(w.source),
        )
    return pools


def apply_reset_events(
    pools: dict[str, QuotaPool],
    events: list[ResetEvent],
    now_ms: int,
    *,
    timezone: str | None = None,
    quiet_hours: list[str] | tuple[str, ...] = (),
) -> tuple[dict[str, QuotaPool], list[dict[str, Any]]]:
    """Attach announced/extra reset events to matching pools (by pool_id or source) and refresh time-to-reset."""
    if not events:
        return dict(pools), []

    extra_by_pool: dict[str, list[tuple[int, float]]] = {pid: list(p.extra_resets) for pid, p in pools.items()}
    ignored_past: list[dict[str, Any]] = []

    for ev in events:
        matched = [pid for pid, p in pools.items() if pid == ev.target or p.source == ev.target]
        if not matched:
            known = sorted(set(pools) | {p.source for p in pools.values()})
            raise UsageError(
                f'reset event target {ev.target!r} matched no pool (known targets: {", ".join(known)})'
            )
        if ev.at_ms <= now_ms:
            ignored_past.append({
                'target': ev.target,
                'at': _iso_from_ms(ev.at_ms),
                'reason': ev.reason,
                'status': 'ignored_past',
            })
            continue
        for pid in matched:
            extra_by_pool[pid].append((ev.at_ms, ev.refill_pct))

    updated: dict[str, QuotaPool] = {}
    for pid, p in pools.items():
        extras = tuple(sorted(set(extra_by_pool[pid])))
        candidate = QuotaPool(
            pool_id=p.pool_id,
            source=p.source,
            scope=p.scope,
            remaining_pct=p.remaining_pct,
            resets_at_ms=p.resets_at_ms,
            effective_hours_left=p.effective_hours_left,
            cycle_effective_hours=p.cycle_effective_hours,
            protection_pct=p.protection_pct,
            five_hour_remaining_pct=p.five_hour_remaining_pct,
            max_concurrency=p.max_concurrency,
            extra_resets=extras,
        )
        future = candidate.future_resets(now_ms)
        if future:
            eff_left = effective_hours_between(now_ms, future[0][0], timezone=timezone, quiet_hours=quiet_hours)
        else:
            eff_left = p.effective_hours_left
        updated[pid] = QuotaPool(
            pool_id=candidate.pool_id,
            source=candidate.source,
            scope=candidate.scope,
            remaining_pct=candidate.remaining_pct,
            resets_at_ms=candidate.resets_at_ms,
            effective_hours_left=eff_left,
            cycle_effective_hours=candidate.cycle_effective_hours,
            protection_pct=candidate.protection_pct,
            five_hour_remaining_pct=candidate.five_hour_remaining_pct,
            max_concurrency=candidate.max_concurrency,
            extra_resets=candidate.extra_resets,
        )
    return updated, ignored_past


def _pool_scarcity_weight(pool: QuotaPool) -> int:
    """Higher weight when far from reset and low remaining headroom (prefers burning soon-resetting abundant pools)."""
    eff_h = max(pool.effective_hours_left, 1.0)
    usable = max(pool.usable_pct, 0.5)
    return max(1, int(round(1000.0 * eff_h / usable)))


def _solve_batch_profile(
    tasks: list[BatchTask],
    models: list[ModelSpec],
    pools: dict[str, QuotaPool],
    *,
    global_conwip: int | None,
    enforce_five_hour: bool,
    quality_slack_ratio: float,
    time_limit_s: float,
) -> dict[str, Any]:
    cp_model, _ = _import_ortools()
    model_by_id = {m.id: m for m in models}
    vendors = sorted({m.vendor for m in models})

    def _build_model(quality_cap: int | None = None):
        cp = cp_model.CpModel()
        assumptions: dict[int, str] = {}
        assumption_lits: list[Any] = []

        def assume(name: str):
            lit = cp.new_bool_var(f'assume:{name}')
            assumptions[lit.index] = name
            assumption_lits.append(lit)
            return lit

        x: dict[tuple[int, str], Any] = {}
        y: dict[tuple[int, str], Any] = {}

        for ti, t in enumerate(tasks):
            impl_cands = [m for m in models if m.can_serve(t.impl_role)]
            if t.fixed_impl is not None:
                if t.fixed_impl not in model_by_id:
                    raise UsageError(f'task {t.id}: unknown fixed_impl model {t.fixed_impl!r}')
                impl_cands = [model_by_id[t.fixed_impl]]
            if not impl_cands:
                raise UsageError(f'task {t.id}: no eligible model for impl_role {t.impl_role!r}')
            for m in impl_cands:
                x[(ti, m.id)] = cp.new_bool_var(f'x_{ti}_{m.id}')
            cp.add(sum(x[(ti, m.id)] for m in impl_cands) == 1)

            if t.review_seats > 0:
                r_role = t.review_role or t.impl_role
                rev_cands = [m for m in models if m.can_serve(r_role)]
                if t.fixed_reviews:
                    for fm in t.fixed_reviews:
                        if fm not in model_by_id:
                            raise UsageError(f'task {t.id}: unknown fixed_review model {fm!r}')
                    rev_cands = [model_by_id[fm] for fm in dict.fromkeys(t.fixed_reviews)]
                if len(rev_cands) < t.review_seats:
                    raise UsageError(
                        f'task {t.id}: needs {t.review_seats} review seat(s) for {r_role!r}, '
                        f'but only {len(rev_cands)} eligible model(s) exist'
                    )
                for m in rev_cands:
                    y[(ti, m.id)] = cp.new_bool_var(f'y_{ti}_{m.id}')
                cp.add(sum(y[(ti, m.id)] for m in rev_cands) == t.review_seats)

                if t.require_cross_vendor or t.require_distinct_review_vendors:
                    lit = assume(f'task:{t.id}:cross_vendor')
                    for v in vendors:
                        impl_v = [x[(ti, m.id)] for m in impl_cands if m.vendor == v]
                        rev_v = [y[(ti, m.id)] for m in rev_cands if m.vendor == v]
                        if not rev_v:
                            continue
                        if t.require_cross_vendor and t.require_distinct_review_vendors:
                            cp.add(sum(impl_v) + sum(rev_v) <= 1).only_enforce_if(lit)
                        elif t.require_cross_vendor:
                            cp.add(t.review_seats * sum(impl_v) + sum(rev_v) <= t.review_seats).only_enforce_if(lit)
                        else:
                            cp.add(sum(rev_v) <= 1).only_enforce_if(lit)

        pool_burn_exprs: dict[str, list[Any]] = {pid: [] for pid in pools}
        pool_5h_exprs: dict[str, list[Any]] = {pid: [] for pid in pools}

        for ti, t in enumerate(tasks):
            r_role = t.review_role or t.impl_role
            for m in models:
                if (ti, m.id) in x:
                    for pid, pct in m.burn_for(t.impl_role).items():
                        if pid in pool_burn_exprs and pct > 0:
                            pool_burn_exprs[pid].append(int(round(pct * t.size_weight * PCT_SCALE)) * x[(ti, m.id)])
                    if enforce_five_hour:
                        for pid, pct in m.five_hour_burn_for(t.impl_role).items():
                            if pid in pool_5h_exprs and pct > 0:
                                pool_5h_exprs[pid].append(int(round(pct * t.size_weight * PCT_SCALE)) * x[(ti, m.id)])
                if (ti, m.id) in y:
                    for pid, pct in m.burn_for(r_role).items():
                        if pid in pool_burn_exprs and pct > 0:
                            pool_burn_exprs[pid].append(int(round(pct * t.size_weight * PCT_SCALE)) * y[(ti, m.id)])
                    if enforce_five_hour:
                        for pid, pct in m.five_hour_burn_for(r_role).items():
                            if pid in pool_5h_exprs and pct > 0:
                                pool_5h_exprs[pid].append(int(round(pct * t.size_weight * PCT_SCALE)) * y[(ti, m.id)])

        for pid, pool in pools.items():
            cap = int(math.floor(pool.usable_pct * PCT_SCALE + 1e-9))
            if pool_burn_exprs[pid]:
                lit = assume(f'pool:{pid}:weekly_cap')
                cp.add(sum(pool_burn_exprs[pid]) <= cap).only_enforce_if(lit)
            if enforce_five_hour and pool.five_hour_remaining_pct is not None:
                if pool.five_hour_remaining_pct <= 0.0 and pool_burn_exprs[pid]:
                    lit = assume(f'pool:{pid}:5h_exhausted')
                    cp.add(sum(pool_burn_exprs[pid]) == 0).only_enforce_if(lit)
                elif pool_5h_exprs[pid]:
                    cap_5h = int(math.floor(pool.five_hour_remaining_pct * PCT_SCALE + 1e-9))
                    lit = assume(f'pool:{pid}:5h_cap')
                    cp.add(sum(pool_5h_exprs[pid]) <= cap_5h).only_enforce_if(lit)

        concurrent_indices = [ti for ti, t in enumerate(tasks) if t.concurrent]
        if concurrent_indices:
            if global_conwip is not None:
                lit = assume('conwip:global')
                cp.add(len(concurrent_indices) <= global_conwip).only_enforce_if(lit)
            for v in vendors:
                vendor_caps = [
                    p.max_concurrency for p in pools.values()
                    if p.source == v and p.max_concurrency is not None
                ]
                if vendor_caps:
                    vcap = min(vendor_caps)
                    v_vars = [
                        x[(ti, m.id)] for ti in concurrent_indices
                        for m in models if m.vendor == v and (ti, m.id) in x
                    ]
                    if v_vars:
                        lit = assume(f'conwip:vendor:{v}')
                        cp.add(sum(v_vars) <= vcap).only_enforce_if(lit)

        quality_terms: list[Any] = []
        for ti, t in enumerate(tasks):
            r_role = t.review_role or t.impl_role
            for m in models:
                if (ti, m.id) in x:
                    pen = int(round(m.penalty_for(t.impl_role) * t.size_weight * PENALTY_SCALE))
                    quality_terms.append(pen * x[(ti, m.id)])
                if (ti, m.id) in y:
                    pen = int(round(m.penalty_for(r_role) * t.size_weight * PENALTY_SCALE))
                    quality_terms.append(pen * y[(ti, m.id)])
        quality_expr = sum(quality_terms) if quality_terms else 0

        scarcity_terms = [
            _pool_scarcity_weight(pool) * sum(pool_burn_exprs[pid])
            for pid, pool in pools.items()
            if pool_burn_exprs[pid]
        ]
        scarcity_expr = sum(scarcity_terms) if scarcity_terms else 0

        if quality_cap is not None:
            cp.add(quality_expr <= quality_cap)
            cp.minimize(scarcity_expr)
        else:
            cp.minimize(quality_expr)

        cp.add_assumptions(assumption_lits)
        return cp, x, y, assumptions, quality_expr

    cp1, x1, y1, assumptions1, q_expr1 = _build_model(quality_cap=None)
    solver1 = cp_model.CpSolver()
    solver1.parameters.max_time_in_seconds = time_limit_s
    solver1.parameters.num_search_workers = 1
    status1 = solver1.solve(cp1)
    if status1 not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        core = sorted(
            assumptions1[idx]
            for idx in solver1.sufficient_assumptions_for_infeasibility()
            if idx in assumptions1
        )
        return {
            'status': 'INFEASIBLE' if status1 == cp_model.INFEASIBLE else solver1.status_name(status1),
            'infeasible_assumptions': core,
            'assignments': [],
            'pool_usage': {},
        }

    best_quality_scaled = int(round(solver1.value(q_expr1)))
    if best_quality_scaled == 0:
        quality_cap = int(round(quality_slack_ratio * PENALTY_SCALE * max(1, len(tasks))))
    else:
        quality_cap = int(math.floor(best_quality_scaled * (1.0 + quality_slack_ratio) + 1e-9))

    cp2, x2, y2, _, q_expr2 = _build_model(quality_cap=quality_cap)
    solver2 = cp_model.CpSolver()
    solver2.parameters.max_time_in_seconds = time_limit_s
    solver2.parameters.num_search_workers = 1
    status2 = solver2.solve(cp2)

    active_solver, active_x, active_y, active_q = (
        (solver2, x2, y2, q_expr2)
        if status2 in (cp_model.OPTIMAL, cp_model.FEASIBLE)
        else (solver1, x1, y1, q_expr1)
    )
    final_status = 'OPTIMAL' if status2 == cp_model.OPTIMAL else 'FEASIBLE'

    assignments: list[dict[str, Any]] = []
    used_by_pool: dict[str, float] = {pid: 0.0 for pid in pools}
    vendor_conc_used: dict[str, int] = {v: 0 for v in vendors}

    for ti, t in enumerate(tasks):
        r_role = t.review_role or t.impl_role
        impl_id = next(
            m.id for m in models
            if (ti, m.id) in active_x and active_solver.value(active_x[(ti, m.id)]) == 1
        )
        rev_ids = [
            m.id for m in models if (ti, m.id) in active_y and active_solver.value(active_y[(ti, m.id)]) == 1
        ]
        impl_m = model_by_id[impl_id]
        if t.concurrent:
            vendor_conc_used[impl_m.vendor] = vendor_conc_used.get(impl_m.vendor, 0) + 1

        task_burn: dict[str, float] = {}
        for pid, pct in impl_m.burn_for(t.impl_role).items():
            delta = pct * t.size_weight
            task_burn[pid] = round(task_burn.get(pid, 0.0) + delta, 4)
            if pid in used_by_pool:
                used_by_pool[pid] += delta
        for rid in rev_ids:
            rm = model_by_id[rid]
            for pid, pct in rm.burn_for(r_role).items():
                delta = pct * t.size_weight
                task_burn[pid] = round(task_burn.get(pid, 0.0) + delta, 4)
                if pid in used_by_pool:
                    used_by_pool[pid] += delta

        assignments.append({
            'task_id': t.id,
            'impl_role': t.impl_role,
            'impl_model': impl_id,
            'impl_vendor': impl_m.vendor,
            'review_role': r_role if t.review_seats > 0 else None,
            'review_models': rev_ids,
            'review_vendors': [model_by_id[r].vendor for r in rev_ids],
            'size_weight': t.size_weight,
            'estimated_pool_burn_pct': task_burn,
        })

    pool_summary: dict[str, dict[str, Any]] = {}
    for pid, pool in sorted(pools.items()):
        used = round(used_by_pool[pid], 4)
        after = round(max(0.0, pool.remaining_pct - used), 4)
        eff_h = pool.effective_hours_left
        pool_summary[pid] = {
            'before_remaining_pct': round(pool.remaining_pct, 4),
            'protection_pct': round(pool.protection_pct, 4),
            'usable_pct': round(pool.usable_pct, 4),
            'allocated_burn_pct': used,
            'after_remaining_pct': after,
            'effective_hours_left': round(eff_h, 3),
            'headroom_before_pct_per_eff_h': round(pool.remaining_pct / eff_h, 4) if eff_h > 0 else None,
            'headroom_after_pct_per_eff_h': round(after / eff_h, 4) if eff_h > 0 else None,
            'scarcity_weight': _pool_scarcity_weight(pool),
        }

    return {
        'status': final_status,
        'quality_slack_ratio': quality_slack_ratio,
        'quality_penalty': round(active_solver.value(active_q) / PENALTY_SCALE, 4),
        'optimal_quality_penalty': round(best_quality_scaled / PENALTY_SCALE, 4),
        'assignments': assignments,
        'vendor_concurrent_impl_slots': vendor_conc_used,
        'pool_usage': pool_summary,
    }


def solve_batch_allocation(
    tasks: list[BatchTask],
    models: list[ModelSpec],
    pools: dict[str, QuotaPool],
    *,
    global_conwip: int | None = None,
    enforce_five_hour: bool = True,
    quality_slack_ratio: float = 0.15,
    time_limit_s: float = 10.0,
) -> dict[str, Any]:
    """Mode A (CP-SAT): assign concrete tasks to implementer & cross-vendor reviewer models with Pareto profiles."""
    if not tasks:
        raise UsageError('batch allocation requires at least one task')
    if not models:
        raise UsageError('batch allocation requires at least one model')

    quality_first = _solve_batch_profile(
        tasks, models, pools,
        global_conwip=global_conwip,
        enforce_five_hour=enforce_five_hour,
        quality_slack_ratio=0.0,
        time_limit_s=time_limit_s,
    )
    if quality_first['status'] != 'OPTIMAL' and quality_first['status'] != 'FEASIBLE':
        return {
            'mode': 'batch',
            'solver': 'ortools.cp_sat',
            'status': quality_first['status'],
            'infeasible_assumptions': quality_first.get('infeasible_assumptions', []),
            'profiles': {'quality_first': quality_first},
        }

    profiles: dict[str, Any] = {'quality_first': quality_first}
    if quality_slack_ratio > 0:
        balanced = _solve_batch_profile(
            tasks, models, pools,
            global_conwip=global_conwip,
            enforce_five_hour=enforce_five_hour,
            quality_slack_ratio=quality_slack_ratio,
            time_limit_s=time_limit_s,
        )
        profiles['balanced_pacing'] = balanced

    return {
        'mode': 'batch',
        'solver': 'ortools.cp_sat',
        'status': quality_first['status'],
        'profiles': profiles,
    }


def _build_reset_segments(
    pools: dict[str, QuotaPool],
    now_ms: int,
    horizon_hours: float | None,
    timezone: str | None,
    quiet_hours: list[str] | tuple[str, ...],
) -> tuple[list[dict[str, Any]], int]:
    future_resets = sorted({
        t for p in pools.values() for t, _ in p.future_resets(now_ms)
    })
    if horizon_hours is not None:
        if horizon_hours <= 0:
            raise UsageError('horizon_hours must be > 0')
        horizon_end_ms = now_ms + int(round(horizon_hours * 3_600_000))
    elif future_resets:
        horizon_end_ms = max(future_resets)
    else:
        horizon_end_ms = now_ms + WEEK_MINS * 60_000

    cuts = [now_ms] + [r for r in future_resets if now_ms < r < horizon_end_ms] + [horizon_end_ms]
    segments: list[dict[str, Any]] = []
    for i in range(len(cuts) - 1):
        s_ms, e_ms = cuts[i], cuts[i + 1]
        eff_h = effective_hours_between(s_ms, e_ms, timezone=timezone, quiet_hours=quiet_hours)
        resetting = sorted(
            pid for pid, p in pools.items()
            if any(t == e_ms for t, _ in p.future_resets(now_ms))
        )
        segments.append({
            'index': i,
            'start_ms': s_ms,
            'end_ms': e_ms,
            'start': _iso_from_ms(s_ms),
            'end': _iso_from_ms(e_ms),
            'wall_hours': round((e_ms - s_ms) / 3_600_000.0, 3),
            'effective_hours': eff_h,
            'pools_resetting_at_end': resetting,
        })
    return segments, horizon_end_ms


def _solve_pacing_lp(
    workloads: list[WorkloadDemand],
    models: list[ModelSpec],
    pools: dict[str, QuotaPool],
    segments: list[dict[str, Any]],
    *,
    now_ms: int,
    horizon_end_ms: int,
    eff_hours_per_day: float,
    timezone: str | None,
    quiet_hours: list[str] | tuple[str, ...],
    quality_cap: float | None = None,
    unmet_cap: float | None = None,
    objective_mode: str = 'quality',
) -> dict[str, Any]:
    _, pywraplp = _import_ortools()
    solver = pywraplp.Solver.CreateSolver('GLOP')
    if solver is None:
        raise StorageError('OR-Tools GLOP linear solver is unavailable')

    inf = solver.infinity()
    vendors = sorted({m.vendor for m in models})

    f_impl: dict[tuple[int, int, str], Any] = {}
    f_rev: dict[tuple[int, int, str], Any] = {}
    unmet_impl: dict[tuple[int, int], Any] = {}
    unmet_rev: dict[tuple[int, int], Any] = {}

    for seg in segments:
        k = seg['index']
        eff_h = seg['effective_hours']
        for wi, w in enumerate(workloads):
            demand = w.tasks_per_active_day * (eff_h / max(eff_hours_per_day, 1e-6))
            impl_cands = [m for m in models if m.can_serve(w.impl_role)]
            if not impl_cands:
                raise UsageError(f'workload {w.id}: no eligible model for impl_role {w.impl_role!r}')
            for m in impl_cands:
                f_impl[(k, wi, m.id)] = solver.NumVar(0.0, inf, f'fi_{k}_{wi}_{m.id}')
            unmet_impl[(k, wi)] = solver.NumVar(0.0, inf, f'ui_{k}_{wi}')
            solver.Add(sum(f_impl[(k, wi, m.id)] for m in impl_cands) + unmet_impl[(k, wi)] == demand)

            if w.review_seats > 0:
                r_role = w.review_role or w.impl_role
                rev_cands = [m for m in models if m.can_serve(r_role)]
                if not rev_cands:
                    raise UsageError(f'workload {w.id}: no eligible model for review_role {r_role!r}')
                for m in rev_cands:
                    f_rev[(k, wi, m.id)] = solver.NumVar(0.0, inf, f'fr_{k}_{wi}_{m.id}')
                unmet_rev[(k, wi)] = solver.NumVar(0.0, inf, f'ur_{k}_{wi}')
                solver.Add(sum(f_rev[(k, wi, m.id)] for m in rev_cands) + unmet_rev[(k, wi)] == w.review_seats * demand)

                if w.require_cross_vendor:
                    for v in vendors:
                        iv = [f_impl[(k, wi, m.id)] for m in impl_cands if m.vendor == v]
                        rv = [f_rev[(k, wi, m.id)] for m in rev_cands if m.vendor == v]
                        if rv:
                            solver.Add(sum(iv) + sum(rv) <= demand)

    pool_cycles: dict[str, list[dict[str, Any]]] = {}
    spoilage_vars: dict[tuple[str, int], Any] = {}

    for pid, pool in sorted(pools.items()):
        resets_in_h = [(t, refill) for t, refill in pool.future_resets(now_ms) if now_ms < t <= horizon_end_ms]

        def _burn_expr(seg_indices: list[int], pool_id: str):
            terms = []
            for k in seg_indices:
                for wi, w in enumerate(workloads):
                    r_role = w.review_role or w.impl_role
                    for m in models:
                        if (k, wi, m.id) in f_impl:
                            c = m.burn_for(w.impl_role).get(pool_id, 0.0)
                            if c > 0:
                                terms.append(c * f_impl[(k, wi, m.id)])
                        if (k, wi, m.id) in f_rev:
                            c = m.burn_for(r_role).get(pool_id, 0.0)
                            if c > 0:
                                terms.append(c * f_rev[(k, wi, m.id)])
            return solver.Sum(terms) if terms else 0.0

        cycle_buckets: list[list[int]] = [[] for _ in range(len(resets_in_h) + 1)]
        for seg in segments:
            ci = 0
            while ci < len(resets_in_h) and seg['end_ms'] > resets_in_h[ci][0]:
                ci += 1
            cycle_buckets[ci].append(seg['index'])

        built: list[dict[str, Any]] = []
        for ci, seg_indices in enumerate(cycle_buckets):
            if not seg_indices:
                continue
            cycle_eff = sum(segments[k]['effective_hours'] for k in seg_indices)
            ends_at_reset = ci < len(resets_in_h)
            if ci == 0:
                if ends_at_reset:
                    cap = pool.usable_pct
                else:
                    denom = max(pool.effective_hours_left, cycle_eff, 1e-6)
                    cap = pool.usable_pct * min(1.0, cycle_eff / denom)
            else:
                start_refill = resets_in_h[ci - 1][1]
                fresh_usable = max(0.0, start_refill - pool.protection_pct)
                if ends_at_reset:
                    cap = fresh_usable
                else:
                    cap = fresh_usable * min(1.0, cycle_eff / max(pool.cycle_effective_hours, 1e-6))

            burn = _burn_expr(seg_indices, pid)
            if ends_at_reset:
                sp = solver.NumVar(0.0, inf, f'spoil:{pid}:c{ci}')
                ct = solver.Add(burn + sp == cap, f'cap:{pid}:c{ci}')
                spoilage_vars[(pid, ci)] = sp
            else:
                ct = solver.Add(burn <= cap, f'cap:{pid}:c{ci}')
            built.append({
                'cycle_index': ci,
                'seg_indices': seg_indices,
                'constraint': ct,
                'burn_expr': burn,
                'cap': cap,
                'eff_hours': cycle_eff,
                'ends_at_reset': ends_at_reset,
                'end_reset_ms': resets_in_h[ci][0] if ends_at_reset else None,
            })
        pool_cycles[pid] = built

    quality_terms = []
    for seg in segments:
        k = seg['index']
        for wi, w in enumerate(workloads):
            r_role = w.review_role or w.impl_role
            for m in models:
                if (k, wi, m.id) in f_impl:
                    quality_terms.append(m.penalty_for(w.impl_role) * f_impl[(k, wi, m.id)])
                if (k, wi, m.id) in f_rev:
                    quality_terms.append(m.penalty_for(r_role) * f_rev[(k, wi, m.id)])
    quality_expr = solver.Sum(quality_terms) if quality_terms else 0.0
    unmet_expr = solver.Sum(list(unmet_impl.values()) + list(unmet_rev.values()))
    spoilage_expr = solver.Sum(list(spoilage_vars.values())) if spoilage_vars else 0.0

    if unmet_cap is not None:
        solver.Add(unmet_expr <= unmet_cap)
    if quality_cap is not None:
        solver.Add(quality_expr <= quality_cap)

    max_pen = max((abs(p) for m in models for p in m.role_penalty.values()), default=1.0)
    unmet_weight = max(1000.0, 100.0 * max_pen)

    if objective_mode == 'quality':
        solver.Minimize(unmet_weight * unmet_expr + quality_expr + 1e-3 * spoilage_expr)
    else:
        solver.Minimize(unmet_weight * unmet_expr + spoilage_expr + 1e-2 * quality_expr)

    status = solver.Solve()
    if status not in (pywraplp.Solver.OPTIMAL, pywraplp.Solver.FEASIBLE):
        return {'status': 'INFEASIBLE'}

    def _eval(expr) -> float:
        return float(expr.solution_value()) if hasattr(expr, 'solution_value') else float(expr)

    total_quality = _eval(quality_expr)
    total_unmet = _eval(unmet_expr)
    total_spoilage = _eval(spoilage_expr)

    seg_reports: list[dict[str, Any]] = []
    for seg in segments:
        k = seg['index']
        eff_h = seg['effective_hours']
        wl_reports: dict[str, Any] = {}
        for wi, w in enumerate(workloads):
            demand = w.tasks_per_active_day * (eff_h / max(eff_hours_per_day, 1e-6))
            impl_mix = {
                m.id: round(f_impl[(k, wi, m.id)].solution_value(), 4)
                for m in models
                if (k, wi, m.id) in f_impl and f_impl[(k, wi, m.id)].solution_value() > 1e-5
            }
            impl_shares = {
                mid: round(100.0 * val / demand, 2) for mid, val in sorted(impl_mix.items(), key=lambda kv: -kv[1])
            } if demand > 1e-9 else {}

            rev_mix: dict[str, float] = {}
            rev_shares: dict[str, float] = {}
            if w.review_seats > 0:
                rev_total = w.review_seats * demand
                rev_mix = {
                    m.id: round(f_rev[(k, wi, m.id)].solution_value(), 4)
                    for m in models
                    if (k, wi, m.id) in f_rev and f_rev[(k, wi, m.id)].solution_value() > 1e-5
                }
                rev_shares = (
                    {
                        mid: round(100.0 * val / rev_total, 2)
                        for mid, val in sorted(rev_mix.items(), key=lambda kv: -kv[1])
                    }
                    if rev_total > 1e-9 else {}
                )

            wl_reports[w.id] = {
                'expected_tasks': round(demand, 3),
                'impl_role': w.impl_role,
                'impl_counts': impl_mix,
                'impl_share_pct': impl_shares,
                'impl_priority': list(impl_shares.keys()),
                'unmet_impl_tasks': round(unmet_impl[(k, wi)].solution_value(), 4),
                'review_role': (w.review_role or w.impl_role) if w.review_seats > 0 else None,
                'review_seats': w.review_seats,
                'review_counts': rev_mix,
                'review_share_pct': rev_shares,
                'review_priority': list(rev_shares.keys()),
                'unmet_review_seats': round(unmet_rev[(k, wi)].solution_value(), 4) if (k, wi) in unmet_rev else 0.0,
            }
        seg_reports.append({
            **{kk: vv for kk, vv in seg.items() if kk != 'effective_hours'},
            'effective_hours': round(eff_h, 3),
            'workloads': wl_reports,
        })

    pool_summary: dict[str, dict[str, Any]] = {}
    for pid, pool in sorted(pools.items()):
        cycles_built = pool_cycles.get(pid, [])
        cycle_reports: list[dict[str, Any]] = []
        for entry in cycles_built:
            ci = entry['cycle_index']
            used = _eval(entry['burn_expr'])
            cap = entry['cap']
            eff_h = entry['eff_hours']
            dual = max(0.0, -float(entry['constraint'].dual_value()))
            sp_var = spoilage_vars.get((pid, ci))
            sp_val = float(sp_var.solution_value()) if sp_var is not None else None
            seg_ids = entry['seg_indices']
            cycle_reports.append({
                'cycle_index': ci,
                'start': segments[seg_ids[0]]['start'],
                'end': segments[seg_ids[-1]]['end'],
                'effective_hours': round(eff_h, 3),
                'ends_at_reset': entry['ends_at_reset'],
                'usable_cap_pct': round(cap, 4),
                'projected_used_pct': round(used, 4),
                'projected_spoilage_pct': round(sp_val, 4) if sp_val is not None else None,
                'shadow_price_per_pct': round(dual, 5),
                'binding': dual > 1e-6 or (cap > 0 and used >= cap - 1e-4),
            })

        c0 = cycle_reports[0] if cycle_reports else None
        c1 = cycle_reports[1] if len(cycle_reports) > 1 else None
        pre_eff_h = c0['effective_hours'] if c0 else 0.0
        pre_used = c0['projected_used_pct'] if c0 else 0.0
        target_per_eff_h = (pre_used / pre_eff_h) if pre_eff_h > 0 else 0.0
        future = pool.future_resets(now_ms)

        post_info = (
            {
                'prorated_usable_cap_pct': c1['usable_cap_pct'],
                'projected_used_pct': c1['projected_used_pct'],
                'shadow_price': c1['shadow_price_per_pct'],
            }
            if c1 else None
        )
        pool_summary[pid] = {
            'current_remaining_pct': round(pool.remaining_pct, 4),
            'protection_pct': round(pool.protection_pct, 4),
            'resets_at': _iso_from_ms(future[0][0]) if future else None,
            'regular_resets_at': _iso_from_ms(pool.resets_at_ms),
            'extra_resets': [
                {'at': _iso_from_ms(t), 'refill_pct': r} for t, r in pool.extra_resets if t > now_ms
            ],
            'resets_within_horizon': bool(c0 and c0['ends_at_reset']),
            'pre_reset_effective_hours': pre_eff_h,
            'pre_reset_usable_cap_pct': c0['usable_cap_pct'] if c0 else 0.0,
            'projected_pre_reset_used_pct': pre_used,
            'projected_spoilage_pct': c0['projected_spoilage_pct'] if c0 else None,
            'target_burn_pct_per_eff_hour': round(target_per_eff_h, 4),
            'target_burn_pct_per_active_day': round(target_per_eff_h * eff_hours_per_day, 3),
            'shadow_price_per_pct': c0['shadow_price_per_pct'] if c0 else 0.0,
            'binding': c0['binding'] if c0 else False,
            'post_reset': post_info,
            'cycles': cycle_reports,
        }

    return {
        'status': 'OPTIMAL' if status == pywraplp.Solver.OPTIMAL else 'FEASIBLE',
        'total_quality_penalty': round(total_quality, 4),
        'total_unmet_tasks': round(total_unmet, 4),
        'total_projected_spoilage_pct': round(total_spoilage, 4),
        'today_routing': seg_reports[0]['workloads'] if seg_reports else {},
        'segments': seg_reports,
        'pools': pool_summary,
    }


def solve_weekly_pacing(
    workloads: list[WorkloadDemand],
    models: list[ModelSpec],
    pools: dict[str, QuotaPool],
    *,
    now_ms: int,
    horizon_hours: float | None = None,
    timezone: str | None = None,
    quiet_hours: list[str] | tuple[str, ...] = (),
    quality_slack_ratio: float = 0.15,
) -> dict[str, Any]:
    """Mode B (GLOP LP): multi-period reset-boundary pacing with shadow/bid prices and Pareto profiles."""
    if not workloads:
        raise UsageError('weekly pacing requires at least one workload demand entry')
    if not models:
        raise UsageError('weekly pacing requires at least one model')
    if not pools:
        raise UsageError('weekly pacing requires at least one quota pool')

    segments, horizon_end_ms = _build_reset_segments(pools, now_ms, horizon_hours, timezone, quiet_hours)
    week_eff = effective_hours_in_window(WEEK_MINS, now_ms, timezone=timezone, quiet_hours=quiet_hours)
    eff_hours_per_day = max(week_eff / 7.0, 1e-6)

    q_profile = _solve_pacing_lp(
        workloads, models, pools, segments,
        now_ms=now_ms,
        horizon_end_ms=horizon_end_ms,
        eff_hours_per_day=eff_hours_per_day,
        timezone=timezone,
        quiet_hours=quiet_hours,
        objective_mode='quality',
    )
    if q_profile['status'] not in ('OPTIMAL', 'FEASIBLE'):
        return {
            'mode': 'pacing',
            'solver': 'ortools.glop',
            'status': q_profile['status'],
            'profiles': {'quality_first': q_profile},
        }

    profiles: dict[str, Any] = {'quality_first': q_profile}
    if quality_slack_ratio > 0:
        base_q = q_profile['total_quality_penalty']
        base_u = q_profile['total_unmet_tasks']
        total_demand = sum(
            seg['effective_hours'] / eff_hours_per_day * w.tasks_per_active_day
            for seg in segments for w in workloads
        )
        q_cap = base_q * (1.0 + quality_slack_ratio) if base_q > 0 else quality_slack_ratio * max(1.0, total_demand)
        balanced = _solve_pacing_lp(
            workloads, models, pools, segments,
            now_ms=now_ms,
            horizon_end_ms=horizon_end_ms,
            eff_hours_per_day=eff_hours_per_day,
            timezone=timezone,
            quiet_hours=quiet_hours,
            quality_cap=q_cap,
            unmet_cap=base_u + 1e-6,
            objective_mode='spoilage',
        )
        profiles['balanced_pacing'] = balanced

    return {
        'mode': 'pacing',
        'solver': 'ortools.glop',
        'status': q_profile['status'],
        'now': _iso_from_ms(now_ms),
        'horizon_end': _iso_from_ms(horizon_end_ms),
        'effective_hours_per_active_day': round(eff_hours_per_day, 3),
        'profiles': profiles,
    }


def calibrate_burn_from_db(
    conn: sqlite3.Connection,
    windows: list[QuotaWindow],
) -> dict[str, Any]:
    """Estimate empirical per-session and per-1M-token quota burn within each weekly pool's current window.

    Reports coverage & staleness honestly; never fabricates rates when a window has zero sessions or zero burn.
    """
    last_sync_rows = dict(conn.execute("SELECT key, value FROM meta WHERE key LIKE 'last_sync:%'").fetchall())
    estimates: dict[str, Any] = {}

    for w in windows:
        if w.kind != 'weekly':
            continue
        pid = w.pool_id
        wmins = w.window_mins or WEEK_MINS
        if w.resets_at_ms is None:
            estimates[pid] = {
                'provenance': 'uncalibrated',
                'reason': 'reset timestamp unset (window idle at 100% remaining)',
            }
            continue
        window_start_ms = w.resets_at_ms - wmins * 60_000
        src_sync = last_sync_rows.get(f'last_sync:{w.source}') or last_sync_rows.get('last_sync:logs')
        sync_ms = int(src_sync) if isinstance(src_sync, str) and src_sync.isdigit() else None
        stale_hours = round(max(0.0, (w.captured_at_ms - sync_ms) / 3_600_000.0), 2) if sync_ms is not None else None
        stale_warning = stale_hours is not None and stale_hours > 2.0

        scope_clause = ''
        params: list[object] = [w.source, window_start_ms, w.captured_at_ms]
        if w.scope != 'all':
            if w.source == 'claude':
                scope_clause = ' AND lower(coalesce(r.model, "")) LIKE ?'
                params.append(f'%{w.scope}%')
            elif w.source == 'agy' and w.scope == 'gemini':
                scope_clause = ' AND lower(coalesce(r.model, "")) LIKE ?'
                params.append('%gemini%')

        row = conn.execute(
            f'''SELECT count(DISTINCT r.session_id),
                       sum(coalesce(r.uncached_in, 0) + coalesce(r.out, 0) + coalesce(r.cw5m, 0) + coalesce(r.cw1h, 0)),
                       sum(coalesce(r.cache_read, 0))
                FROM v_canonical_model_response r
                JOIN v_canonical_run s ON s.session_id = r.session_id
                WHERE r.source = ? AND s.is_bot = 0
                  AND r.created_at >= ? AND r.created_at <= ?{scope_clause}''',
            params,
        ).fetchone()

        sessions = int(row[0] or 0) if row else 0
        non_cache_tokens = int(row[1] or 0) if row else 0
        cache_read_tokens = int(row[2] or 0) if row else 0
        if sessions == 0 or w.used_pct <= 0:
            reason = (
                'telemetry stale (last_sync:logs precedes window start; run `jidoka ingest`)'
                if sync_ms is not None and sync_ms < window_start_ms
                else 'no non-bot sessions or zero observed burn in current window'
            )
            estimates[pid] = {
                'provenance': 'uncalibrated',
                'reason': reason,
                'window_start': _iso_from_ms(window_start_ms),
                'sessions_in_window': sessions,
                'telemetry_stale_hours': stale_hours,
                'stale_warning': stale_warning,
            }
            continue

        estimates[pid] = {
            'provenance': 'calibrated_from_window',
            'window_start': _iso_from_ms(window_start_ms),
            'captured_at': _iso_from_ms(w.captured_at_ms),
            'used_pct': w.used_pct,
            'sessions_in_window': sessions,
            'non_cache_tokens_m': round(non_cache_tokens / 1e6, 3),
            'cache_read_tokens_m': round(cache_read_tokens / 1e6, 3),
            'avg_pct_per_session': round(w.used_pct / sessions, 4),
            'avg_pct_per_1m_non_cache_tokens': (
                round(w.used_pct / (non_cache_tokens / 1e6), 4) if non_cache_tokens > 0 else None
            ),
            'telemetry_stale_hours': stale_hours,
            'stale_warning': stale_warning,
        }

    return estimates


def load_plan_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise UsageError(f'plan file not found: {path}')
    try:
        text = path.read_text()
    except OSError as e:
        raise StorageError(f'cannot read plan file {path}: {e}') from e
    if path.suffix.lower() == '.toml':
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise UsageError(f'{path}: invalid TOML: {e}') from e
    else:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise UsageError(f'{path}: invalid JSON: {e}') from e
    if not isinstance(data, dict):
        raise UsageError(f'{path}: top-level plan must be an object/table')
    return data


def parse_models_from_plan(raw_models: object) -> list[ModelSpec]:
    if not isinstance(raw_models, list) or not raw_models:
        raise UsageError('plan.models must be a non-empty list')
    out: list[ModelSpec] = []
    for i, entry in enumerate(raw_models):
        if not isinstance(entry, dict):
            raise UsageError(f'plan.models[{i}] must be an object')
        mid = entry.get('id')
        vendor = entry.get('vendor')
        if not isinstance(mid, str) or not mid.strip():
            raise UsageError(f'plan.models[{i}].id must be a non-empty string')
        if not isinstance(vendor, str) or not vendor.strip():
            raise UsageError(f'plan.models[{i}].vendor must be a non-empty string')
        roles_raw = entry.get('eligible_roles') or []
        if not isinstance(roles_raw, list) or not all(isinstance(r, str) for r in roles_raw):
            raise UsageError(f'plan.models[{i}].eligible_roles must be a list of strings')
        pen_raw = entry.get('role_penalty') or {}
        if not isinstance(pen_raw, dict):
            raise UsageError(f'plan.models[{i}].role_penalty must be a mapping')
        burn_raw = entry.get('pool_burn') or {}
        if not isinstance(burn_raw, dict):
            raise UsageError(f'plan.models[{i}].pool_burn must be a mapping')
        # Allow either flat {pool_id: float} (applies to all roles via '*') or nested {role: {pool_id: float}}.
        pool_burn: dict[str, dict[str, float]] = {}
        if burn_raw and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in burn_raw.values()):
            pool_burn['*'] = {str(k): float(v) for k, v in burn_raw.items()}
        else:
            for rk, rv in burn_raw.items():
                if not isinstance(rv, dict):
                    raise UsageError(f'plan.models[{i}].pool_burn.{rk} must be a mapping of pool_id -> pct')
                pool_burn[str(rk)] = {str(pk): float(pv) for pk, pv in rv.items()}

        fh_raw = entry.get('five_hour_burn') or {}
        fh_burn: dict[str, dict[str, float]] = {}
        if isinstance(fh_raw, dict) and fh_raw:
            if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in fh_raw.values()):
                fh_burn['*'] = {str(k): float(v) for k, v in fh_raw.items()}
            else:
                for rk, rv in fh_raw.items():
                    if isinstance(rv, dict):
                        fh_burn[str(rk)] = {str(pk): float(pv) for pk, pv in rv.items()}

        out.append(ModelSpec(
            id=mid,
            vendor=vendor,
            tier=str(entry.get('tier', 'core')),
            eligible_roles=frozenset(roles_raw),
            role_penalty={str(k): float(v) for k, v in pen_raw.items()},
            pool_burn=pool_burn,
            five_hour_burn=fh_burn,
            latency_min=float(entry['latency_min']) if entry.get('latency_min') is not None else None,
        ))
    return out


def parse_tasks_from_plan(raw_tasks: object) -> list[BatchTask]:
    if not isinstance(raw_tasks, list):
        raise UsageError('plan.tasks must be a list')
    out: list[BatchTask] = []
    for i, entry in enumerate(raw_tasks):
        if not isinstance(entry, dict):
            raise UsageError(f'plan.tasks[{i}] must be an object')
        tid = entry.get('id')
        role = entry.get('impl_role')
        if not isinstance(tid, str) or not tid.strip():
            raise UsageError(f'plan.tasks[{i}].id must be a non-empty string')
        if not isinstance(role, str) or not role.strip():
            raise UsageError(f'plan.tasks[{i}].impl_role must be a non-empty string')
        fixed_rev = entry.get('fixed_reviews') or []
        out.append(BatchTask(
            id=tid,
            impl_role=role,
            review_role=str(entry['review_role']) if entry.get('review_role') is not None else None,
            review_seats=int(entry.get('review_seats', 1)),
            size_weight=float(entry.get('size_weight', 1.0)),
            require_cross_vendor=bool(entry.get('require_cross_vendor', True)),
            require_distinct_review_vendors=bool(entry.get('require_distinct_review_vendors', True)),
            fixed_impl=str(entry['fixed_impl']) if entry.get('fixed_impl') is not None else None,
            fixed_reviews=tuple(str(r) for r in fixed_rev),
            concurrent=bool(entry.get('concurrent', True)),
        ))
    return out


def parse_workloads_from_plan(raw_workloads: object) -> list[WorkloadDemand]:
    if not isinstance(raw_workloads, list):
        raise UsageError('plan.workloads must be a list')
    out: list[WorkloadDemand] = []
    for i, entry in enumerate(raw_workloads):
        if not isinstance(entry, dict):
            raise UsageError(f'plan.workloads[{i}] must be an object')
        wid = entry.get('id')
        role = entry.get('impl_role')
        rate = entry.get('tasks_per_active_day')
        if not isinstance(wid, str) or not wid.strip():
            raise UsageError(f'plan.workloads[{i}].id must be a non-empty string')
        if not isinstance(role, str) or not role.strip():
            raise UsageError(f'plan.workloads[{i}].impl_role must be a non-empty string')
        if isinstance(rate, bool) or not isinstance(rate, (int, float)) or rate < 0:
            raise UsageError(f'plan.workloads[{i}].tasks_per_active_day must be a non-negative number')
        out.append(WorkloadDemand(
            id=wid,
            impl_role=role,
            tasks_per_active_day=float(rate),
            review_role=str(entry['review_role']) if entry.get('review_role') is not None else None,
            review_seats=int(entry.get('review_seats', 1)),
            require_cross_vendor=bool(entry.get('require_cross_vendor', True)),
        ))
    return out


def parse_pools_from_plan(
    raw_pools: object,
    now_ms: int,
    *,
    timezone: str | None = None,
    quiet_hours: list[str] | tuple[str, ...] = (),
) -> dict[str, QuotaPool]:
    if not isinstance(raw_pools, list):
        raise UsageError('plan.pools must be a list')
    pools: dict[str, QuotaPool] = {}
    cycle_eff = effective_hours_in_window(WEEK_MINS, now_ms, timezone=timezone, quiet_hours=quiet_hours)
    for i, entry in enumerate(raw_pools):
        if not isinstance(entry, dict):
            raise UsageError(f'plan.pools[{i}] must be an object')
        pid = entry.get('pool_id')
        source = entry.get('source')
        if not isinstance(pid, str) or not pid.strip():
            raise UsageError(f'plan.pools[{i}].pool_id must be a non-empty string')
        if not isinstance(source, str) or not source.strip():
            raise UsageError(f'plan.pools[{i}].source must be a non-empty string')
        scope = str(entry.get('scope') or (pid.split(':', 1)[1] if ':' in pid else 'all'))
        rem = float(entry['remaining_pct'])
        resets_at_ms = entry.get('resets_at_ms')
        if resets_at_ms is None and isinstance(entry.get('resets_at'), str):
            resets_at_ms = ms(entry['resets_at'])
        if resets_at_ms is None and entry.get('hours_until_reset') is not None:
            resets_at_ms = now_ms + int(round(float(entry['hours_until_reset']) * 3_600_000))
        if resets_at_ms is not None:
            resets_at_ms = int(resets_at_ms)
            eff_left = effective_hours_between(now_ms, resets_at_ms, timezone=timezone, quiet_hours=quiet_hours)
        else:
            eff_left = cycle_eff
        pools[pid] = QuotaPool(
            pool_id=pid,
            source=source,
            scope=scope,
            remaining_pct=rem,
            resets_at_ms=resets_at_ms,
            effective_hours_left=eff_left,
            cycle_effective_hours=max(cycle_eff, 1e-6),
            protection_pct=float(entry.get('protection_pct', 0.0)),
            five_hour_remaining_pct=(
                float(entry['five_hour_remaining_pct']) if entry.get('five_hour_remaining_pct') is not None else None
            ),
            max_concurrency=int(entry['max_concurrency']) if entry.get('max_concurrency') is not None else None,
        )
    return pools


def parse_reset_event_spec(spec: str) -> ResetEvent:
    """Parse CLI `--reset-event TARGET=ISO[@REFILL_PCT]` (e.g. `codex=2026-12-03T15:00:00+09:00`)."""
    target, sep, rhs = spec.partition('=')
    target = target.strip()
    rhs = rhs.strip()
    if not sep or not target or not rhs:
        raise UsageError(
            f'--reset-event {spec!r}: expected TARGET=ISO_TIMESTAMP[@REFILL_PCT] '
            '(e.g. codex=2026-12-03T15:00:00+09:00)'
        )
    ts_part, at_sep, refill_part = rhs.partition('@')
    at_ms = ms(ts_part.strip())
    if at_ms is None:
        raise UsageError(f'--reset-event {spec!r}: invalid ISO timestamp {ts_part.strip()!r}')
    refill = 100.0
    if at_sep:
        try:
            refill = float(refill_part.strip())
        except ValueError as e:
            raise UsageError(f'--reset-event {spec!r}: invalid refill_pct {refill_part.strip()!r}') from e
        if not math.isfinite(refill) or refill <= 0 or refill > 100:
            raise UsageError(f'--reset-event {spec!r}: refill_pct must be in (0, 100]')
    return ResetEvent(target=target, at_ms=at_ms, refill_pct=refill)


def parse_reset_events_from_plan(raw_events: object) -> list[ResetEvent]:
    if not raw_events:
        return []
    if not isinstance(raw_events, list):
        raise UsageError('plan.reset_events must be a list')
    out: list[ResetEvent] = []
    for i, entry in enumerate(raw_events):
        if not isinstance(entry, dict):
            raise UsageError(f'plan.reset_events[{i}] must be an object')
        target = entry.get('target') or entry.get('pool_id') or entry.get('source')
        if not isinstance(target, str) or not target.strip():
            raise UsageError(f'plan.reset_events[{i}] requires non-empty target (pool_id or source)')
        at_raw = entry.get('at') if entry.get('at') is not None else entry.get('at_ms')
        at_ms: int | None
        if isinstance(at_raw, (int, float)) and not isinstance(at_raw, bool):
            at_ms = int(at_raw)
        elif isinstance(at_raw, str):
            at_ms = ms(at_raw.strip())
        else:
            at_ms = None
        if at_ms is None:
            raise UsageError(f'plan.reset_events[{i}].at must be a valid ISO timestamp or epoch ms')
        refill = float(entry.get('refill_pct', 100.0))
        if not math.isfinite(refill) or refill <= 0 or refill > 100:
            raise UsageError(f'plan.reset_events[{i}].refill_pct must be in (0, 100]')
        reason = str(entry['reason']) if entry.get('reason') is not None else None
        out.append(ResetEvent(target=target.strip(), at_ms=at_ms, refill_pct=refill, reason=reason))
    return out
