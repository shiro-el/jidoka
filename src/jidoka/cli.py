import argparse
import datetime as dt
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from jidoka import installer, skill_validator, study_validator
from jidoka.config import context_locations, load_config, load_contexts
from jidoka.errors import EXIT_CODE_HELP, ExitCode, GateError, JidokaError, LintError, StorageError, UsageError
from jidoka.telemetry.base import SOURCE_NAMES, ms
from jidoka.telemetry.boundary_enrich import ingest_boundary_events
from jidoka.telemetry.db import DATABASES, DB, data_dir, db_path
from jidoka.telemetry.git_enrich import discover_local_git_repos, ingest_git
from jidoka.telemetry.github_enrich import ingest_github_jobs, ingest_github_prs
from jidoka.telemetry.github_sync import GitHubSyncError, sync_github_repo
from jidoka.telemetry.ingest import IngestSettings, ingest_lock, run_ingest, standard_roots
from jidoka.telemetry.quota import (
    QUOTA_SOURCES,
    probe_all,
    read_latest_quota,
    store_quota_snapshots,
    window_to_json,
)
from jidoka.telemetry.verdict_enrich import ingest_session_verdicts
from jidoka.workspace import ensure_workspace, init_in_repo, jidoka_home, repo_root

DEFAULT_MAX_OUTPUT_BYTES = 30_000
EXIT_CODES_EPILOG = 'exit codes:\n' + '\n'.join(f'  {int(c)}  {h}' for c, h in EXIT_CODE_HELP.items())


def _json_default(obj: object) -> str:
    if isinstance(obj, bytes):
        return obj.hex()
    if isinstance(obj, (dt.datetime, dt.date, dt.time)):
        return obj.isoformat()
    raise TypeError(f'Object of type {type(obj).__name__} is not JSON serializable')


def emit(result: dict, args: argparse.Namespace) -> None:
    text = json.dumps(result, ensure_ascii=False, sort_keys=True, default=_json_default) + '\n'
    size = len(text.encode())
    target = args.output
    if target is None and size > args.max_output_bytes:
        target = jidoka_home() / 'cache' / 'output' / f'{args.command}-{time.time_ns()}.json'
        print(f'jidoka: output is {size} bytes (limit {args.max_output_bytes}); wrote {target}', file=sys.stderr)
    if target is None:
        sys.stdout.write(text)
        return
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    except OSError as e:
        raise StorageError(f'cannot write {target}: {e}') from e
    sys.stdout.write(json.dumps({'output': str(target), 'bytes': size}) + '\n')


def cmd_config(args: argparse.Namespace) -> dict:
    root = repo_root(args.repo)
    cfg = load_config(root)
    return {
        'config': cfg.values,
        'sources': [str(p) for p in cfg.sources],
        'contexts': load_contexts(root),
        'context_paths': context_locations(root),
    }


def cmd_workspace(args: argparse.Namespace) -> dict:
    return ensure_workspace(repo_root(args.repo)).as_json()


def cmd_init(args: argparse.Namespace) -> dict:
    root = repo_root(args.repo)
    return (init_in_repo(root) if args.in_repo else ensure_workspace(root)).as_json()


def cmd_validate_skills(args: argparse.Namespace) -> dict:
    report = skill_validator.validate(args.paths)
    result = report.as_json()
    if report.inspected == 0:
        raise GateError('zero skills inspected; refusing to pass an empty scan', result)
    for v in report.violations:
        print(f'{v.path}: {v.rule}: {v.message}', file=sys.stderr)
    if report.violations:
        raise LintError(f'{len(report.violations)} skill contract violation(s)', result)
    return result


def cmd_validate_study(args: argparse.Namespace) -> dict:
    study_dir = args.study_dir.expanduser()
    if not study_dir.exists() or not study_dir.is_dir():
        raise UsageError(f'{args.study_dir}: study directory not found')
    report = study_validator.validate_study(study_dir)
    result = report.as_json()
    if not report.inspected_files:
        raise GateError('zero markdown study artifacts inspected; refusing to pass an empty study', result)
    for v in report.violations:
        print(f'{v.path}: {v.rule}: {v.message}', file=sys.stderr)
    if report.violations:
        raise LintError(f'{len(report.violations)} study contract violation(s)', result)
    return result


