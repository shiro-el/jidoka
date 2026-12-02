import json
from pathlib import Path

from jidoka.opt import (
    BatchTask,
    ModelSpec,
    QuotaPool,
    ResetEvent,
    WorkloadDemand,
    apply_reset_events,
    calibrate_burn_from_db,
    solve_batch_allocation,
    solve_weekly_pacing,
)
from jidoka.telemetry.base import ms
from jidoka.telemetry.db import DB
from jidoka.telemetry.quota import (
    QuotaWindow,
    effective_hours_between,
    parse_agy_usage,
    parse_claude_usage,
    parse_codex_rate_limits,
    read_latest_quota,
    store_quota_snapshots,
)


def _sample_models() -> list[ModelSpec]:
    return [
        ModelSpec(
            id='claude-fable',
            vendor='claude',
            tier='frontier',
            eligible_roles=frozenset({'routine_impl', 'high_risk_impl', 'routine_rev', 'high_risk_rev'}),
            role_penalty={'routine_impl': 0.0, 'high_risk_impl': 0.0, 'routine_rev': 0.0, 'high_risk_rev': 0.0},
            pool_burn={
                'routine_impl': {'claude:all': 2.0, 'claude:fable': 4.0},
                'high_risk_impl': {'claude:all': 3.0, 'claude:fable': 6.0},
                'routine_rev': {'claude:all': 1.0, 'claude:fable': 2.0},
                'high_risk_rev': {'claude:all': 2.0, 'claude:fable': 4.0},
            },
        ),
        ModelSpec(
            id='claude-sonnet',
            vendor='claude',
            tier='scoped',
            eligible_roles=frozenset({'routine_impl', 'routine_rev'}),
            role_penalty={'routine_impl': 1.5, 'routine_rev': 1.0},
            pool_burn={'routine_impl': {'claude:all': 1.0}, 'routine_rev': {'claude:all': 0.5}},
        ),
        ModelSpec(
            id='gpt-6.2-astra',
            vendor='codex',
            tier='frontier',
            eligible_roles=frozenset({'routine_impl', 'high_risk_impl', 'routine_rev', 'high_risk_rev'}),
            role_penalty={'routine_impl': 1.0, 'high_risk_impl': 0.5, 'routine_rev': 1.0, 'high_risk_rev': 0.2},
            pool_burn={
                'routine_impl': {'codex:all': 2.0},
                'high_risk_impl': {'codex:all': 3.0},
                'routine_rev': {'codex:all': 1.0},
                'high_risk_rev': {'codex:all': 2.0},
            },
        ),
        ModelSpec(
            id='gemini-4-neon-high',
            vendor='agy',
            tier='core',
            eligible_roles=frozenset({'routine_impl', 'high_risk_impl', 'routine_rev', 'high_risk_rev'}),
            role_penalty={'routine_impl': 0.5, 'high_risk_impl': 1.0, 'routine_rev': 0.5, 'high_risk_rev': 0.8},
            pool_burn={
                'routine_impl': {'agy:gemini': 2.0},
                'high_risk_impl': {'agy:gemini': 3.0},
                'routine_rev': {'agy:gemini': 1.0},
                'high_risk_rev': {'agy:gemini': 2.0},
            },
        ),
    ]


