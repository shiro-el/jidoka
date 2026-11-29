import argparse
import datetime as dt
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

from jidoka import installer, skill_validator
from jidoka.config import context_locations, load_config, load_contexts
from jidoka.errors import EXIT_CODE_HELP, ExitCode, GateError, JidokaError, LintError, StorageError, UsageError
from jidoka.telemetry.base import SOURCE_NAMES
from jidoka.telemetry.db import DATABASES, DB, data_dir, db_path
from jidoka.telemetry.git_enrich import ingest_git
from jidoka.telemetry.github_enrich import ingest_github_jobs, ingest_github_prs
from jidoka.telemetry.ingest import IngestSettings, run_ingest, standard_roots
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
    settings = ingest_settings(args)
    git_paths = getattr(args, 'git', []) or []
    gh_jobs_paths = getattr(args, 'github_jobs', []) or []
    gh_prs_paths = getattr(args, 'github_prs', []) or []
    has_enrichment = bool(git_paths or gh_jobs_paths or gh_prs_paths)
    run_logs = not has_enrichment or bool(
        getattr(args, 'with_logs', False)
        or args.full or args.extra_root or args.t3_db or args.bot_marker or args.recompute_bots or args.limit
    )

    try:
        result = run_ingest(settings) if run_logs else {'db': str(settings.db), 'raw': str(settings.raw)}
    except (OSError, sqlite3.DatabaseError) as e:
        raise StorageError(f'ingest into {settings.db} failed: {e}') from e
    result['logs_ingested'] = run_logs

    if not has_enrichment:
        return result

    default_repo = repo_root(args.repo).name if args.repo.is_dir() else None
    try:
        settings.db.parent.mkdir(parents=True, exist_ok=True)
        db = DB(str(settings.db), str(settings.raw))
    except (OSError, sqlite3.DatabaseError) as e:
        raise StorageError(f'open {settings.db} failed: {e}') from e

    try:
        enrichment: dict[str, list[dict]] = {}
        if git_paths:
            enrichment['git'] = [ingest_git(db, p) for p in git_paths]
        if gh_jobs_paths:
            enrichment['github_jobs'] = [ingest_github_jobs(db, p, default_repo=default_repo) for p in gh_jobs_paths]
        if gh_prs_paths:
            enrichment['github_prs'] = [ingest_github_prs(db, p, default_repo=default_repo) for p in gh_prs_paths]
        result['session_count_in_db'] = int(db.one('SELECT count(*) FROM session') or 0)
    except (OSError, sqlite3.DatabaseError) as e:
        raise StorageError(f'enrich {settings.db} failed: {e}') from e
    finally:
        db.c.close()

    result['enrichment'] = enrichment
    return result


def cmd_path(args: argparse.Namespace) -> dict:
    return {
        'home': str(jidoka_home()),
        'data_dir': str(data_dir()),
        **{name: str(db_path(name)) for name in DATABASES},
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
    p.add_argument('--with-logs', action='store_true',
                   help='also run agent log ingestion when --git/--github-* enrichment flags are given')
    p.add_argument('--git', action='append', default=[], type=Path, metavar='REPO',
                   help='enrich work_item and defect_escape from local git history and diffs')
    p.add_argument('--github-jobs', action='append', default=[], type=Path, metavar='PATH',
                   help='enrich CI wait_interval from GitHub Actions ?filter=all Jobs JSON')
    p.add_argument('--github-prs', action='append', default=[], type=Path, metavar='PATH',
                   help='enrich work_item and verdict from GitHub PR JSON')
    add('path', cmd_path, 'print the jidoka home and telemetry database paths')
    p = add('sql', cmd_sql, 'run a read-only SQL query against sessions.db')
    p.add_argument('query', help='SQL query to execute in read-only mode')
    p = add('validate-skills', cmd_validate_skills, 'validate Agent Skills directories and Claude plugin manifest')
    p.add_argument('paths', nargs='+', type=Path, help='skill directory, skills root, or repository root')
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