def cmd_install_skills(args: argparse.Namespace) -> dict:
    return installer.install_skills(
        targets=args.target or None,
        source=args.source,
        skills=args.skills or None,
        copy=args.copy,
        dry_run=args.dry_run,
        force=args.force,
    )


def ingest_settings(args: argparse.Namespace) -> IngestSettings:
    cfg = load_config(repo_root(args.repo))
    sources = {name: sid for sid, name in SOURCE_NAMES.items()}
    roots = standard_roots()
    extra = [(name, p) for name in sources for p in cfg.extra_roots(name)]
    for spec in args.extra_root:
        name, _, pattern = spec.partition('=')
        if name not in sources or not pattern:
            raise UsageError(f'--extra-root {spec!r}: expected SOURCE=GLOB with SOURCE in {sorted(sources)}')
        extra.append((name, pattern))
    for name, pattern in extra:
        roots[sources[name]].append(os.path.expanduser(pattern))
    db = args.db or db_path('sessions')
    return IngestSettings(
        db=db, raw=args.raw or db.parent / 'raw.db', roots=roots,
        bot_markers=tuple(cfg.bot_markers + args.bot_marker),
        t3_state_db=args.t3_db or cfg.t3_state_db, recompute_bots=args.recompute_bots,
        full=args.full, limit=args.limit)