def test_quota_parsers_handle_claude_scoped_codex_primary_and_agy_epoch_zero():
    """Catches Claude scoped/precise drops, Codex weekly primary misclassification, and Agy epoch-0 reset bugs."""
    now = ms('2026-12-02T18:00:00Z')
    assert now is not None

    claude_windows = parse_claude_usage({
        'subscription_type': 'max',
        'rate_limits_available': True,
        'rate_limits': {
            'five_hour': None,
            'seven_day': {'utilization': 48, 'utilization_precise': 47.5, 'resets_at': '2026-12-05T04:00:00Z'},
            'model_scoped': [{'display_name': 'Fable', 'utilization': 70, 'resets_at': '2026-12-05T04:00:00Z'}],
        },
    }, now)
    by_id = {w.window_id: w for w in claude_windows}
    assert by_id['seven_day'].used_pct == 47.5
    assert by_id['seven_day'].remaining_pct == 52.5
    assert by_id['seven_day_fable'].pool_id == 'claude:fable'
    assert by_id['seven_day_fable'].remaining_pct == 30.0
    assert by_id['seven_day_fable'].plan_type == 'max'

    codex_windows = parse_codex_rate_limits({
        'rateLimitsByLimitId': {
            'codex': {
                'limitId': 'codex',
                'planType': 'pro',
                'primary': {'usedPercent': 6, 'windowDurationMins': 10080, 'resetsAt': 1796791972},
                'secondary': None,
            },
        },
        'rateLimitResetCredits': {'availableCount': 2},
    }, now)
    assert len(codex_windows) == 1
    assert codex_windows[0].kind == 'weekly'
    assert codex_windows[0].remaining_pct == 94.0
    assert codex_windows[0].reset_credits == 2
    assert codex_windows[0].resets_at_ms == 1796791972000

    agy_stdout = '\n'.join([
        'Gemini Models\tWeekly Limit Remaining\t95%\t2026-12-08T07:43:03Z',
        'Gemini Models\tFive Hour Limit Remaining\t100%\t2026-12-02T23:04:26Z',
        'Claude and GPT models\tWeekly Limit Remaining\t100%\t1970-01-01T00:00:00Z',
    ])
    agy_windows = {w.window_id: w for w in parse_agy_usage(agy_stdout, now)}
    assert agy_windows['gemini_weekly'].used_pct == 5.0
    assert agy_windows['gemini_weekly'].remaining_pct == 95.0
    assert agy_windows['gemini_weekly'].resets_at_ms == ms('2026-12-08T07:43:03Z')
    assert agy_windows['claude_gpt_weekly'].resets_at_ms is None


def test_effective_hours_excludes_overnight_quiet_hours_in_operator_timezone():
    """Catches overnight quiet_hours (23:00-07:00 KST) miscomputing active hours before reset."""
    # 2026-12-02 22:00 KST -> 2026-12-03 10:00 KST = 12 wall hours; 23:00-07:00 (8h) is quiet -> 4 active hours.
    start = ms('2026-12-02T13:00:00Z')
    end = ms('2026-12-03T01:00:00Z')
    assert start is not None and end is not None
    eff = effective_hours_between(start, end, timezone='Asia/Seoul', quiet_hours=['23:00-07:00'])
    assert abs(eff - 4.0) < 1e-6


def test_quota_snapshot_roundtrip_and_latest_view(tmp_path):
    """Catches v_canonical_quota_latest returning stale snapshots instead of the latest per window."""
    db = DB(str(tmp_path / 'sessions.db'), str(tmp_path / 'raw.db'))
    try:
        t1 = ms('2026-12-02T10:00:00Z')
        t2 = ms('2026-12-02T18:00:00Z')
        assert t1 is not None and t2 is not None
        store_quota_snapshots(db, [
            QuotaWindow(t1, 'claude', 'all', 'seven_day', 'weekly', 10080, 40.0, 60.0, t2 + 86_400_000, 'max', None),
            QuotaWindow(t2, 'claude', 'all', 'seven_day', 'weekly', 10080, 47.5, 52.5, t2 + 86_400_000, 'max', None),
        ])
        latest = read_latest_quota(db.c)
        assert len(latest) == 1
        assert latest[0].captured_at_ms == t2
        assert latest[0].remaining_pct == 52.5
    finally:
        db.c.close()


