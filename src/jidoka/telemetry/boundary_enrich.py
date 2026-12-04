import hashlib
import json
import time
from pathlib import Path

from jidoka.errors import StorageError, UsageError
from jidoka.telemetry.base import ms
from jidoka.telemetry.db import DB
from jidoka.telemetry.github_enrich import (
    _clean_opt_str,
    _normalize_repo,
    _parse_optional_int,
    _resolve_session_for_branch,
    _resolve_session_for_pr,
    _resolve_work_item_for_run,
    _upsert_wait_interval,
)


def _req_str(row: dict, key: str, source: str, idx: int) -> str:
    val = _clean_opt_str(row.get(key))
    if not val:
        raise UsageError(f'{source}: line {idx} is missing required string field {key!r}')
    return val


def _parse_ts_ms(row: dict, source: str, idx: int) -> int:
    raw = row.get('ts_ms') if row.get('ts_ms') is not None else row.get('ts')
    if isinstance(raw, bool) or raw is None:
        raise UsageError(f'{source}: line {idx} is missing valid "ts_ms"')
    parsed = ms(raw)
    if parsed is None or parsed < 0:
        raise UsageError(f'{source}: line {idx} has invalid "ts_ms": {raw!r}')
    return parsed


def _resolve_session_for_t3_thread(db: DB, t3_thread_id: str | None, ts_ms: int) -> int | None:
    tid = _clean_opt_str(t3_thread_id)
    if not tid:
        return None
    rows = db.x(
        '''SELECT id, started_at, ended_at FROM session
           WHERE t3_thread_id = ?
           ORDER BY coalesce(started_at, 0) ASC, id ASC''',
        (tid,),
    ).fetchall()
    if not rows:
        return None
    for sid, started, ended in rows:
        if started is not None and started - 60_000 <= ts_ms and (ended is None or ts_ms <= ended + 300_000):
            return int(sid)
    return int(rows[-1][0])


def _resolve_session_for_workdir(db: DB, workdir: str | None, ts_ms: int) -> int | None:
    wd = _clean_opt_str(workdir)
    if not wd:
        return None
    rows = db.x(
        '''SELECT s.id, s.started_at, s.ended_at
           FROM session s
           JOIN workdir w ON w.id = s.workdir_id
           WHERE w.path = ?
           ORDER BY coalesce(s.started_at, 0) DESC, s.id DESC''',
        (wd,),
    ).fetchall()
    if not rows:
        return None
    best_overlap: tuple[int, int] | None = None
    best_near: tuple[int, int] | None = None
    for sid, started, ended in rows:
        if started is None:
            continue
        end_bound = (ended if ended is not None else started) + 300_000
        if started - 60_000 <= ts_ms <= end_bound:
            dist = abs(ts_ms - started)
            if best_overlap is None or dist < best_overlap[0]:
                best_overlap = (dist, int(sid))
        elif started <= ts_ms + 60_000 and ts_ms - started <= 86_400_000:
            dist = abs(ts_ms - started)
            if best_near is None or dist < best_near[0]:
                best_near = (dist, int(sid))
    if best_overlap is not None:
        return best_overlap[1]
    if best_near is not None:
        return best_near[1]
    return None


def _stable_external_id(row: dict, ts_ms: int, controller: str, event: str, rkind: str, rid: str) -> str:
    explicit = _clean_opt_str(row.get('external_id'))
    if explicit:
        return explicit
    payload = json.dumps(
        [
            ts_ms,
            controller,
            event,
            rkind,
            rid,
            _clean_opt_str(row.get('workdir')),
            _clean_opt_str(row.get('branch')),
            row.get('pr_number'),
            row.get('wait_ms'),
            _clean_opt_str(row.get('outcome')),
            _clean_opt_str(row.get('reason')),
        ],
        ensure_ascii=False,
        separators=(',', ':'),
    )
    digest = hashlib.sha1(payload.encode('utf-8')).hexdigest()[:16]
    return f'boundary:{controller}:{event}:{ts_ms}:{digest}'