def ingest(args: argparse.Namespace) -> dict:
    cfg = load_config(repo_root(args.repo))
    settings = ingest_settings(args)
    git_paths = getattr(args, 'git', []) or []
    gh_jobs_paths = getattr(args, 'github_jobs', []) or []
    gh_prs_paths = getattr(args, 'github_prs', []) or []
    boundary_paths = getattr(args, 'boundary_events', []) or []
    gh_repos_arg = getattr(args, 'github_repo', []) or []
    gh_explicit = bool(getattr(args, 'github', False) or gh_repos_arg)
    no_git = bool(getattr(args, 'no_git', False))
    no_github = bool(getattr(args, 'no_github', False))
    if_idle = bool(getattr(args, 'if_idle', False))

    if gh_explicit and no_github:
        raise UsageError('cannot combine --github/--github-repo with --no-github')

    has_explicit_enrichment = bool(git_paths or gh_jobs_paths or gh_prs_paths or boundary_paths or gh_explicit)
    run_logs = not has_explicit_enrichment or bool(
        getattr(args, 'with_logs', False)
        or args.full or args.extra_root or args.t3_db or args.bot_marker or args.recompute_bots or args.limit
    )

    configured_boundary_paths = (
        [Path(os.path.expanduser(p)) for p in cfg.boundary_files]
        if (run_logs and not boundary_paths)
        else []
    )

    github_targets: list[str] = []
    if not no_github:
        if gh_repos_arg:
            github_targets = list(dict.fromkeys(gh_repos_arg))
        elif gh_explicit or (run_logs and cfg.github_repos):
            github_targets = list(dict.fromkeys(cfg.github_repos))
    if gh_explicit and not github_targets:
        raise UsageError(
            'no GitHub repositories configured; pass --github-repo OWNER/REPO or set [telemetry.github].repos'
        )

    run_auto_git = run_logs and cfg.git_auto and not no_git and not git_paths

    try:
        with ingest_lock(settings.db, if_idle=if_idle) as acquired:
            if not acquired:
                return {'skipped': 'locked', 'db': str(settings.db)}

            result = run_ingest(settings) if run_logs else {'db': str(settings.db), 'raw': str(settings.raw)}
            result['logs_ingested'] = run_logs

            needs_db = bool(
                run_logs or git_paths or gh_jobs_paths or gh_prs_paths or boundary_paths
                or configured_boundary_paths or run_auto_git or github_targets
            )
            if not needs_db:
                return result

            default_repo = repo_root(args.repo).name if args.repo.is_dir() else None
            settings.db.parent.mkdir(parents=True, exist_ok=True)
            db = DB(str(settings.db), str(settings.raw))
            try:
                enrichment: dict[str, list[dict]] = {}
                if git_paths:
                    enrichment['git'] = [ingest_git(db, p) for p in git_paths]
                elif run_auto_git:
                    discovered_repos = discover_local_git_repos(db)
                    if discovered_repos:
                        git_results: list[dict] = []
                        git_errors: list[dict] = []
                        for repo_dir in discovered_repos:
                            try:
                                git_results.append(
                                    ingest_git(db, repo_dir, incremental=True, lookback_days=cfg.git_lookback_days)
                                )
                            except (JidokaError, OSError) as e:
                                print(f'jidoka: auto-git skipped {repo_dir}: {e}', file=sys.stderr)
                                git_errors.append({'path': str(repo_dir), 'error': str(e)})
                        if git_results:
                            enrichment['git'] = git_results
                        if git_errors:
                            enrichment['git_errors'] = git_errors
                if gh_jobs_paths:
                    enrichment['github_jobs'] = [
                        ingest_github_jobs(db, p, default_repo=default_repo) for p in gh_jobs_paths
                    ]
                if gh_prs_paths:
                    enrichment['github_prs'] = [
                        ingest_github_prs(db, p, default_repo=default_repo) for p in gh_prs_paths
                    ]
                if github_targets:
                    gh_results: list[dict] = []
                    gh_errors: list[dict] = []
                    for slug in github_targets:
                        try:
                            gh_results.append(
                                sync_github_repo(
                                    db,
                                    slug,
                                    lookback_days=cfg.github_lookback_days,
                                    overlap_days=cfg.github_overlap_days,
                                    max_runs=cfg.github_max_runs,
                                )
                            )
                        except GitHubSyncError as e:
                            print(f'jidoka: github sync skipped {slug}: {e}', file=sys.stderr)
                            gh_errors.append({'repo': slug, 'error': str(e)})
                    if gh_results:
                        enrichment['github'] = gh_results
                    if gh_errors:
                        enrichment['github_errors'] = gh_errors
                if boundary_paths:
                    enrichment['boundary_events'] = [
                        ingest_boundary_events(db, p, default_repo=default_repo) for p in boundary_paths
                    ]
                elif configured_boundary_paths:
                    be_results: list[dict] = []
                    be_errors: list[dict] = []
                    for bp in configured_boundary_paths:
                        if not bp.is_file():
                            continue
                        try:
                            be_results.append(ingest_boundary_events(db, bp, default_repo=default_repo))
                        except (JidokaError, OSError) as e:
                            print(f'jidoka: boundary events skipped {bp}: {e}', file=sys.stderr)
                            be_errors.append({'path': str(bp), 'error': str(e)})
                    if be_results:
                        enrichment['boundary_events'] = be_results
                    if be_errors:
                        enrichment['boundary_errors'] = be_errors
                if run_logs:
                    verdict_summary = ingest_session_verdicts(db)
                    if verdict_summary['verdicts_upserted'] > 0:
                        enrichment['session_verdicts'] = [verdict_summary]
                result['session_count_in_db'] = int(db.one('SELECT count(*) FROM session') or 0)
            finally:
                db.c.close()

            if enrichment:
                result['enrichment'] = enrichment
            return result
    except (OSError, sqlite3.DatabaseError) as e:
        raise StorageError(f'ingest into {settings.db} failed: {e}') from e


def _read_last_sync(path: Path) -> dict[str, int | str]:
    if not path.exists():
        return {}
    try:
        c = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=2.0)
    except (OSError, sqlite3.Error):
        return {}
    try:
        rows = c.execute("SELECT key, value FROM meta WHERE key LIKE 'last_sync:%' ORDER BY key").fetchall()
    except sqlite3.Error:
        return {}
    finally:
        c.close()
    out: dict[str, int | str] = {}
    for k, v in rows:
        name = k.removeprefix('last_sync:')
        out[name] = int(v) if isinstance(v, str) and v.isdigit() else v
    return out