def test_batch_cp_sat_enforces_cross_vendor_multi_pool_and_returns_unsat_core():
    """Catches cross-vendor violations, multi-pool cap bypasses, missing unsat cores, and ignored reset urgency."""
    now = ms('2026-12-02T18:00:00Z')
    assert now is not None
    models = _sample_models()

    # claude:fable only has 10% left (can serve 1 high_risk_impl [6%] + 1 high_risk_rev [4%], NOT 2 impls [12%]),
    # even though claude:all has 50%.
    pools = {
        'claude:all': QuotaPool('claude:all', 'claude', 'all', 50.0, now + 48 * 3_600_000, 32.0, 112.0),
        'claude:fable': QuotaPool('claude:fable', 'claude', 'fable', 10.0, now + 48 * 3_600_000, 32.0, 112.0),
        'codex:all': QuotaPool('codex:all', 'codex', 'all', 90.0, now + 150 * 3_600_000, 100.0, 112.0),
        'agy:gemini': QuotaPool('agy:gemini', 'agy', 'gemini', 90.0, now + 24 * 3_600_000, 16.0, 112.0),
    }
    tasks = [
        BatchTask('PR-1', impl_role='high_risk_impl', review_role='high_risk_rev', review_seats=2),
        BatchTask('PR-2', impl_role='high_risk_impl', review_role='high_risk_rev', review_seats=2),
        BatchTask('PR-3', impl_role='routine_impl', review_role='routine_rev', review_seats=1),
    ]
    res = solve_batch_allocation(tasks, models, pools, quality_slack_ratio=0.5)
    assert res['status'] == 'OPTIMAL'
    qf = res['profiles']['quality_first']
    assert qf['pool_usage']['claude:fable']['allocated_burn_pct'] <= 10.0 + 1e-6
    for a in qf['assignments']:
        assert a['impl_vendor'] not in a['review_vendors']
        assert len(set(a['review_vendors'])) == len(a['review_vendors'])

    # Infeasible case: claude:fable=0, claude:all=0 -> 2-seat distinct cross-vendor high_risk needs 3 distinct vendors!
    tight_pools = {
        'claude:all': QuotaPool('claude:all', 'claude', 'all', 0.0, now + 48 * 3_600_000, 32.0, 112.0),
        'claude:fable': QuotaPool('claude:fable', 'claude', 'fable', 0.0, now + 48 * 3_600_000, 32.0, 112.0),
        'codex:all': QuotaPool('codex:all', 'codex', 'all', 90.0, now + 150 * 3_600_000, 100.0, 112.0),
        'agy:gemini': QuotaPool('agy:gemini', 'agy', 'gemini', 90.0, now + 120 * 3_600_000, 80.0, 112.0),
    }
    infeas = solve_batch_allocation(
        [BatchTask('PR-X', impl_role='high_risk_impl', review_role='high_risk_rev', review_seats=2)],
        models,
        tight_pools,
    )
    assert infeas['status'] == 'INFEASIBLE'
    assert infeas['infeasible_assumptions']
    assert any(a.startswith('pool:claude:') for a in infeas['infeasible_assumptions'])


def test_batch_cp_sat_blocks_exhausted_five_hour_pool_and_enforces_vendor_conwip():
    """Catches tasks being assigned to an exhausted 5h pool or exceeding per-vendor CONWIP."""
    now = ms('2026-12-02T18:00:00Z')
    assert now is not None
    models = _sample_models()
    pools = {
        'claude:all': QuotaPool('claude:all', 'claude', 'all', 80.0, now + 48 * 3_600_000, 32.0, 112.0,
                                five_hour_remaining_pct=0.0, max_concurrency=2),
        'claude:fable': QuotaPool('claude:fable', 'claude', 'fable', 80.0, now + 48 * 3_600_000, 32.0, 112.0,
                                  five_hour_remaining_pct=0.0, max_concurrency=2),
        'codex:all': QuotaPool(
            'codex:all', 'codex', 'all', 80.0, now + 120 * 3_600_000, 80.0, 112.0, max_concurrency=2,
        ),
        'agy:gemini': QuotaPool(
            'agy:gemini', 'agy', 'gemini', 80.0, now + 120 * 3_600_000, 80.0, 112.0, max_concurrency=2,
        ),
    }
    tasks = [BatchTask(f'T-{i}', impl_role='routine_impl', review_role='routine_rev', review_seats=1) for i in range(4)]
    res = solve_batch_allocation(tasks, models, pools, enforce_five_hour=True)
    assert res['status'] == 'OPTIMAL'
    qf = res['profiles']['quality_first']
    assert qf['vendor_concurrent_impl_slots']['claude'] == 0
    assert qf['vendor_concurrent_impl_slots']['codex'] <= 2
    assert qf['vendor_concurrent_impl_slots']['agy'] <= 2