def ingest_boundary_events_data(
    db: DB,
    records: list[dict],
    *,
    default_repo: str | None = None,
    source: str = '<memory>',
) -> dict:
    """Ingest cross-boundary daemon/hook JSONL records into boundary_event and wait_interval(bucket='lock')."""
    events_ingested = 0
    lock_waits = 0
    linked_sessions = 0
    linked_work_items = 0

    db.begin()
    try:
        for idx, row in enumerate(records, 1):
            if not isinstance(row, dict):
                raise UsageError(f'{source}: line {idx} must be a JSON object')
            ts_ms = _parse_ts_ms(row, source, idx)
            controller = _req_str(row, 'controller', source, idx)
            event = _req_str(row, 'event', source, idx)
            resource_kind = _req_str(row, 'resource_kind', source, idx)
            resource_id = _req_str(row, 'resource_id', source, idx)

            workdir = _clean_opt_str(row.get('workdir'))
            branch = _clean_opt_str(row.get('branch'))
            head_sha = _clean_opt_str(row.get('head_sha'))
            outcome = _clean_opt_str(row.get('outcome'))
            reason = _clean_opt_str(row.get('reason'))
            pr_number = _parse_optional_int(row.get('pr_number'), f'line {idx}.pr_number', source)
            wait_ms = _parse_optional_int(row.get('wait_ms'), f'line {idx}.wait_ms', source)
            if wait_ms is not None and wait_ms < 0:
                raise UsageError(f'{source}: line {idx}.wait_ms must be >= 0, got {wait_ms}')

            repo = _normalize_repo(row.get('repo'), default_repo)
            work_item_id = _parse_optional_int(row.get('work_item_id'), f'line {idx}.work_item_id', source)
            resolved_pr = pr_number
            if work_item_id is None and (pr_number is not None or head_sha or branch):
                work_item_id, resolved_pr = _resolve_work_item_for_run(
                    db,
                    repo,
                    pr_num=pr_number,
                    head_sha=head_sha,
                    head_branch=branch,
                    ts_ms=ts_ms,
                )

            session_id = _parse_optional_int(row.get('session_id'), f'line {idx}.session_id', source)
            if session_id is None:
                session_id = _resolve_session_for_t3_thread(db, row.get('t3_thread_id'), ts_ms)
            if session_id is None:
                session_id = _resolve_session_for_workdir(db, workdir, ts_ms)
            if session_id is None and resolved_pr is not None:
                session_id = _resolve_session_for_pr(db, repo, resolved_pr)
            if session_id is None:
                session_id = _resolve_session_for_branch(db, repo, branch, ts_ms)

            ext_id = _stable_external_id(row, ts_ms, controller, event, resource_kind, resource_id)
            db.x(
                '''INSERT INTO boundary_event(
                     external_id, ts_ms, controller, event, resource_kind, resource_id,
                     session_id, work_item_id, workdir, branch, pr_number, head_sha,
                     wait_ms, outcome, reason
                   )
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(external_id) DO UPDATE SET
                     session_id   = coalesce(excluded.session_id, boundary_event.session_id),
                     work_item_id = coalesce(excluded.work_item_id, boundary_event.work_item_id),
                     wait_ms      = coalesce(excluded.wait_ms, boundary_event.wait_ms),
                     outcome      = coalesce(excluded.outcome, boundary_event.outcome),
                     reason       = coalesce(excluded.reason, boundary_event.reason)''',
                (
                    ext_id, ts_ms, controller, event, resource_kind, resource_id,
                    session_id, work_item_id, workdir, branch, resolved_pr, head_sha,
                    wait_ms, outcome, reason,
                ),
            )
            events_ingested += 1
            if session_id is not None:
                linked_sessions += 1
            if work_item_id is not None:
                linked_work_items += 1

            if wait_ms is not None and wait_ms > 0:
                _upsert_wait_interval(
                    db,
                    f'lock:{ext_id}',
                    session_id,
                    work_item_id,
                    max(0, ts_ms - wait_ms),
                    ts_ms,
                    'lock',
                )
                lock_waits += 1

        db.set_meta('last_sync:boundary_events', str(int(time.time() * 1000)))
        db.x('COMMIT')
    except BaseException:
        db.x('ROLLBACK')
        raise

    return {
        'source': str(source),
        'events_ingested': events_ingested,
        'lock_waits': lock_waits,
        'linked_sessions': linked_sessions,
        'linked_work_items': linked_work_items,
    }


def ingest_boundary_events(db: DB, path: Path, *, default_repo: str | None = None) -> dict:
    if not path.is_file():
        raise UsageError(f'{path}: file not found')
    try:
        raw_text = path.read_text(encoding='utf-8')
    except OSError as e:
        raise StorageError(f'cannot read {path}: {e}') from e

    records: list[dict] = []
    for line_no, raw in enumerate(raw_text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except ValueError as e:
            raise UsageError(f'{path}:{line_no}: invalid JSON: {e}') from e
        if not isinstance(obj, dict):
            raise UsageError(f'{path}:{line_no}: expected JSON object')
        records.append(obj)

    return ingest_boundary_events_data(db, records, default_repo=default_repo, source=str(path))