def cmd_path(args: argparse.Namespace) -> dict:
    sessions = db_path('sessions')
    return {
        'home': str(jidoka_home()),
        'data_dir': str(data_dir()),
        **{name: str(db_path(name)) for name in DATABASES},
        'last_sync': _read_last_sync(sessions),
    }


def cmd_sql(args: argparse.Namespace) -> dict:
    path = db_path()
    if not path.exists():
        raise StorageError(f'{path} not found; run `jidoka ingest` first')
    try:
        c = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    except (OSError, sqlite3.Error) as e:
        raise StorageError(f'open {path}: {e}') from e
    try:
        cur = c.execute(args.query)
        rows = cur.fetchall()
    except sqlite3.Error as e:
        raise UsageError(f'sql: {e}') from e
    finally:
        c.close()
    return {'columns': [d[0] for d in cur.description or ()], 'rows': rows, 'row_count': len(rows)}


def cmd_netdata(args: argparse.Namespace) -> dict:
    path = 'charts'
    if args.chart:
        params = {
            'chart': args.chart, 'after': args.after, 'before': args.before,
            'points': args.points, 'options': 'jsonwrap',
        }
        if args.tier is not None:
            params['tier'] = args.tier
        path = 'data?' + urlencode(params)
    try:
        with urlopen(f'http://127.0.0.1:19999/api/v1/{path}', timeout=30) as response:
            return json.load(response)
    except (OSError, ValueError) as e:
        raise StorageError(f'Netdata {path.split("?")[0]}: {e}') from e


def _operator_schedule(cfg) -> tuple[str | None, list[str]]:
    op = cfg.values.get('operator') or {}
    tz = op.get('timezone') or None
    quiet = list(op.get('quiet_hours') or [])
    return tz, quiet


def _parse_now_ms(now_arg: str | None) -> int:
    if not now_arg:
        return int(time.time() * 1000)
    parsed = ms(now_arg)
    if parsed is None:
        raise UsageError(f'invalid --now timestamp {now_arg!r}; expected ISO-8601')
    return parsed


def cmd_quota(args: argparse.Namespace) -> dict:
    cfg = load_config(repo_root(args.repo))
    tz, quiet = _operator_schedule(cfg)
    sources = args.source or list(QUOTA_SOURCES)
    sessions_db = args.db or db_path('sessions')
    raw_db = args.raw or sessions_db.parent / 'raw.db'
    now_ms = _parse_now_ms(args.now)

    stored = 0
    errors: dict[str, str] = {}
    if args.cached:
        if not sessions_db.exists():
            raise StorageError(f'{sessions_db} not found; run `jidoka quota` without --cached first')
        try:
            conn = sqlite3.connect(f'file:{sessions_db}?mode=ro', uri=True)
        except (OSError, sqlite3.Error) as e:
            raise StorageError(f'open {sessions_db}: {e}') from e
        try:
            windows = read_latest_quota(conn, sources=sources)
        except sqlite3.Error as e:
            raise StorageError(f'read quota snapshots from {sessions_db}: {e}') from e
        finally:
            conn.close()
        captured_at_ms = max((w.captured_at_ms for w in windows), default=now_ms)
        mode = 'cached'
    else:
        probe = probe_all(sources=sources, timeout_s=args.timeout, captured_at_ms=now_ms)
        windows = probe.windows
        errors = probe.errors
        captured_at_ms = probe.captured_at_ms
        mode = 'live'
        if not args.no_store and windows:
            try:
                sessions_db.parent.mkdir(parents=True, exist_ok=True)
                with ingest_lock(sessions_db):
                    db = DB(str(sessions_db), str(raw_db))
                    try:
                        stored = store_quota_snapshots(db, windows)
                    finally:
                        db.c.close()
            except (OSError, sqlite3.DatabaseError) as e:
                raise StorageError(f'store quota snapshots into {sessions_db}: {e}') from e

    out: dict[str, object] = {
        'mode': mode,
        'captured_at_ms': captured_at_ms,
        'stored': stored,
        'windows': [window_to_json(w, now_ms=now_ms, timezone=tz, quiet_hours=quiet) for w in windows],
        'errors': errors,
    }
    if args.calibrate:
        from jidoka.opt import calibrate_burn_from_db

        if not sessions_db.exists():
            out['burn_calibration'] = {'error': f'{sessions_db} not found; run `jidoka ingest` first'}
        else:
            conn = sqlite3.connect(f'file:{sessions_db}?mode=ro', uri=True)
            try:
                out['burn_calibration'] = calibrate_burn_from_db(conn, windows)
            finally:
                conn.close()
    return out