def test_pacing_lp_partitions_reset_boundaries_and_emits_positive_shadow_price():
    """Catches missing reset-boundary segments, inverted GLOP dual sign, or cross-vendor LP violations."""
    now = ms('2026-12-02T18:00:00Z')
    assert now is not None
    models = _sample_models()
    pools = {
        # Claude resets in 2 days with tight fable pool (20%) and generous shared pool (50%).
        'claude:all': QuotaPool(
            'claude:all', 'claude', 'all', 50.0, now + 48 * 3_600_000, 48.0, 168.0, protection_pct=5.0,
        ),
        'claude:fable': QuotaPool(
            'claude:fable', 'claude', 'fable', 20.0, now + 48 * 3_600_000, 48.0, 168.0, protection_pct=0.0,
        ),
        # Agy resets in 5 days, Codex resets in 6 days.
        'agy:gemini': QuotaPool(
            'agy:gemini', 'agy', 'gemini', 95.0, now + 120 * 3_600_000, 120.0, 168.0, protection_pct=5.0,
        ),
        'codex:all': QuotaPool(
            'codex:all', 'codex', 'all', 94.0, now + 144 * 3_600_000, 144.0, 168.0, protection_pct=5.0,
        ),
    }
    workloads = [
        WorkloadDemand(
            'routine', impl_role='routine_impl', tasks_per_active_day=8.0,
            review_role='routine_rev', review_seats=1,
        ),
        WorkloadDemand(
            'high_risk', impl_role='high_risk_impl', tasks_per_active_day=2.0,
            review_role='high_risk_rev', review_seats=2,
        ),
    ]
    res = solve_weekly_pacing(workloads, models, pools, now_ms=now, quality_slack_ratio=0.25)
    assert res['status'] == 'OPTIMAL'
    qf = res['profiles']['quality_first']
    bp = res['profiles']['balanced_pacing']

    # 3 distinct reset timestamps -> 3 segments: [0..48h], [48..120h], [120..144h].
    assert len(qf['segments']) == 3
    assert qf['segments'][0]['pools_resetting_at_end'] == ['claude:all', 'claude:fable']

    # claude:fable (10% cap, high quality advantage) must bind in quality_first and have positive bid price!
    assert qf['pools']['claude:fable']['binding'] is True
    assert qf['pools']['claude:fable']['shadow_price_per_pct'] > 0.0
    assert qf['total_unmet_tasks'] == 0.0

    # Balanced pacing must not increase spoilage relative to quality_first.
    assert bp['total_projected_spoilage_pct'] <= qf['total_projected_spoilage_pct'] + 1e-4

    # Cross-vendor feasibility holds in every segment for every workload & vendor.
    model_vendor = {m.id: m.vendor for m in models}
    for seg in qf['segments']:
        for wl in seg['workloads'].values():
            d = wl['expected_tasks']
            for v in ('claude', 'codex', 'agy'):
                iv = sum(c for mid, c in wl['impl_counts'].items() if model_vendor[mid] == v)
                rv = sum(c for mid, c in wl['review_counts'].items() if model_vendor[mid] == v)
                assert iv + rv <= d + 1e-3