def cmd_allocate(args: argparse.Namespace) -> dict:
    from jidoka.opt import (
        apply_reset_events,
        load_plan_file,
        parse_models_from_plan,
        parse_pools_from_plan,
        parse_reset_event_spec,
        parse_reset_events_from_plan,
        parse_tasks_from_plan,
        parse_workloads_from_plan,
        pools_from_quota_windows,
        solve_batch_allocation,
        solve_weekly_pacing,
    )

    if args.live and args.cached:
        raise UsageError('cannot combine --live with --cached')

    cfg = load_config(repo_root(args.repo))
    tz, quiet = _operator_schedule(cfg)
    plan = load_plan_file(args.plan)
    now_ms = _parse_now_ms(args.now)
    models = parse_models_from_plan(plan.get('models'))

    prot_default = float(plan.get('protection_pct', 0.0))
    prot_by_pool = {str(k): float(v) for k, v in (plan.get('protection_by_pool') or {}).items()}
    max_conc = {str(k): int(v) for k, v in (plan.get('max_concurrency_by_source') or {}).items()}

    sessions_db = args.db or db_path('sessions')
    raw_db = args.raw or sessions_db.parent / 'raw.db'
    quota_errors: dict[str, str] = {}

    if args.live:
        probe = probe_all(sources=args.source or list(QUOTA_SOURCES), timeout_s=args.timeout, captured_at_ms=now_ms)
        quota_errors = probe.errors
        if not args.no_store and probe.windows:
            sessions_db.parent.mkdir(parents=True, exist_ok=True)
            with ingest_lock(sessions_db):
                db = DB(str(sessions_db), str(raw_db))
                try:
                    store_quota_snapshots(db, probe.windows)
                finally:
                    db.c.close()
        pools = pools_from_quota_windows(
            probe.windows, now_ms,
            timezone=tz, quiet_hours=quiet,
            protection_by_pool=prot_by_pool,
            default_protection_pct=prot_default,
            max_concurrency_by_source=max_conc,
        )
        quota_source = 'live'
    elif args.cached or not plan.get('pools'):
        if not sessions_db.exists():
            raise UsageError(
                f'no pools in plan and {sessions_db} not found; pass --live, add pools to plan, or run `jidoka quota`'
            )
        conn = sqlite3.connect(f'file:{sessions_db}?mode=ro', uri=True)
        try:
            windows = read_latest_quota(conn, sources=args.source or None)
        except sqlite3.Error as e:
            raise StorageError(f'read quota snapshots from {sessions_db}: {e}') from e
        finally:
            conn.close()
        if not windows:
            raise UsageError('no cached quota snapshots in sessions.db; run `jidoka quota` or pass --live')
        pools = pools_from_quota_windows(
            windows, now_ms,
            timezone=tz, quiet_hours=quiet,
            protection_by_pool=prot_by_pool,
            default_protection_pct=prot_default,
            max_concurrency_by_source=max_conc,
        )
        quota_source = 'cached'
    else:
        pools = parse_pools_from_plan(plan['pools'], now_ms, timezone=tz, quiet_hours=quiet)
        quota_source = 'plan'

    reset_events = parse_reset_events_from_plan(plan.get('reset_events'))
    for spec in args.reset_event or []:
        reset_events.append(parse_reset_event_spec(spec))
    pools, ignored_past_resets = apply_reset_events(
        pools, reset_events, now_ms, timezone=tz, quiet_hours=quiet,
    )

    has_tasks = bool(plan.get('tasks'))
    has_workloads = bool(plan.get('workloads'))
    mode = args.mode
    if mode == 'auto':
        if has_tasks and has_workloads:
            mode = 'both'
        elif has_tasks:
            mode = 'batch'
        elif has_workloads:
            mode = 'pacing'
        else:
            raise UsageError('plan must define `tasks` (Mode A), `workloads` (Mode B), or both')

    slack = args.quality_slack if args.quality_slack is not None else float(plan.get('quality_slack_ratio', 0.15))
    horizon_hours = args.horizon_hours if args.horizon_hours is not None else plan.get('horizon_hours')
    global_conwip = int(plan['global_conwip']) if plan.get('global_conwip') is not None else None
    enforce_5h = bool(plan.get('enforce_five_hour', True))

    result: dict[str, object] = {
        'mode': mode,
        'quota_source': quota_source,
        'quota_errors': quota_errors,
        'pool_count': len(pools),
        'applied_reset_events': [
            {
                'target': ev.target,
                'at_ms': ev.at_ms,
                'refill_pct': ev.refill_pct,
                'reason': ev.reason,
            }
            for ev in reset_events if ev.at_ms > now_ms
        ],
        'ignored_past_reset_events': ignored_past_resets,
    }
    if mode in ('batch', 'both'):
        tasks = parse_tasks_from_plan(plan.get('tasks'))
        result['batch'] = solve_batch_allocation(
            tasks, models, pools,
            global_conwip=global_conwip,
            enforce_five_hour=enforce_5h,
            quality_slack_ratio=slack,
        )
    if mode in ('pacing', 'both'):
        workloads = parse_workloads_from_plan(plan.get('workloads'))
        result['pacing'] = solve_weekly_pacing(
            workloads, models, pools,
            now_ms=now_ms,
            horizon_hours=float(horizon_hours) if horizon_hours is not None else None,
            timezone=tz,
            quiet_hours=quiet,
            quality_slack_ratio=slack,
        )
    return result