def test_cli_allocate_runs_both_modes_with_plan_file_and_cached_quota(cli, tmp_path):
    """Catches CLI allocate wiring errors or failure to load cached quota_snapshot rows from sessions.db."""
    paths = cli.ok('path').json
    db_file = Path(paths['sessions'])
    raw_file = Path(paths['raw'])
    db_file.parent.mkdir(parents=True, exist_ok=True)
    now = ms('2026-12-02T18:00:00Z')
    assert now is not None
    db = DB(str(db_file), str(raw_file))
    try:
        store_quota_snapshots(db, [
            QuotaWindow(
                now, 'claude', 'all', 'seven_day', 'weekly', 10080, 47.5, 52.5, now + 58 * 3_600_000, 'max', None,
            ),
            QuotaWindow(
                now, 'claude', 'fable', 'seven_day_fable', 'weekly', 10080, 70.0, 30.0,
                now + 58 * 3_600_000, 'max', None,
            ),
            QuotaWindow(now, 'codex', 'all', 'primary', 'weekly', 10080, 6.0, 94.0, now + 154 * 3_600_000, 'pro', 2),
            QuotaWindow(
                now, 'agy', 'gemini', 'gemini_weekly', 'weekly', 10080, 5.0, 95.0, now + 133 * 3_600_000, None, None,
            ),
        ])
    finally:
        db.c.close()

    plan_path = tmp_path / 'plan.json'
    plan_path.write_text(json.dumps({
        'protection_pct': 5.0,
        'max_concurrency_by_source': {'claude': 3, 'codex': 3, 'agy': 3},
        'global_conwip': 6,
        'models': [
            {
                'id': m.id, 'vendor': m.vendor, 'tier': m.tier,
                'eligible_roles': sorted(m.eligible_roles),
                'role_penalty': m.role_penalty,
                'pool_burn': m.pool_burn,
            }
            for m in _sample_models()
        ],
        'tasks': [
            {'id': 'T1', 'impl_role': 'high_risk_impl', 'review_role': 'high_risk_rev', 'review_seats': 2},
            {'id': 'T2', 'impl_role': 'routine_impl', 'review_role': 'routine_rev', 'review_seats': 1},
        ],
        'workloads': [
            {
                'id': 'routine', 'impl_role': 'routine_impl', 'tasks_per_active_day': 6.0,
                'review_role': 'routine_rev', 'review_seats': 1,
            },
            {
                'id': 'high_risk', 'impl_role': 'high_risk_impl', 'tasks_per_active_day': 2.0,
                'review_role': 'high_risk_rev', 'review_seats': 2,
            },
        ],
    }))

    r = cli.ok('allocate', '--plan', plan_path, '--cached', '--now', '2026-12-02T18:00:00Z')
    data = r.json
    assert data['mode'] == 'both'
    assert data['quota_source'] == 'cached'
    assert data['batch']['status'] == 'OPTIMAL'
    assert data['pacing']['status'] == 'OPTIMAL'
    assert Path(cli.ok('quota', '--cached').json['windows'][0]['pool_id']).name


def test_calibrate_burn_flags_stale_last_sync_logs(tmp_path):
    """Catches last_sync:logs being ignored so stale telemetry silently hides missing sessions."""
    db = DB(str(tmp_path / 'sessions.db'), str(tmp_path / 'raw.db'))
    try:
        old_sync = ms('2026-11-30T18:00:00Z')
        now = ms('2026-12-02T18:00:00Z')
        resets = ms('2026-12-09T04:00:00Z')
        assert old_sync is not None and now is not None and resets is not None
        db.set_meta('last_sync:logs', str(old_sync))
        cal = calibrate_burn_from_db(db.c, [
            QuotaWindow(now, 'codex', 'all', 'primary', 'weekly', 10080, 6.0, 94.0, resets, 'pro', 2),
        ])
        entry = cal['codex:all']
        assert entry['provenance'] == 'uncalibrated'
        assert entry['stale_warning'] is True
        assert entry['telemetry_stale_hours'] == 48.0
        assert 'stale' in entry['reason']
    finally:
        db.c.close()