def add_ingest_options(p: argparse.ArgumentParser) -> None:
    p.add_argument('--full', action='store_true', help='delete sessions.db and raw.db, then rebuild')
    p.add_argument('--db', type=Path, help='sessions database (default: ~/.jidoka/sessions.db)')
    p.add_argument('--raw', type=Path, help='raw line store (default: <db dir>/raw.db)')
    p.add_argument('--limit', type=int, help='only the N oldest files per source (testing)')
    p.add_argument('--t3-db', help='T3 Code statev2.sqlite to link (default: telemetry.t3_state_db; unset skips)')
    p.add_argument('--bot-marker', action='append', default=[],
                   help='prompt prefix that marks a bot session; adds to telemetry.bot_markers')
    p.add_argument('--recompute-bots', action='store_true',
                   help='recompute is_bot even when no bot markers are configured (clears existing tags)')
    p.add_argument('--extra-root', action='append', default=[], metavar='SOURCE=GLOB',
                   help='extra log root for claude, codex, or agy; adds to telemetry.extra_roots')


def common_options() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument('--repo', type=Path, default=Path.cwd(), help='target repository (default: current directory)')
    p.add_argument('--output', type=Path, help='write the JSON result to this file and print its path')
    p.add_argument('--max-output-bytes', type=int, default=DEFAULT_MAX_OUTPUT_BYTES,
                   help='spill larger results to a file under ~/.jidoka/cache/output (default: %(default)s)')
    return p


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='jidoka', formatter_class=argparse.RawDescriptionHelpFormatter, epilog=EXIT_CODES_EPILOG,
        description='Industrial Engineering lab telemetry and skill tooling. Non-interactive: JSON on stdout, '
                    'diagnostics on stderr.')
    sub = parser.add_subparsers(dest='command', required=True, metavar='COMMAND')
    common = common_options()

    def add(name: str, run, help_: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, parents=[common], help=help_, description=help_, epilog=EXIT_CODES_EPILOG,
                           formatter_class=argparse.RawDescriptionHelpFormatter)
        p.set_defaults(run=run)
        return p

    add('config', cmd_config, 'print the resolved operator config and the files it came from')
    add('workspace', cmd_workspace, 'resolve (and create) the project workspace for --repo')
    p = add('init', cmd_init, 'create the project workspace; --in-repo stores it under <repo>/.jidoka/')
    p.add_argument('--in-repo', action='store_true', help='opt this repository into <repo>/.jidoka/')
    p = add('ingest', ingest, 'incrementally load Claude Code, Codex, Antigravity logs and git/GitHub enrichment')
    add_ingest_options(p)
    p.add_argument('--if-idle', action='store_true',
                   help='exit 0 with {"skipped": "locked"} if another ingest is already running')
    p.add_argument('--with-logs', action='store_true',
                   help='also run agent log ingestion when explicit enrichment flags are given')
    p.add_argument('--git', action='append', default=[], type=Path, metavar='REPO',
                   help='enrich work_item and defect_escape from local git history and diffs')
    p.add_argument('--no-git', action='store_true',
                   help='skip automatic incremental local git enrichment during log ingest')
    p.add_argument('--github', action='store_true',
                   help='incrementally sync PR reviews and CI jobs via `gh` for [telemetry.github].repos')
    p.add_argument('--github-repo', action='append', default=[], metavar='OWNER/REPO',
                   help='incrementally sync a specific GitHub repository via `gh` (repeatable)')
    p.add_argument('--no-github', action='store_true',
                   help='skip automatic GitHub sync even when [telemetry.github].repos is configured')
    p.add_argument('--github-jobs', action='append', default=[], type=Path, metavar='PATH',
                   help='enrich CI wait_interval from GitHub Actions ?filter=all Jobs JSON')
    p.add_argument('--github-prs', action='append', default=[], type=Path, metavar='PATH',
                   help='enrich work_item and verdict from GitHub PR JSON')
    p.add_argument('--boundary-events', action='append', default=[], type=Path, metavar='PATH',
                   help='enrich boundary_event and wait_interval(bucket=lock) from append-only boundary JSONL')
    add('path', cmd_path, 'print the jidoka home and telemetry database paths')
    p = add('sql', cmd_sql, 'run a read-only SQL query against sessions.db')
    p.add_argument('query', help='SQL query to execute in read-only mode')
    p = add('netdata', cmd_netdata, 'read the local Netdata chart catalog or a recorded time series')
    p.add_argument('--chart', help='chart ID from the catalog, e.g. system.cpu')
    p.add_argument('--after', type=int, default=-60, help='start in Unix seconds or relative seconds (default: -60)')
    p.add_argument('--before', type=int, default=0, help='end in Unix seconds or relative seconds (default: 0)')
    p.add_argument('--points', type=int, default=60, help='requested output points for --chart (default: 60)')
    p.add_argument('--tier', type=int, choices=(0, 1, 2), help='storage tier (default: selected by Netdata)')
    p = add('quota', cmd_quota, 'probe or read subscription quota remaining and reset windows (Claude, Codex, Agy)')
    p.add_argument('--source', action='append', default=[], choices=QUOTA_SOURCES,
                   help='provider source to probe or read (repeatable; default: claude, codex, agy)')
    p.add_argument('--cached', action='store_true',
                   help='read latest stored snapshots from v_canonical_quota_latest without live probing')
    p.add_argument('--no-store', action='store_true', help='do not write live probe snapshots to sessions.db')
    p.add_argument('--calibrate', action='store_true',
                   help='also compute empirical burn-rate estimates from current-window sessions.db telemetry')
    p.add_argument('--timeout', type=float, default=15.0, help='per-provider live probe timeout in seconds')
    p.add_argument('--now', help='override reference ISO-8601 timestamp for reset headroom calculation')
    p.add_argument('--db', type=Path, help='sessions database (default: ~/.jidoka/sessions.db)')
    p.add_argument('--raw', type=Path, help='raw line store (default: <db dir>/raw.db)')
    p = add(
        'allocate', cmd_allocate,
        'optimize model and cross-vendor reviewer allocation via OR-Tools (Mode A batch CP-SAT + Mode B pacing LP)',
    )
    p.add_argument('--plan', required=True, type=Path, help='JSON or TOML allocation plan file')
    p.add_argument('--mode', choices=('auto', 'batch', 'pacing', 'both'), default='auto',
                   help='allocation mode: batch (CP-SAT), pacing (LP), both, or auto from plan contents')
    p.add_argument('--live', action='store_true', help='probe live provider quotas before solving')
    p.add_argument('--cached', action='store_true', help='load latest stored quota snapshots from sessions.db')
    p.add_argument(
        '--no-store', action='store_true',
        help='with --live, do not persist probed snapshots to sessions.db',
    )
    p.add_argument('--source', action='append', default=[], choices=QUOTA_SOURCES,
                   help='restrict live/cached quota sources (repeatable)')
    p.add_argument('--timeout', type=float, default=15.0, help='per-provider live probe timeout in seconds')
    p.add_argument(
        '--reset-event', action='append', default=[], metavar='TARGET=ISO',
        help='announced extra reset event (e.g. codex=2026-12-03T15:00:00+09:00; repeatable)',
    )
    p.add_argument(
        '--quality-slack', type=float,
        help='override Pareto quality slack ratio for balanced_pacing profile',
    )
    p.add_argument('--horizon-hours', type=float, help='override Mode B pacing horizon in wall hours')
    p.add_argument('--now', help='override reference ISO-8601 timestamp')
    p.add_argument('--db', type=Path, help='sessions database (default: ~/.jidoka/sessions.db)')
    p.add_argument('--raw', type=Path, help='raw line store (default: <db dir>/raw.db)')
    p = add('validate-skills', cmd_validate_skills, 'validate Agent Skills directories and Claude plugin manifest')
    p.add_argument('paths', nargs='+', type=Path, help='skill directory, skills root, or repository root')
    p = add(
        'validate-study', cmd_validate_study,
        'validate a study directory (artifact-bound [measured], closed evidence tags, MSA witness, Formal Gear)',
    )
    p.add_argument('study_dir', type=Path, help='path to a study directory (<workspace>/studies/<YYYY-MM-DD>-<slug>)')
    p = add(
        'install-skills', cmd_install_skills,
        'install jidoka Agent Skills into ~/.agents/skills and ~/.claude/skills',
    )
    p.add_argument('--target', action='append', default=[], type=Path, metavar='DIR',
                   help='target skills directory (repeatable; defaults to ~/.agents/skills and ~/.claude/skills)')
    p.add_argument('--source', type=Path, help='source skills directory (default: repo skills/ or bundled skills)')
    p.add_argument('--skills', action='append', default=[], metavar='NAMES',
                   help='comma-separated or repeated skill names to install (default: all)')
    p.add_argument('--copy', action='store_true', help='copy managed skill directories instead of symlinking')
    p.add_argument('--dry-run', action='store_true', help='preview actions without modifying target directories')
    p.add_argument('--force', action='store_true', help='replace unmanaged existing entries at destination paths')
    return parser


def run(parser: argparse.ArgumentParser, argv: list[str] | None) -> int:
    args = parser.parse_args(argv)
    try:
        try:
            result, error = args.run(args), None
        except JidokaError as e:
            result, error = e.result, e
        except OSError as e:
            result, error = None, StorageError(str(e))
        if result is not None:
            emit(result, args)
    except JidokaError as e:
        error = e
    if error is None:
        return ExitCode.OK
    print(f'{parser.prog}: {error}', file=sys.stderr)
    return error.code


def main(argv: list[str] | None = None) -> int:
    return run(build_parser(), argv)