def test_announced_reset_event_splits_cycles_and_shifts_burn_before_early_reset(cli, tmp_path):
    """Catches extra reset events failing to split LP cycles, refresh Mode A urgency, or reject typos."""
    now = ms('2026-12-02T18:00:00Z')
    assert now is not None
    models = _sample_models()

    # Without extra reset: Codex resets in 6d (144h), Agy in 5d (120h), Claude in 2d (48h).
    base_pools = {
        'claude:all': QuotaPool(
            'claude:all', 'claude', 'all', 50.0, now + 48 * 3_600_000, 48.0, 168.0, protection_pct=5.0,
        ),
        'claude:fable': QuotaPool(
            'claude:fable', 'claude', 'fable', 30.0, now + 48 * 3_600_000, 48.0, 168.0, protection_pct=0.0,
        ),
        'agy:gemini': QuotaPool(
            'agy:gemini', 'agy', 'gemini', 95.0, now + 120 * 3_600_000, 120.0, 168.0, protection_pct=5.0,
        ),
        'codex:all': QuotaPool(
            'codex:all', 'codex', 'all', 90.0, now + 144 * 3_600_000, 144.0, 168.0, protection_pct=5.0,
        ),
    }

    # Announced bonus reset for Codex in 12h (2026-12-03T06:00:00Z)!
    promo_ms = now + 12 * 3_600_000
    ev_pools, ignored = apply_reset_events(
        base_pools, [ResetEvent(target='codex', at_ms=promo_ms, reason='announced bonus reset')], now,
    )
    assert ignored == []
    assert ev_pools['codex:all'].effective_hours_left == 12.0

    # Mode A: balanced_pacing must shift routine work to Codex once its reset moves from 144h -> 12h.
    tasks = [
        BatchTask(f'R-{i}', impl_role='routine_impl', review_role='routine_rev', review_seats=1)
        for i in range(4)
    ]
    before_a = solve_batch_allocation(tasks, models, base_pools, quality_slack_ratio=1.0)
    after_a = solve_batch_allocation(tasks, models, ev_pools, quality_slack_ratio=1.0)
    burn_before = before_a['profiles']['balanced_pacing']['pool_usage']['codex:all']['allocated_burn_pct']
    burn_after = after_a['profiles']['balanced_pacing']['pool_usage']['codex:all']['allocated_burn_pct']
    assert burn_after > burn_before

    # Mode B: Codex splits into 2 resetting cycles: Cycle 0 [0..12h] (85% usable) + Cycle 1 [12h..144h] (95%).
    workloads = [
        WorkloadDemand(
            'routine', impl_role='routine_impl', tasks_per_active_day=12.0,
            review_role='routine_rev', review_seats=1,
        ),
    ]
    pacing = solve_weekly_pacing(workloads, models, ev_pools, now_ms=now, quality_slack_ratio=0.5)
    assert pacing['status'] == 'OPTIMAL'
    bp = pacing['profiles']['balanced_pacing']
    assert bp['segments'][0]['pools_resetting_at_end'] == ['codex:all']
    codex_cycles = bp['pools']['codex:all']['cycles']
    assert len(codex_cycles) == 2
    assert codex_cycles[0]['ends_at_reset'] is True
    assert codex_cycles[0]['usable_cap_pct'] == 85.0
    assert codex_cycles[1]['ends_at_reset'] is True
    assert codex_cycles[1]['usable_cap_pct'] == 95.0

    # CLI `--reset-event` accepts source target and rejects unknown target with exit 2.
    plan_path = tmp_path / 'ev-plan.json'
    plan_path.write_text(json.dumps({
        'pools': [
            {'pool_id': 'claude:all', 'source': 'claude', 'remaining_pct': 50.0, 'hours_until_reset': 48},
            {'pool_id': 'claude:fable', 'source': 'claude', 'remaining_pct': 30.0, 'hours_until_reset': 48},
            {'pool_id': 'codex:all', 'source': 'codex', 'remaining_pct': 90.0, 'hours_until_reset': 144},
            {'pool_id': 'agy:gemini', 'source': 'agy', 'remaining_pct': 95.0, 'hours_until_reset': 120},
        ],
        'models': [
            {
                'id': m.id, 'vendor': m.vendor, 'tier': m.tier,
                'eligible_roles': sorted(m.eligible_roles),
                'role_penalty': m.role_penalty,
                'pool_burn': m.pool_burn,
            }
            for m in models
        ],
        'workloads': [
            {
                'id': 'routine', 'impl_role': 'routine_impl', 'tasks_per_active_day': 10.0,
                'review_role': 'routine_rev', 'review_seats': 1,
            },
        ],
    }))
    ok = cli.ok(
        'allocate', '--plan', plan_path, '--now', '2026-12-02T18:00:00Z',
        '--reset-event', 'codex=2026-12-03T06:00:00Z',
    ).json
    assert len(ok['applied_reset_events']) == 1
    assert ok['pacing']['profiles']['quality_first']['pools']['codex:all']['resets_at'] == '2026-12-03T06:00:00Z'

    bad = cli.run(
        'allocate', '--plan', plan_path, '--now', '2026-12-02T18:00:00Z',
        '--reset-event', 'no_such_vendor=2026-12-03T06:00:00Z',
    )
    assert bad.code == 2
